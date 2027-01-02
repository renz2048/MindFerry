"""Read-only local project inventory. No history bodies are opened on discovery."""
from collections import defaultdict
import json
import re
import sqlite3
import subprocess
from pathlib import Path, PurePosixPath

from . import antigravity, devices, sidebar, sources, transcripts, transport
from .bridge import redact
from .native import dump
from .sources import canonical, database, fingerprint
from .transfer import INDEX, registered

NAMES = {"codex": "Codex", "zcode": "ZCode", "dsh": "DSH", "workbuddy": "WorkBuddy",
         "antigravity": "Antigravity"}
NATIVE = {"codex", "zcode"}
ERRORS = (OSError, sqlite3.Error, KeyError, ValueError, TypeError, AttributeError, IndexError)


def key(*parts):
    return fingerprint(dump(parts))


def project(home, agent, native, name, paths, scope, count):
    roots = [str(Path(sources.normal_path(p))) for p in paths if p]
    if not roots or not all(Path(p).is_absolute() for p in roots):
        raise ValueError("缺少有效的本机项目根")
    profile = ".gemini" if agent == "antigravity" else "." + agent
    identity = key(agent, canonical(home / profile), native, [canonical(p) for p in roots])
    return dict(id=identity, agent=agent, name=redact(name or Path(roots[0]).name),
                roots=roots, scope=scope, count=count, readable=True)


def dsh_projects(home):
    data = json.loads((home / ".dsh/storages/workspace.json").read_text(encoding="utf-8-sig"))
    if data["unit"] != {"name": "workspace", "version": 3}:
        raise ValueError("不支持的工作区格式")
    tables, state = data["tables"], data["global"]
    archived = set(state.get("archivedSessionIds", []))
    for wid in state["workspaceIds"]:
        row = tables["workspaces"][wid]
        env = row["defaultEnvironmentId"]
        resources = tables["environments"][env]["resources"]
        if not resources or any(r["kind"] != "dir" for r in resources):
            continue
        ids = sorted(set(row["sessionIds"]) - archived)
        item = project(home, "dsh", [wid, env], row.get("title"), [r["path"] for r in resources],
                       "工作区 " + wid[:8], len(ids))
        yield item, ids


def workbuddy_projects(home):
    with database(home / ".workbuddy/workbuddy.db") as db:
        fields = {r["name"] for r in db.execute("PRAGMA table_info(sessions)")}
        space = "space_id" if "space_id" in fields else "NULL"
        rows = db.execute(f"""SELECT cwd,user_id,project_id,{space},id
                              FROM sessions WHERE cwd IS NOT NULL AND cwd!='' AND deleted_at IS NULL
                              AND coalesce(is_background_automation,0)=0
                              ORDER BY 1,2,3,4,5""")
        scopes = defaultdict(list)
        for cwd, user, team, sid, tid in rows:
            scopes[cwd, user, team, sid].append(tid)
        session_paths = {canonical(entry[0]) for entry in scopes}
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='workspaces'").fetchone():
            for (cwd,) in db.execute("SELECT path FROM workspaces ORDER BY last_opened_at DESC"):
                if cwd and (wsl_unc(cwd) or canonical(cwd) not in session_paths):
                    scope = "本机工作空间" + (" · WSL" if wsl_unc(cwd) else "")
                    p = project(home, "workbuddy", ["workspace"], None, [cwd], scope, 0)
                    p["readable"] = False
                    yield p, []
        for (cwd, user, team, sid), ids in scopes.items():
            account = key(user, sid)[:8] if user else "未知"
            scope = "账号 " + account + (" · 团队 " + str(team)[:12] if team else " · 无协作项目")
            p = project(home, "workbuddy", [user, team, sid], None, [cwd], scope, len(ids))
            p["team"] = team
            p["readable"] = bool(user)
            yield p, ids


def codex_members(root, db, projects):
    assignments, hosts, loose, mapping = {}, {}, [], {}
    if (root / sidebar.DESKTOP).exists():
        with database(root / sidebar.DESKTOP) as desktop:
            load, _ = sidebar.settings(desktop, "main")
            assignments = load(sidebar.ASSIGNMENTS)
            hosts = load(sidebar.HOSTS)
            loose = load("projectless-thread-ids", list)
            maps = load(sidebar.MAPPING)
            matches = [v for k, v in maps.items() if k.startswith("local:")
                       and canonical(k[6:]) == canonical(root)]
            if len(matches) > 1:
                raise ValueError("本地主机映射不唯一")
            mapping = matches[0] if matches else {}
    rows = db.execute("""SELECT id,cwd,project_id,history_mode,rollout_path,coalesce(name,title,'') AS label
                         FROM threads WHERE archived=0 AND thread_source='user' AND agent_role IS NULL
                         AND memory_mode='enabled' AND cwd IS NOT NULL""")
    for row in rows:
        tid, pid = row["id"], row["project_id"]
        if tid in loose or hosts.get(tid, "local") != "local":
            continue
        if tid in assignments:
            assigned = assignments[tid]
            if assigned.get("projectKind") != "local":
                continue
            legacy = assigned["projectId"]
            actual = mapping.get(legacy, legacy)
            if pid and pid != actual:
                continue
            pid = actual
        if pid in projects and canonical(row["cwd"]) in projects[pid]:
            yield pid, dict(row)


def zcode_members(db, projects):
    for row in db.execute("""SELECT task_id AS id,workspace_path AS cwd,project_id,
                                    title AS label,task_status
                             FROM tasks WHERE deleted=0 AND archived=0 AND coalesce(cli_deleted,0)=0
                             AND host_id='local' AND provider IS NOT NULL AND workspace_path IS NOT NULL"""):
        pid = row["project_id"]
        if pid in projects and canonical(row["cwd"]) in projects[pid]:
            yield pid, dict(row)


def wsl_unc(path):
    return sources.normal_path(path).replace("/", "\\").casefold().startswith(("\\\\wsl.localhost\\", "\\\\wsl$\\"))


def native_projects(home, agent):
    root = home / ("." + agent)
    with database(root / INDEX[agent]) as db:
        names, roots, members = {}, defaultdict(list), defaultdict(list)
        for pid, label, path in registered(db, agent):
            if path and (not sources.normal_path(path).startswith("\\\\") or wsl_unc(path)):
                names[pid] = label
                roots[pid].append(path)
        paths = {pid: {canonical(p) for p in group} for pid, group in roots.items()}
        rows = codex_members(root, db, paths) if agent == "codex" else zcode_members(db, paths)
        for pid, row in rows:
            members[pid].append(row)
        for pid, group in roots.items():
            item = project(home, agent, pid, names[pid], group, "本机 · " + str(pid)[:8], len(members[pid]))
            yield item, members[pid]


def antigravity_projects(home):
    definitions = list(antigravity.definitions(home))
    paths = {pid: {canonical(p) for p in roots} for pid, _, roots in definitions}
    members = defaultdict(list)
    for pid, row in antigravity.summaries(home, paths):
        members[pid].append(row)
    for pid, title, roots in definitions:
        rows = members[pid]
        yield project(home, "antigravity", pid, title, roots, "本机 · " + pid[:8], len(rows)), rows


def entries_for(home, agent):
    if agent in NATIVE:
        return native_projects(home, agent)
    return {"dsh": dsh_projects, "workbuddy": workbuddy_projects,
            "antigravity": antigravity_projects}[agent](home)


def wsl_sources(home, warnings):
    """Only query WSL profiles registered with this ZCode installation."""
    root = home / ".zcode"
    profiles = {}
    with database(root / INDEX["zcode"]) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='hosts'").fetchone():
            return {}
        if "target_json" not in {r[1] for r in db.execute("PRAGMA table_info(hosts)")}:
            return {}
        for host, raw in db.execute("SELECT host_id,target_json FROM hosts WHERE kind='wsl'"):
            target = devices.read_json(raw, {})
            if target.get("distro"):
                profiles[host] = (target, {})
        for row, kind, target, _, path in devices.cached_devices(db):
            if kind != "wsl" or not target.get("distro"):
                continue
            host, pid = row["host_id"], row["remote_project_id"]
            _, cached = profiles.setdefault(host, (target, {}))
            cached[pid, path] = dict(host=host, project=pid, path=path, count=None, name=row["cached_name"],
                                     remoteId=key(host, row["entry_id"], path))
    if not profiles:
        return {}
    try:
        running = devices.running_distros()
    except (OSError, subprocess.SubprocessError, ValueError):
        running = set()
        warnings.append("无法核实 WSL 运行状态，请检查 WSL 后刷新")
    result = {}
    for host, (target, cached) in profiles.items():
        distro, user = target["distro"], target.get("user")
        if not isinstance(distro, str) or not re.fullmatch(r"[\w][\w .-]*", distro):
            continue
        route = dict(mode="wsl", device=distro, path="/", source=dict(host=host, user=user))
        live = {}
        reason = "WSL 未运行，请启动对应发行版后刷新"
        if distro.casefold() in running:
            try:
                rows = transport.exchange(route, "inventory")["projects"]
                live = {(r["project"], r["path"]): r for r in rows if r["host"] in (host, "local")}
                reason = "WSL 索引中未找到该缓存项目，请在 ZCode 核对"
            except (ValueError, KeyError, TypeError, OSError):
                reason = "无法读取 WSL 项目索引，请检查 Python 3、SQLite 和用户"
                warnings.append(f"{distro} · {reason}")
        for pair, row in (cached | live).items():
            path = row["path"]
            if not path or not isinstance(path, str):
                continue
            machine = dict(route, path=path, source=dict(host=row["host"], project=row["project"], user=user))
            try:
                dest = devices.wsl_path(distro, path) if pair in live else None
            except (OSError, ValueError):
                dest = None
            pid = key("zcode-wsl", canonical(root), distro.casefold(), user, row["host"], *pair)
            scope = "WSL · " + distro + (" · " + user if user else "") + " · " + str(pair[0] or pid)[:8]
            name = row["name"] or cached.get(pair, {}).get("name") or PurePosixPath(path).name or "WSL"
            view = dict(id=pid, agent="zcode", wsl=True, name=redact(name), roots=[path],
                        cached=pair in cached,
                        remoteId=cached.get(pair, {}).get("remoteId") or "wsl-" + pid,
                        scope=scope, count=row["count"], readable=True, connected=bool(dest),
                        destination=dest, reason="" if dest else
                        ("Windows 无法访问该 WSL 目录" if pair in live else reason))
            result[pid] = (view, machine)
    return result


def wsl_source(home, pid):
    pair = wsl_sources(home, []).get(pid)
    if not pair or not pair[0]["connected"]:
        raise ValueError("WSL 项目不可用或归属已变化，请刷新")
    return pair


def extra_wsl_projects(home, only=None, available=None):
    """Existing cached entries retain their legacy IDs for snapshot deduplication."""
    for pid, (view, machine) in wsl_sources(home, []).items():
        rid = "wsl-" + pid
        if available is not None and view["cached"]:
            for entry in available:
                if entry.get("remoteId") == view["remoteId"] and view["connected"]:
                    entry["continueId"] = pid
        if only and only != rid or not only and view["cached"]:
            continue
        item = dict(remoteId=rid, kind="wsl", mode="wsl", device=machine["device"], continueId=pid,
                    path=machine["path"], name=view["name"], targetName="ZCode-wsl-" + view["name"],
                    connected=view["connected"], destination=view["destination"], reason=view["reason"])
        if only:
            item["source"] = machine["source"]
        yield item


def discover(home):
    projects, warnings = {}, []
    for agent, name in NAMES.items():
        try:
            entries = [p for p, _ in entries_for(home, agent)]
            projects.update((p["id"], p) for p in entries)
        except ERRORS:
            warnings.append(name + " 未找到可读的本机索引，或版本不兼容")
    if (home / ".zcode" / INDEX["zcode"]).is_file():
        try:
            projects.update((pid, entry[0]) for pid, entry in wsl_sources(home, warnings).items())
        except ERRORS:
            warnings.append("无法读取 ZCode 的 WSL 配置，请检查设备索引")
    return projects, warnings


def codex_text(root, row, *, complete_only=False):
    if row["history_mode"] != "paginated":
        raise ValueError("旧历史与未知格式需另行核对")
    with database(root / "thread_history_1.sqlite") as db:
        return sources.paginated(db, root, row, complete_only=complete_only)


def zcode_text(root, row):
    if row["task_status"] != "completed":
        raise ValueError("尚未完成")
    with database(root / "cli/db/db.sqlite") as db:
        session = db.execute("""SELECT id,directory,revert FROM session
                               WHERE id=? AND task_type='interactive' AND parent_id IS NULL
                               AND time_deleted IS NULL AND time_archived IS NULL""", (row["id"],)).fetchone()
        if not session or canonical(session["directory"]) != canonical(row["cwd"]):
            raise ValueError("缺少根会话或路径不一致")
        return sources.zcode_messages(db, session)


def record(member, kind, native_id, title, body):
    title = " ".join(redact(title or "无标题").split())[:120]
    text = redact(body)
    return dict(id=key(member, kind, native_id), kind=kind, title=title,
                body=text, revision=key(title, text))


def conversation(member, tid, title, messages):
    # Keep roles separate. User-authored delimiters in message text are just text.
    parts = [[role, redact(text)] for role, text in messages]
    body = "\n\n".join(f"【{role}】\n{text}" for role, text in parts)
    item = record(member, "chat", tid, title, body)
    return dict(item, nativeId=tid, messages=parts, revision=key(item["title"], parts))


def inspect(home, member, *, chats_only=False):
    agent = member["agent"]
    if member.get("wsl"):
        _, machine = wsl_source(home, member["id"])
        data = transport.exchange(machine, "read", group=True, chats_only=chats_only)
        items = [dict(conversation(member["id"], c["id"], c["title"], c["messages"]), stamp=c.get("stamp"))
                 for c in data["chats"]]
        items.extend(record(member["id"], "memory", m["id"], m["title"], m["text"])
                     for m in data["memories"])
        return dict(items=items, warnings=data["warnings"])
    root = home / ("." + agent)
    if not member["readable"]:
        raise ValueError("该成员仅支持项目登记和本地交接")
    found = next((rows for item, rows in entries_for(home, agent) if item["id"] == member["id"]), None)
    if found is None:
        raise ValueError("来源已变化，请刷新")
    items, warnings, skipped = [], [], 0
    if agent == "antigravity":
        for row in found:
            tid = row["id"]
            try:
                messages, omitted, gaps = antigravity.read(home, row)
                notes = []
                if omitted:
                    notes.append(f"已跳过 {omitted} 组无明确答复或来源不明的输入")
                if gaps:
                    sample = ", ".join(map(str, gaps[:5]))
                    notes.append(f"有 {len(gaps)} 个步骤仅见于轨迹库（{sample}），未补写，请核对摘录")
                if messages:
                    item = conversation(member["id"], tid, row["title"] or messages[0][1], messages)
                    if notes:
                        item.update(notice="；".join(notes), revision=key(item["revision"], omitted, gaps))
                    items.append(item)
                else:
                    skipped += 1
                warnings.extend(f"{tid[:8]} · {note}" for note in notes)
            except (*ERRORS, RuntimeError):
                skipped += 1
        if skipped:
            warnings.append(f"{skipped} 条会话尚未空闲、已归档或缺少可核对的完整问答，已跳过")
        return dict(items=items, warnings=warnings)
    if agent not in NATIVE:
        for tid in found:
            try:
                messages, omitted = transcripts.read(root, agent, tid, member["roots"])
                if omitted:
                    warnings.append(f"{tid[:14]} 有 {omitted} 组不完整或待核对内容，已跳过")
                if messages:
                    items.append(conversation(member["id"], tid, messages[0][1], messages))
            except ImportError:
                warnings.append("无法解压 DSH 日志，请安装 zstandard 或使用 Python 3.14 及以上版本")
                break
            except ERRORS:
                skipped += 1
        if skipped:
            warnings.append(f"{skipped} 条已登记会话缺少有效日志、头或归属证据")
        if agent == "workbuddy":
            warnings.append("仅列正常结束请求的末条答复候选，请与客户端核对。")
        return dict(items=items, warnings=warnings)
    eligible = set()
    for row in found:
        try:
            if (row["label"] or "").startswith("来自 "):
                raise ValueError("疑似旧导入")
            if agent == "codex" and row["history_mode"] == "legacy":
                with database(root / INDEX[agent]) as db:
                    legacy = db.execute("SELECT * FROM threads WHERE id=?", (row["id"],)).fetchone()
                    msgs = sources.legacy(root, legacy, canonical(row["cwd"]))
            else:
                msgs = (codex_text if agent == "codex" else zcode_text)(root, row)
            if (not msgs or msgs[0][0] != "用户" or msgs[-1][0] != "助手"
                    or any("【MindFerry 导入记录】" in text for _, text in msgs)):
                raise ValueError("内容不完整或来源待核对")
            items.append(conversation(member["id"], row["id"], row["label"], msgs))
            eligible.add(row["id"])
        except ERRORS:
            skipped += 1
    if skipped:
        warnings.append(f"{skipped} 条会话未纳入，可能为旧导入、格式不支持或完成证据不足")
    if chats_only:
        return dict(items=items, warnings=warnings)
    try:
        if agent == "codex":
            memories = sources.codex_memories(root, eligible)
        elif len(member["roots"]) == 1:
            memories = sources.zcode_memories(root, canonical(member["roots"][0]))
        else:
            memories = {}
            warnings.append("多根工作区记忆需单独确认")
        for mid, text in memories.items():
            if mid.casefold() != "memory.md":
                items.append(record(member["id"], "memory", mid, mid, text))
    except ERRORS:
        warnings.append("无法核对项目记忆，已跳过")
    return dict(items=items, warnings=warnings)
