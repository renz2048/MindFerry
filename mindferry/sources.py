"""Read only visible project conversations and attributable memory records."""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path


def normal_path(path):
    raw = os.fspath(path)
    if raw[:8].casefold() == "\\\\?\\unc\\":
        return "\\\\" + raw[8:]
    return raw.removeprefix("\\\\?\\")


def canonical(path):
    raw = normal_path(path)
    return os.path.normcase(os.path.abspath(raw))


def fingerprint(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


@contextmanager
def database(path):
    db = sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=3)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN")
        yield db
    finally:
        db.close()


@dataclass
class Chat:
    id: str
    updated: int
    messages: list[tuple[str, str]]
    title: str = ""


@dataclass
class Source:
    chats: list[Chat] = field(default_factory=list)
    memories: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def sort(self):
        self.chats.sort(key=lambda c: (c.updated, c.id), reverse=True)


def text_parts(parts):
    return "\n".join(p["text"] for p in parts
                     if p.get("type", "").lower() == "text" and p.get("text")).strip()


def codex_item(item):
    kind = item["type"].lower()
    if kind == "usermessage":
        return "用户", text_parts(item["content"])
    if kind == "agentmessage" and item.get("phase") in (None, "final_answer"):
        return "助手", item.get("text") or text_parts(item.get("content", []))
    return None, ""


def session_file(root, path, tid):
    """Normalize the Win32 extended prefix before comparing a path to the sessions root."""
    path = Path(normal_path(path))
    base = root / "sessions"
    if (not path.is_absolute() or not path.is_relative_to(base) or tid not in path.name
            or path.resolve() != path or path.is_symlink() or not path.is_file()
            or path.stat().st_nlink != 1):
        raise ValueError("会话路径异常")
    return path


def segment_header(root, path, row):
    path = session_file(root, path, row["id"])
    if path.suffix == ".zst":
        try:
            from compression import zstd
        except ImportError:
            try:
                import zstandard as zstd
            except ImportError as exc:
                raise ValueError("无法解压 Codex 分段历史") from exc
        opener = zstd.open
    else:
        opener = open
    try:
        with opener(path, "rb") as stream, io.BufferedReader(stream) as file:
            header = json.loads(file.readline(4 * 1024 * 1024))
    except Exception as exc:
        raise ValueError("无法读取 Codex 分段历史头") from exc
    meta = header["payload"]
    if (header.get("type") != "session_meta" or meta["id"] != row["id"]
            or meta.get("session_id", row["id"]) != row["id"]
            or meta.get("history_mode") != "paginated" or meta.get("thread_source") != "user"
            or canonical(meta["cwd"]) != canonical(row["cwd"])):
        raise ValueError("Codex 分段历史的会话或目录不匹配")
    return meta.get("history_base")


def history_segments(root, row):
    """Follow only the indexed branch and its declared retained prefix, oldest first."""
    tid = row["id"]
    raw = row["rollout_path"] if "rollout_path" in row.keys() else None
    path = Path(normal_path(raw or ""))
    suffix = path.name.removesuffix(".zst").removesuffix(".jsonl")
    if tid + "_" not in suffix:
        return [(tid, None)]
    uuid = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
    if not re.fullmatch(uuid, tid):
        raise ValueError("分段会话编号异常")
    head, _, segment = suffix.rpartition(tid + "_")
    if not head.startswith("rollout-") or not re.fullmatch(uuid, segment):
        raise ValueError("分段历史文件名异常")
    if not path.exists() and path.suffix == ".jsonl":
        path = Path(str(path) + ".zst")
    chain, seen, cutoff = [], set(), None
    while True:
        if segment in seen or len(chain) >= 256:
            raise ValueError("Codex 历史分段循环或过长")
        seen.add(segment)
        chain.append((segment, cutoff))
        base = segment_header(root, path, row)
        if base is None:
            break
        segment, end, offset = base["thread_id"], base["end_ordinal_exclusive"], base["end_byte_offset"]
        if (not re.fullmatch(uuid, segment) or type(end) is not int or type(offset) is not int
                or end < 0 or offset < 0 or (cutoff and end > cutoff[0])):
            raise ValueError("Codex 分段历史边界无效")
        cutoff = end, offset
        key = tid if segment == tid else tid + "_" + segment
        matches = [p for p in (root / "sessions").rglob("rollout-*-" + key + ".jsonl*")
                   if p.name.endswith(("-" + key + ".jsonl", "-" + key + ".jsonl.zst"))]
        if len(matches) != 1:
            raise ValueError("找不到唯一的 Codex 前序分段")
        path = matches[0]
    with database(root / "state_5.sqlite") as db:
        if any(s != tid and db.execute("SELECT 1 FROM threads WHERE id=?", (s,)).fetchone()
               for s, _ in chain):
            raise ValueError("历史分段已登记为独立会话，无法核实归属")
    return list(reversed(chain))


def paginated(db, root, row, *, complete_only=True):
    messages = []
    for segment, cutoff in history_segments(root, row):
        if segment != row["id"] and not db.execute(
                "SELECT 1 FROM thread_turns WHERE thread_id=? LIMIT 1", (segment,)).fetchone():
            raise ValueError("分段历史尚未就绪")
        boundary = ""
        params = [segment]
        if cutoff:
            boundary = """ AND t.rollout_ordinal < ? AND t.rollout_end_ordinal <= ?
                           AND t.rollout_end_byte_offset <= ?"""
            params.extend([cutoff[0], *cutoff])
        records = db.execute("""SELECT t.turn_id,t.final_agent_item_id,i.item_id,i.item_json
            FROM thread_turns t LEFT JOIN thread_items i ON i.thread_id=t.thread_id
              AND i.turn_id=t.turn_id AND (i.item_type='userMessage'
              OR (i.item_type='agentMessage' AND i.item_id=t.final_agent_item_id))
            WHERE t.thread_id=? AND t.status='completed'""" + boundary +
            " ORDER BY t.rollout_ordinal,i.rollout_ordinal", params)
        turns = {}
        for turn_id, final, mid, raw in records:
            if complete_only and (not final or raw is None):
                continue
            role, text = codex_item(json.loads(raw))
            if not text or not final or (role == "助手") != (mid == final):
                raise ValueError("轮次不完整")
            turns.setdefault(turn_id, []).append((role, text))
        for turn in turns.values():
            if len(turn) < 2 or turn[-1][0] != "助手" or any(role != "用户" for role, _ in turn[:-1]):
                if complete_only:
                    continue
                raise ValueError("最终答复无法核实")
            messages.extend(turn)
    return messages


def legacy(root, row, project):
    """Replay completed UI events only. Never copy the model input stream."""
    path = session_file(root, row["rollout_path"], row["id"])
    turns, current = [], []
    visible_users, answer = None, None
    with path.open(encoding="utf-8-sig") as file:
        meta = json.loads(file.readline())["payload"]
        if meta["id"] != row["id"] or canonical(meta["cwd"]) != project:
            raise ValueError("会话归属不一致")
        for line in file:
            if not line.endswith("\n"):
                break
            rec = json.loads(line)
            if rec["type"] != "event_msg":
                continue
            event = rec["payload"]
            kind = event["type"]
            if kind == "task_started":
                current = []
                visible_users, answer = [], None
            elif kind == "user_message" and visible_users is not None:
                if event.get("message"):
                    visible_users.append(("用户", event["message"]))
                answer = None
            elif kind == "agent_message" and visible_users:
                answer = event.get("message")
            elif kind == "item_completed":
                role, text = codex_item(event["item"])
                if text:
                    current.append((role, text))
            elif kind == "task_complete":
                # Codex may omit item_completed when saving a fork. Trust only
                # the completed answer corroborated by the final visible event.
                if not current and visible_users and answer and answer == event.get("last_agent_message"):
                    current = visible_users + [("助手", answer)]
                turns.append(current)
                current = []
                visible_users, answer = None, None
            elif kind == "turn_aborted":
                current = []
                visible_users, answer = None, None
            elif kind == "thread_rolled_back":
                count = int(event["num_turns"])
                if count > 0:
                    del turns[-count:]
                current = []
                visible_users, answer = None, None
    return [msg for turn in turns for msg in turn]


def codex_memories(root, ids):
    records = {}
    if not ids:
        return records
    for name in ("memories_v2_1.sqlite", "memories_1.sqlite"):
        store = root / name
        if not store.is_file() or store.resolve() != store:
            continue
        with database(store) as db:
            for tid in sorted(set(ids) - records.keys()):
                row = db.execute("""SELECT raw_memory,rollout_summary FROM stage1_outputs
                    WHERE thread_id=? AND selected_for_phase2=1""", (tid,)).fetchone()
                if row and (row[0] or row[1]):
                    records[tid] = row[0] or row[1]
    for name in ("memories_v2", "memories"):
        folder = root / name / "rollout_summaries"
        for path in sorted(folder.glob("*.md")):
            if not path.resolve().is_relative_to(root.resolve()) or not path.is_file():
                continue
            with path.open(encoding="utf-8-sig") as f:
                key, _, tid = f.readline(512).partition(":")
                tid = tid.strip()
                if key == "thread_id" and tid in ids and tid not in records:
                    records[tid] = f.read().strip()
    return records


def codex(root, project):
    result = Source()
    if not root.is_dir():
        result.warnings.append("未找到 Codex 数据目录")
        return result
    with database(root / "state_5.sqlite") as db:
        fields = {r["name"] for r in db.execute("PRAGMA table_info(threads)")}
        label = "coalesce(name,title)" if {"name","title"} <= fields else "''"
        rows = [r for r in db.execute(f"""
            SELECT id, cwd, updated_at, history_mode, rollout_path, {label} AS label
            FROM threads WHERE archived=0 AND thread_source='user'
            AND agent_role IS NULL AND memory_mode='enabled' AND cwd IS NOT NULL
        """) if canonical(r["cwd"]) == project]
    modern = [r for r in rows if r["history_mode"] == "paginated"]
    if modern:
        with database(root / "thread_history_1.sqlite") as history:
            for row in modern:
                messages = paginated(history, root, row)
                if messages:
                    result.chats.append(Chat(row["id"], row["updated_at"] * 1000, messages, row["label"]))
    for row in rows:
        if row["history_mode"] == "paginated":
            continue
        if row["history_mode"] != "legacy":
            raise ValueError("未知 Codex 会话格式")
        messages = legacy(root, row, project)
        if messages:
            result.chats.append(Chat(row["id"], row["updated_at"] * 1000, messages, row["label"]))
        else:
            result.warnings.append("一条旧版会话没有可读取的已完成事件")
    result.memories = codex_memories(root, {r["id"] for r in rows})
    result.sort()
    return result


def visible_branch(db, row):
    if not row["revert"]:
        return -1, set()
    state = json.loads(row["revert"])
    if not isinstance(state, dict):
        raise ValueError("无法识别 ZCode 回退分支")
    generation = state.get("branchGeneration")
    kept = state.get("keptMessageIDs")
    if (type(generation) is not int or generation < 1 or not isinstance(kept, list)
            or not all(isinstance(mid, str) for mid in kept)):
        raise ValueError("无法识别 ZCode 回退分支")
    edge = db.execute("SELECT sequence FROM message WHERE session_id=? AND id=?",
                      (row["id"], state["branchCutAfterMessageID"])).fetchone()
    if not edge or edge[0] is None:
        raise ValueError("缺少 ZCode 回退边界")
    if generation > 1:
        # Repeated conversation rewinds list the surviving prefix across all branches.
        if state.get("kind") != "conversation_rewind" or state.get("scope") != "conversation":
            raise ValueError("无法识别 ZCode 回退分支")
        prefix = dict(db.execute("SELECT id,sequence FROM message WHERE session_id=? AND sequence<=?",
                                 (row["id"], edge[0])))
        target = prefix.get(state.get("targetMessageID"))
        if target is None or any(mid not in prefix or prefix[mid] >= target for mid in kept):
            raise ValueError("无法确认 ZCode 回退内容")
    return edge[0], set(kept)


def zcode_messages(db, row):
    cut, keep = visible_branch(db, row)
    rows = db.execute("""
        SELECT m.id,m.sequence,json_extract(m.data,'$.role') AS role,
               json_extract(p.data,'$.text') AS body
        FROM message m JOIN part p ON m.id=p.message_id AND m.session_id=p.session_id
        WHERE m.session_id=? AND json_extract(p.data,'$.type')='text'
          AND NOT coalesce(json_extract(p.data,'$.synthetic'),0)
          AND NOT coalesce(json_extract(p.data,'$.ignored'),0)
          AND json_extract(m.data,'$.semantics.uiVisibility')='visible'
          AND json_extract(m.data,'$.semantics.transcriptVisibility')='visible'
          AND ((json_extract(m.data,'$.role')='user'
                AND json_extract(m.data,'$.semantics.origin')='real_user')
            OR (json_extract(m.data,'$.role')='assistant'
                AND json_extract(m.data,'$.semantics.origin')='agent_runtime'
                AND json_extract(m.data,'$.finish') IN ('stop','completed')))
        ORDER BY m.sequence,p.sequence
    """, (row["id"],))
    out = []
    for msg in rows:
        if cut >= 0 and msg["sequence"] <= cut and msg["id"] not in keep:
            continue
        if msg["body"]:
            out.append(("用户" if msg["role"] == "user" else "助手", msg["body"]))
    return out


def zcode_memories(root, project):
    base = root / "cli/memories/projects"
    matches = list(base.glob("*-" + fingerprint(project)[:16]))
    if not matches:
        return {}
    if len(matches) != 1 or not matches[0].resolve().is_relative_to(root.resolve()):
        raise ValueError("ZCode 项目记忆目录不唯一或位置异常")
    folder = matches[0] / "memory"
    files = sorted(folder.glob("*.md"), key=lambda p: (p.name != "MEMORY.md", p.name))
    records = {}
    for path in files:
        if path.is_symlink() or not path.resolve().is_relative_to(matches[0].resolve()):
            continue
        content = path.read_text(encoding="utf-8-sig").strip()
        if content:
            records[path.name] = content
    return records


def zcode(root, project):
    result = Source()
    if not root.is_dir():
        result.warnings.append("未找到 ZCode 数据目录")
        return result
    with database(root / "v2/tasks-index.sqlite") as db:
        fields = {r["name"] for r in db.execute("PRAGMA table_info(tasks)")}
        label = "title" if "title" in fields else "''"
        ids = {r["task_id"]:r["label"] for r in db.execute(f"""
            SELECT task_id,workspace_path, {label} AS label FROM tasks
            WHERE deleted=0 AND archived=0 AND coalesce(cli_deleted,0)=0
        """) if r["workspace_path"] and canonical(r["workspace_path"]) == project}
    if ids:
        with database(root / "cli/db/db.sqlite") as db:
            for row in db.execute("""
                SELECT id,directory,time_updated,revert FROM session
                WHERE parent_id IS NULL AND task_type='interactive'
                  AND time_deleted IS NULL AND time_archived IS NULL
            """):
                if row["id"] not in ids or canonical(row["directory"]) != project:
                    continue
                try:
                    messages = zcode_messages(db, row)
                except (KeyError, ValueError) as exc:
                    result.warnings.append(f"已跳过会话 {row['id']}，{exc}")
                    continue
                if messages:
                    result.chats.append(Chat(row["id"], row["time_updated"], messages, ids[row["id"]]))
    result.memories = zcode_memories(root, project)
    result.sort()
    return result
