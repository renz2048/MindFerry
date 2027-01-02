"""Native conversation stores. Append only to a verified MindFerry-owned branch."""
from contextlib import closing, ExitStack
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3

from . import catalog, native, sources, transcripts, transfer, wsl_sync
from .bridge import Bridge, save
from .native import dump, now, uid


def check_file(root, path):
    if (not path.is_relative_to(root) or path.resolve() != path or path.is_symlink()
            or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1))):
        raise ValueError("目标文件位置异常")
    return path


def directory(member):
    if member["agent"] == "antigravity":
        raise ValueError("Antigravity 仅支持接收交接文件")
    if len(member["roots"]) != 1 or member.get("wsl"):
        raise ValueError("仅支持本机单根项目写入")
    path = Path(member["roots"][0])
    if not path.is_dir() or path.resolve() != path:
        raise ValueError("项目目录已变化或不可访问")
    return path


def dsh_key(path):
    # DSH v4 encodes non-ASCII UTF-16 code units separately.
    text = re.sub(r"[/\\:]+", "-", str(path)).lstrip("-") or "root"
    raw = text.encode("utf-16-le")
    slug = ""
    for i in range(0, len(raw), 2):
        n = int.from_bytes(raw[i:i+2], "little")
        slug += chr(n) if n < 128 and (chr(n).isalnum() or chr(n) in "._-") else f"~{n:04X}"
    return "--" + slug[:251] + "--"


def dsh_data(home, member):
    path = wsl_sync.local_store(home, "dsh")
    payload = path.read_bytes()
    registry = json.loads(payload.decode("utf-8-sig"))
    if registry["unit"] != {"name": "workspace", "version": 3}:
        raise ValueError("仅支持 DSH v3 工作区")
    tables = registry["tables"]
    for wid in registry["global"]["workspaceIds"]:
        ws = tables["workspaces"][wid]
        env = ws["defaultEnvironmentId"]
        roots = [r["path"] for r in tables["environments"][env]["resources"] if r["kind"] == "dir"]
        if catalog.project(home, "dsh", [wid, env], "x", roots, "", 0)["id"] == member["id"]:
            return path, payload, registry, ws
    raise ValueError("DSH 工作区绑定已变化")


def wb_data(home, member):
    dbfile = wsl_sync.local_store(home, "workbuddy")
    with sources.database(dbfile) as db:
        fields = {r[1] for r in db.execute("PRAGMA table_info(sessions)")}
        if not {"status", "created_at", "updated_at", "title", "transport", "mode", "source_mode",
                "last_activity_at", "user_id", "project_id"} <= fields:
            raise ValueError("WorkBuddy 会话表版本不兼容")
        space = "space_id" if "space_id" in fields else "NULL"
        rows = db.execute(f"""SELECT id,cwd,user_id,project_id,{space} FROM sessions
                           WHERE deleted_at IS NULL AND coalesce(is_background_automation,0)=0
                           AND user_id IS NOT NULL AND coalesce(transport,'local')='local'""")
        selected = [(tid, cwd, user, team, sid) for tid, cwd, user, team, sid in rows if cwd and
                    catalog.project(home, "workbuddy", [user, team, sid], "x", [cwd], "", 0)["id"] == member["id"]]
    if not selected or not selected[0][2] or any(t or sid for _, _, _, t, sid in selected):
        raise ValueError("仅支持已有会话的个人工作空间，团队或未标明账号的工作空间请使用材料交接")
    # Retain the original bucket naming convention, including Unicode and WSL roots.
    ids = {r[0] for r in selected}
    buckets = {p.parent for p in (dbfile.parent / "projects").glob("*/*.jsonl")
               if p.stem in ids and p.resolve() == p}
    if len(buckets) != 1:
        raise ValueError("WorkBuddy 日志目录无法唯一匹配")
    return dbfile, selected[0][1], selected[0][2], buckets.pop()


def codec():
    try:
        from compression import zstd
    except ImportError:
        import zstandard as zstd
    return zstd


def check(home, member):
    path = directory(member)
    agent = member["agent"]
    if agent == "workbuddy":
        dbfile, _, user, bucket = wb_data(home, member)
        return catalog.key(dbfile.stat().st_ino, user, str(bucket))
    if agent == "dsh":
        codec()
        _, raw, _, _ = dsh_data(home, member)
        return hashlib.sha256(raw).hexdigest()
    root = home / ("." + agent)
    dbfile = check_file(root, root / transfer.INDEX[agent])
    with sources.database(dbfile) as db:
        pid = transfer.project_id(db, agent, path)
        if not pid or catalog.project(home, agent, pid, "x", [str(path)], "", 0)["id"] != member["id"]:
            raise ValueError("目标原生项目绑定不唯一或已变化")
        if agent == "codex":
            fields = {r[1] for r in db.execute("PRAGMA table_info(threads)")}
            if not {"model_provider","cli_version","source","approval_mode","sandbox_policy","rollout_path"} <= fields:
                raise ValueError("Codex 历史库版本不兼容")
            check_file(root, root / transfer.sidebar.DESKTOP)
            wsl_sync.codex_state(root, path, member["name"])
        else:
            with sources.database(check_file(root, root / "cli/db/db.sqlite")) as cli:
                if not cli.execute("""SELECT 1 FROM session_entry e JOIN session s ON s.id=e.session_id
                        WHERE e.type='runtime/model_selection' AND s.parent_id IS NULL
                        AND s.time_deleted IS NULL LIMIT 1""").fetchone():
                    raise ValueError("请先在 ZCode 完成一次本机会话")
    return catalog.key(pid, dbfile.stat().st_ino)


def read(home, member, tid):
    """Return None only for an absent native ID. Missing logs or a moved entry are errors."""
    agent = member["agent"]
    root = home / ("." + agent)
    if not re.fullmatch(r"[A-Za-z0-9_-]+", tid):
        raise ValueError("会话编号异常")
    match = next((rows for p, rows in catalog.entries_for(home, agent) if p["id"] == member["id"]), None)
    if match is None:
        raise ValueError("目标已移动")
    if agent in catalog.NATIVE:
        row = next((r for r in match if r["id"] == tid), None)
        with sources.database(root / transfer.INDEX[agent]) as db:
            query = "SELECT * FROM threads WHERE id=?" if agent == "codex" else "SELECT * FROM tasks WHERE task_id=?"
            original = db.execute(query, (tid,)).fetchone()
            if not original:
                return None
            if not row:
                raise ValueError("目标会话已归档、停用或更换了项目")
            if agent == "codex":
                if row["history_mode"] != "legacy":
                    return catalog.codex_text(root, row)
                return sources.legacy(root, original, sources.canonical(row["cwd"]))
            return catalog.zcode_text(root, row)
    if tid not in match:
        return None
    msgs, omitted = transcripts.read(root, agent, tid, member["roots"])
    if omitted:
        raise ValueError("目标存在未完成或跳过的轮次")
    return msgs


def encode_dsh(tid, path, title, rounds, start, seq):
    stamp = now()
    rows = []
    if not start:
        rows.append(dict(type="session", id=tid, version=4, cwd=str(path), createdAt=stamp,
                         isSeeded=False, delegationDepth=0, agentPreset="standard"))

    def emit(kind, data, surface=False):
        nonlocal seq
        event = dict(type=kind, data=data, seq=seq, time=stamp)
        if surface:
            event["surfaceOp"] = "append"
        rows.append(event)
        seq += 1

    for n, turn in enumerate(rounds, start+1):
        emit("turn/start", dict(turn=n))
        emit("step/start", dict(turn=n, step=1))
        if n == 1:
            head = dict(id=uid(), role="system", content=[], source=dict(kind="system-prompt"))
            emit("system/message", dict(turn=n, step=1, message=head), True)
        for role, text in turn:
            message = dict(id=uid(), content=[dict(type="text", text=text)])
            if role == "用户":
                emit("user/message", dict(message, role="user", source=dict(kind="user")), True)
            else:
                msg = dict(message, role="assistant", source=dict(kind="model", provider="mindferry", model="import"))
                emit("assistant/message", dict(turn=n, step=1, message=msg, stream=[]), True)
        emit("step/end", dict(turn=n, step=1))
        emit("turn/end", dict(turn=n, reason=dict(kind="completed")))
    if not start:
        emit("session/title", dict(title=title, messageSeqs=[], source=dict(kind="user")))
    zstd = codec()
    if hasattr(zstd, "CompressionParameter"):
        def compress(raw):
            return zstd.compress(raw, options={zstd.CompressionParameter.checksum_flag: 1})
    else:
        compress = zstd.ZstdCompressor(write_checksum=True).compress
    return b"".join(compress((dump(row)+"\n").encode()) for row in rows)


def encode_wb(tid, cwd, rounds, parent):
    rows = []
    for turn in rounds:
        if len(turn) != 2 or "</user_query>" in turn[0][1]:
            raise ValueError("WorkBuddy 仅支持单问单答的完整轮次")
        rid = uid()
        for role, text in turn:
            user = role == "用户"
            meta = dict(conversationRequestId=rid)
            item = dict(type="message", role="user" if user else "assistant", providerData=meta,
                        id=uid(), cwd=cwd, sessionId=tid, timestamp=now())
            if parent:
                item["parentId"] = parent
            if user:
                meta["startsNewUserRequest"] = True
                item["content"] = [dict(type="input_text", text="<user_query>"+text+"</user_query>")]
            else:
                item["status"] = "completed"
                meta.update(messageId=uid(), stepSeq=1)
                item["content"] = [dict(type="output_text", text=text)]
            rows.append(item)
            parent = item["id"]
        parent_id, parent = parent, uid()
        rows.append(dict(type="acp-terminal-state", id=parent, parentId=parent_id, cwd=cwd,
                         requestId=rid, rootRequestId=rid, attempt=1, stopReason="end_turn", timestamp=now()))
    return "".join(dump(row)+"\n" for row in rows).encode()


def log_location(home, member, tid):
    root = home / ("." + member["agent"])
    agent = member["agent"]
    if agent == "dsh":
        file = root / "sessions" / dsh_key(directory(member)) / tid / "session.v4.jsonl.zstd"
    elif agent == "workbuddy":
        file = wb_data(home, member)[3] / (tid + ".jsonl")
    else:
        with sources.database(root / "state_5.sqlite") as db:
            row = db.execute("SELECT rollout_path,history_mode FROM threads WHERE id=?", (tid,)).fetchone()
            if not row or row[1] != "legacy":
                raise ValueError("Codex 已切换存储版本，请保留独立分支")
            file = sources.session_file(root, row[0], tid)
    return check_file(root, file)


def seal(home, member, tid):
    """Physical evidence prevents appending to changed or partially written logs."""
    if member["agent"] == "codex":
        with sources.database(home / ".codex/state_5.sqlite") as db:
            if db.execute("SELECT 1 FROM threads WHERE id=? AND history_mode='paginated'", (tid,)).fetchone():
                return "paginated"  # Readable, never append to a paginated history.
    if member["agent"] == "zcode":
        with sources.database(home / ".zcode/cli/db/db.sqlite") as db:
            pairs = [tuple(r) for r in db.execute("""SELECT m.id,m.sequence,m.data,p.sequence,p.data
                FROM message m LEFT JOIN part p ON p.message_id=m.id AND p.session_id=m.session_id
                WHERE m.session_id=? ORDER BY m.sequence,p.sequence""", (tid,))]
            return catalog.key(pairs)
    path = log_location(home, member, tid)
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def append_zcode(db, tid, path, messages):
    sample = db.execute("""SELECT data FROM cli.session_entry WHERE session_id=?
                           AND type='runtime/model_selection'""", (tid,)).fetchone()
    if not sample or db.execute("SELECT revert FROM cli.session WHERE id=?", (tid,)).fetchone()[0]:
        raise ValueError("缺少模型记录或存在回退")
    model = json.loads(sample[0])["modelSelection"]
    seq = db.execute("SELECT max(sequence)+1 FROM cli.message WHERE session_id=?", (tid,)).fetchone()[0]
    stamp = now()
    parent = turn = None
    for i, (role, text) in enumerate(messages):
        parent, turn = native.zcode_message(db, tid, seq+i, stamp+i, role, text,
                                            str(path), model, parent, turn)
    db.execute("UPDATE cli.session SET time_updated=? WHERE id=?", (stamp+len(messages), tid))
    db.execute("""UPDATE tasks SET updated_at=?,searchable_text=substr(coalesce(searchable_text,'')||?,1,50000)
                  WHERE task_id=?""", (stamp+len(messages), "\n"+"\n".join(t for _, t in messages), tid))


def write(home, member, tid, title, batch, start, expected):
    agent, path = member["agent"], directory(member)
    root = home / ("." + agent)
    bridge = Bridge(path, home=home)
    wsl_sync.idle(agent)
    if bridge.folder.resolve() != home.resolve() / ".mindferry" / bridge.folder.name:
        raise ValueError("备份目录异常")
    backups = bridge.folder / "backups"
    if backups.resolve() != backups:
        raise ValueError("备份位置异常")
    messages = [m for turn in batch for m in turn]
    if not start and agent in catalog.NATIVE:
        entry = dict(id=tid, title=title, messages=messages)
        with sources.database(root / transfer.INDEX[agent]) as db:
            pid = transfer.project_id(db, agent, path)
        if not pid:
            raise ValueError("原生项目缺失")
        plan = dict(target=agent, name=member["name"], path=str(path), entries=[entry], memory="")
        return transfer.apply(bridge, plan, expected=(pid, [tid]))["backup"]

    folder = backups / f"{now()}-{agent}-{uid()[:8]}"
    created = []
    file = None
    tail = b""
    registry = None
    if agent == "dsh":
        registry, raw, data, ws = dsh_data(home, member)
        folder.mkdir(parents=True, mode=0o700)
        (folder / "workspace.json").write_bytes(raw)
        if not start:
            ws["sessionIds"].insert(0, tid)
            ws["updatedAt"] = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    else:
        dbfile = wsl_sync.local_store(home, agent) if agent != "zcode" else root / transfer.INDEX[agent]
    if agent != "zcode":
        file = log_location(home, member, tid)
        if start:
            original = file.read_bytes()
            (folder if registry else backups).mkdir(exist_ok=True, parents=True, mode=0o700)
        if agent == "dsh":
            seq = sum(1 for _ in transcripts.events(file))-1 if start else 0
            tail = encode_dsh(tid, path, title, batch, start, seq)
        elif agent == "workbuddy":
            _, cwd, user, _ = wb_data(home, member)
            parent = json.loads(original.splitlines()[-1])["id"] if start else None
            tail = encode_wb(tid, cwd, batch, parent)
        else:
            meta = json.loads(original.splitlines()[0])["payload"]
            tail = native.codex_rollout(tid, path, now(), meta["model_provider"],
                                        meta["cli_version"], messages).split(b"\n", 1)[1]
    with ExitStack() as stack:
        db = None
        if not registry:
            db = stack.enter_context(closing(sqlite3.connect(dbfile.as_uri()+"?mode=rw", uri=True, timeout=4)))
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA foreign_keys=ON")
            files = {"main": dbfile}
            if agent == "zcode":
                files["cli"] = root / "cli/db/db.sqlite"
                db.execute("ATTACH DATABASE ? AS cli", (files["cli"].as_uri()+"?mode=rw",))
            transfer.snapshot(db, files, folder)
            db.execute("BEGIN IMMEDIATE")
        if file and start:
            (folder / file.name).write_bytes(original)
        (folder / "import.json").write_text(dump(dict(session=tid, priorTurns=start,
            path=str(file or dbfile))), encoding="utf8")
        wsl_sync.idle(agent)
        if start and seal(home, member, tid) != expected:
            raise ValueError("目标内容已变化")
        if registry and registry.read_bytes() != raw:
            raise ValueError("DSH 工作区已变化")
        appended = False
        try:
            if file and start:
                if hashlib.sha256(original).hexdigest() != expected:
                    raise ValueError("目标文件已变化")
                with file.open("ab") as stream:
                    if stream.tell() != len(original):
                        raise ValueError("目标文件长度已变化")
                    stream.write(tail)
                    stream.flush()
                    os.fsync(stream.fileno())
                    appended = True
            elif file:
                native.write_new(root, file, tail, created)
            if agent == "workbuddy":
                if not start:
                    native.write_new(root, file.with_suffix(".acp-session.json"),
                                     dump(dict(acpSessionId=tid)).encode(), created)
                    native.insert(db, "sessions", id=tid, cwd=cwd, title=title, user_id=user, status="completed",
                                  created_at=now(), updated_at=now(), last_activity_at=now(),
                                  source_mode="craft", mode="craft", transport="local")
                else:
                    db.execute("UPDATE sessions SET updated_at=?,last_activity_at=? WHERE id=?", (now(),now(),tid))
            elif agent == "codex":
                db.execute("UPDATE threads SET updated_at=?,updated_at_ms=? WHERE id=?", (now()//1000, now(), tid))
            elif agent == "zcode":
                append_zcode(db, tid, path, messages)
            elif not start:
                save(registry, dump(data))
            if db:
                db.commit()
        except Exception:
            if db:
                db.rollback()
            if appended and file.read_bytes() == original + tail:
                with file.open("r+b") as stream:
                    stream.truncate(len(original))
            for f in created:
                f.unlink(missing_ok=True)
            raise
    return str(folder)
