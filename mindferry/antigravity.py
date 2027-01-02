"""Read-only Google Antigravity App project and conversation adapter."""
import json
import os
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit

from .sources import canonical, database


def local_folder(uri):
    parsed = urlsplit(uri)
    if (parsed.scheme != "file" or parsed.netloc.lower() not in ("", "localhost")
            or parsed.query or parsed.fragment or re.search(r"%(?![0-9a-fA-F]{2})", uri)):
        raise ValueError("非本机目录")
    raw = unquote(parsed.path, errors="strict")
    if os.name == "nt" and re.match(r"^/[A-Za-z]:/", raw):
        raw = raw[1:]
    path = Path(raw)
    if (not path.is_absolute() or raw.startswith(("//", "\\")) or "\\" in raw
            or ".." in path.parts or "\x00" in raw):
        raise ValueError("目录格式异常")
    return str(path)


def regular(path):
    return path.resolve() == path and not path.is_symlink() and path.is_file()


def definitions(home):
    folder = home / ".gemini/config/projects"
    if not folder.is_dir() or folder.resolve() != folder:
        return
    for path in sorted(folder.glob("*.json")):
        try:
            if not regular(path) or path.stat().st_size > 2_000_000:
                continue
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            if data["id"] != path.stem or "sidecar" in data:
                continue
            roots = [local_folder(x["folderUri"]) for x in data["projectResources"]["resources"]]
            if (roots and all(Path(root).name and not Path(root).is_relative_to(home / ".gemini")
                              for root in roots) and isinstance(data.get("name", ""), str)):
                yield data["id"], data.get("name"), roots
        except (OSError, KeyError, TypeError, ValueError, AttributeError, RuntimeError):
            continue


def summaries(home, projects):
    index = home / ".gemini/antigravity/conversation_summaries.db"
    if not projects or not regular(index):
        return
    with database(index) as db:
        children = {row[0] for row in db.execute("SELECT conversation_id FROM conversation_parents")}
        archived = {row[0] for row in db.execute(
            "SELECT DISTINCT conversation_id FROM conversations_fts WHERE archived=1")}
        for row in db.execute("""
            SELECT conversation_id AS id,project_id,workspace_uris,title,status,step_count,
                   not_fully_idle,killed
            FROM conversation_summaries
            WHERE parent_conversation_id='' AND nesting_depth=0 AND battle_id=''
              AND winning_conversation_id='' AND app_data_dir='antigravity' AND agent_name=''
            ORDER BY last_modified_time DESC,conversation_id"""):
            tid, pid = row["id"], row["project_id"]
            if (pid not in projects or tid in children or tid in archived
                    or not isinstance(tid, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", tid)):
                continue
            try:
                uris = json.loads(row["workspace_uris"])
                if (isinstance(uris, list) and uris
                        and all(canonical(local_folder(uri)) in projects[pid] for uri in uris)):
                    yield pid, dict(row)
            except (TypeError, AttributeError, ValueError, OSError):
                continue


def user_text(event):
    if event.get("source") != "USER_EXPLICIT" or event.get("status") != "DONE":
        return ""
    text = event.get("content", "").strip()
    if text.startswith("<USER_REQUEST>"):
        # The envelope can also contain environment and user settings.
        if text.count("<USER_REQUEST>") != 1 or text.count("</USER_REQUEST>") != 1:
            return ""
        return text[len("<USER_REQUEST>"):text.index("</USER_REQUEST>")].strip()
    if re.search(r"</?(?:USER_REQUEST|ADDITIONAL_METADATA|USER_SETTINGS_CHANGE)>", text):
        return ""
    return text


def events(path):
    with path.open(encoding="utf-8-sig") as file:
        for line in file:
            yield json.loads(line)


def aligned(compact, full, missing):
    """The two log views have the same ordering, but DB indices need not be dense in them."""
    previous = -1
    for event in compact:
        idx = event["step_index"]
        if type(idx) is not int or idx <= previous or idx not in missing:
            raise ValueError("步骤编号异常")
        if idx > previous + 1:
            # An omitted step can invalidate an earlier reply before a new input.
            yield None
        previous = idx
        if full is not None:
            other = next(full, None)
            if not other or any(event.get(k) != other.get(k) for k in ("step_index", "type", "source", "status")):
                raise ValueError("两份日志错位")
            if event["type"] in ("USER_INPUT", "PLANNER_RESPONSE"):
                truncated = event.get("truncated_fields", [])
                same_calls = bool(event.get("tool_calls")) == bool(other.get("tool_calls"))
                if (("content" not in truncated and event.get("content") != other.get("content"))
                        or ("tool_calls" not in truncated and not same_calls)):
                    raise ValueError("两份日志内容不一致")
                event = other
        if event["type"] in ("USER_INPUT", "PLANNER_RESPONSE") and (
                "content" in event.get("truncated_fields", []) or "tool_calls" in event.get("truncated_fields", [])):
            raise ValueError("缺少未截断的原文")
        missing.remove(idx)
        yield event
    if full is not None and next(full, None) is not None:
        raise ValueError("两份日志行数不一致")


def project_turns(rows):
    result, omitted, question, reply = [], 0, None, ""
    for event in rows:
        if event is None:
            reply = ""
        elif event["type"] == "USER_INPUT":
            if question is not None:
                if question and reply:
                    result.extend([("用户", question), ("助手", reply)])
                else:
                    omitted += 1
            # Even injected or unrecognised inputs end the previous candidate.
            question, reply = user_text(event), ""
        elif question:
            # Never search backwards past tool activity or a canceled response.
            reply = ""
            if (event["type"] == "PLANNER_RESPONSE" and event.get("source") == "MODEL"
                    and event.get("status") == "DONE" and not event.get("tool_calls")
                    and not event.get("error")):
                reply = event.get("content", "").strip()
    if question and reply:
        result.extend([("用户", question), ("助手", reply)])
    elif question is not None:
        omitted += 1
    return result, omitted


def read(home, row):
    root = home / ".gemini/antigravity"
    tid = row["id"]
    if row["status"] != "CASCADE_RUN_STATUS_IDLE" or row["not_fully_idle"] or row["killed"]:
        raise ValueError("未正常空闲")
    annotation = root / "annotations" / (tid + ".pbtxt")
    if annotation.exists() and (not regular(annotation) or re.search(
            r"(?im)^\s*archived\s*:\s*(?:true|1)\b", annotation.read_text(encoding="utf-8-sig"))):
        raise ValueError("存在归档标记或批注位置异常")
    path = root / "conversations" / (tid + ".db")
    logs = root / "brain" / tid / ".system_generated/logs"
    compact, full = logs / "transcript.jsonl", logs / "transcript_full.jsonl"
    if not regular(path) or not regular(compact) or (full.exists() and not regular(full)):
        raise ValueError("日志位置异常")
    files = [compact, full] if full.exists() else [compact]

    def stamps():
        return [(s.st_ino, s.st_size, s.st_mtime_ns) for s in (p.stat() for p in files)]

    before = stamps()
    with database(path) as db:
        if [r[0] for r in db.execute("SELECT cascade_id FROM trajectory_meta")] != [tid]:
            raise ValueError("轨迹与会话不匹配")
        steps = {idx: (kind, state) for idx, kind, state in db.execute("SELECT idx,step_type,status FROM steps")}
    if not steps or len(steps) != row["step_count"] or min(steps) != 0 or max(steps) != len(steps)-1:
        raise ValueError("汇总与轨迹未对齐")
    missing = set(steps)
    rows = aligned(events(compact), events(full) if full in files else None, missing)
    messages, omitted = project_turns(rows)
    if before != stamps() or max(steps) in missing:
        raise ValueError("日志正在变化或缺少尾部步骤")
    # App 2.43.1 can omit internal (15,3) steps in both views. Never synthesize
    # a message for them, or bridge gaps that could contain a user boundary.
    if any(steps[i] != (15, 3) for i in missing):
        raise ValueError("日志缺少无法核实的步骤")
    return messages, omitted, sorted(missing)
