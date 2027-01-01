"""One WSL-to-local Codex operation, backed by the normal group and native ledgers."""
from contextlib import nullcontext
from pathlib import Path

from . import catalog, codex_app, groups, native_sync, sidebar, sync_engine, transfer, wsl_local, wsl_sync
from .bridge import Bridge
from .sources import canonical, database


def pair(db, source, target_id):
    matches = []
    for group in groups.groups(db):
        members = {m["id"]: m for m in group["members"]}
        if source["id"] in members and target_id in members:
            matches.append(group)
    if len(matches) > 1:
        raise ValueError("多个同步组包含相同的来源和目标，请在对应同步组内执行原生同步")
    if not matches:
        return None
    group = matches[0]
    roles = {m["id"]: m["role"] for m in group["members"]}
    if roles[source["id"]] != "send" or roles[target_id] not in ("receive", "both"):
        raise ValueError("现有同步组已暂停或未授权此方向，请先在组内核对成员角色")
    return group


def codex_member(home, dest):
    found = [p for p, _ in catalog.entries_for(home, "codex")
             if any(canonical(root) == canonical(dest) for root in p["roots"])]
    if len(found) > 1 or (found and len(found[0]["roots"]) != 1):
        raise ValueError("目标不是唯一的单根 Codex 项目，请核对本机目录")
    return found[0] if found else None


def context(home, source, value):
    dest, entries, files, stamp = wsl_local.inspect(home, source, value)
    local = dict(source, destination=str(dest))
    member = codex_member(home, dest)
    if member:
        local["name"] = member["name"]
    else:
        names = {p["name"].casefold() for p, _ in catalog.entries_for(home, "codex")}
        if local["name"].casefold() in names:
            base = source["name"] + " · 本机"
            local["name"] = base
            n = 2
            while local["name"].casefold() in names:
                local["name"] = f"{base} {n}"
                n += 1
    target = wsl_sync.target(home, local, "codex")
    if bool(member) != (target["state"] != "new"):
        raise ValueError("Codex 项目已变化，请重新预览")
    with groups.ledger(home) as db:
        group = pair(db, source, member["id"]) if member else None
    data = catalog.inspect(home, source, chats_only=True)
    chats = []
    for item in data["items"]:
        if item["kind"] != "chat":
            continue
        try:
            rounds = sync_engine.turns(item["messages"])
        except ValueError:
            data["warnings"].append("有会话缺少完整问答，已跳过。")
            continue
        merged = sync_engine.codex_replies(item["messages"])
        chats.append(dict(item, turns=len(rounds), joinedReplies=len(item["messages"]) - len(merged)))
    token = catalog.key("continue", source["id"], source["destination"], stamp, target,
                        group and group["version"])
    view = dict(source=source["id"], destination=str(dest), copy=entries is not None,
                files=files, state=target["state"], name=local["name"],
                groupName=group and group["name"], token=token, items=chats, warnings=data["warnings"],
                running=transfer.running("codex"))
    return view, local, target, group, entries, stamp


def ensure_group(home, source, dest, planned):
    target = codex_member(home, dest)
    if not target:
        raise ValueError("未在 Codex 找到本机项目，请重新核对")
    with groups.ledger(home, True) as db:
        group = pair(db, source, target["id"])
        if group != planned:
            raise ValueError("同步组已变化，请重新预览")
        if not group:
            members = [dict(id=source["id"], role="send"), dict(id=target["id"], role="receive")]
            name = " ".join(source["name"].split())[:66] + " · WSL → Codex"
            group = groups.save_group(db, dict(name=name, members=members),
                                      {source["id"]: source, target["id"]: target})
    return group, target


def desktop_ready(home, dest, name, rows, repair):
    """Only repair links for verified copies. Never override an explicit removal."""
    root = home / ".codex"
    tids = [row["tid"] for row in rows if row["state"] == "verified"]
    with database(root / transfer.INDEX["codex"]) as db:
        pid = transfer.project_id(db, "codex", dest)
        if not pid or any(not db.execute(
                "SELECT 1 FROM threads WHERE id=? AND project_id=? AND archived=0", (tid, pid)
                ).fetchone() for tid in tids):
            raise ValueError("Codex 项目或会话归属已改变，未修改侧栏")
    with database(root / sidebar.DESKTOP) as db:
        load, _ = sidebar.settings(db, "main")
        if set(tids).intersection(load("projectless-thread-ids", list)):
            raise ValueError("已手动移出项目的会话不会重新分配")
        missing = sidebar.changes(db, root, dest, pid, name, tids, 0, schema="main")
    if not missing or not repair:
        return not missing, None
    plan = dict(target="codex", name=name, path=str(dest), entries=[dict(id=tid) for tid in tids], memory="")
    stored = transfer.apply(Bridge(dest, home=home), plan, expected=(pid, []), preserve_loose=True)
    return desktop_ready(home, dest, name, rows, False)[0], stored["backup"]


def complete(home, result, mode, server):
    dest = Path(result["destination"])
    documents = result.pop("items", [])
    if server:
        for row in result["targets"]:
            if row["state"] == "verified" and not row["added"]:
                doc = next(d for d in documents if d["id"] == row["item"])
                try:
                    server.verify(row["tid"], sync_engine.turns(sync_engine.codex_replies(doc["messages"])))
                except native_sync.ERRORS:
                    row.update(state="failed", reason="暂时无法在 Codex 当前账号的项目中核实会话，请重新核对")
    ready, backup = desktop_ready(home, dest, result["name"], result["targets"], not server)
    result["sidebarReady"] = ready
    if backup:
        result["sidebarBackup"] = backup
    if mode == "wait" and ready and all(r["state"] == "verified" for r in result["targets"]):
        try:
            codex_app.open_project(home, dest)
            result["opened"] = True
        except native_sync.ERRORS:
            result.update(opened=False, openError="已完成同步，但未能自动打开 Codex。请从本机目录打开项目。")
    return result


def review(req, home):
    """Continue a conflict decision in the same mode and bound project."""
    mode = req["continuation"]
    with groups.ledger(home) as db:
        group = groups.current(db, req)
    source, = {r["source"] for r in req["selections"]}
    target, = req["targets"]
    src, _ = catalog.wsl_source(home, source)
    member = next((m for m in group["members"] if m["id"] == target), None)
    if (mode not in ("live", "wait", "offline") or not member or member["agent"] != "codex"
            or member["role"] not in ("receive", "both") or len(member["roots"]) != 1):
        raise ValueError("接续目标已变化，请重新核对")
    dest = wsl_local.destination(home, src, member["roots"][0])
    current = codex_member(home, dest)
    if not current or current["id"] != target:
        raise ValueError("项目绑定已变化，请重新核对")
    confirm = req["op"] == "nativeConfirm"
    if mode != "live" and confirm:
        wsl_sync.idle("codex")
    with codex_app.Server(home) if mode == "live" else nullcontext() as server:
        if server:
            server.project(dest, member["name"], False)
        backup = codex_app.backup(home, dest) if server and confirm else None
        reply = native_sync.exchange(home, req, server=server)
        if not confirm:
            return reply
        if backup:
            reply["backup"] = backup
        return complete(home, dict(reply, destination=str(dest), name=member["name"]), mode, server)


def dispatch(req, home, source):
    mode = req.get("mode", "offline")
    if mode not in ("live", "wait", "offline"):
        raise ValueError("请选择有效的接续方式")
    if req["op"] == "wslContinue" and mode == "wait" and transfer.running("codex"):
        return dict(waiting=True)
    plan, local, target, group, entries, stamp = context(home, source, req.get("destination"))
    if req["op"] == "wslContext":
        return plan
    if req.get("token") != plan["token"]:
        raise ValueError("项目、文件或会话已变化，请重新预览")
    refs = req.get("selections")
    valid = {c["id"]: c["revision"] for c in plan["items"]}
    if (not isinstance(refs, list) or any(not isinstance(ref, dict) or ref.get("id") not in valid
            or valid[ref["id"]] != ref.get("revision") for ref in refs)
            or len({ref["id"] for ref in refs}) != len(refs)):
        raise ValueError("所选会话已变化或不可用，请重新核对")
    project_only = req.get("projectOnly", False)
    if type(project_only) is not bool or project_only == bool(refs):
        raise ValueError("请选择要接续的会话，或明确选择仅准备项目")
    dest = Path(local["destination"])
    if mode == "wait" and plan["running"]:
        return dict(waiting=True)
    if mode != "live":
        wsl_sync.idle("codex")
    else:
        codex_app.executable()
    if entries is not None:
        wsl_local.copy_project(home, source, dest, entries, plan["files"], stamp)
    result = dict(copied=plan["copy"], destination=str(dest), name=plan["name"], state=plan["state"],
                  backup=None, written=0, targets=[], group=None, mode=mode)
    try:
        with codex_app.Server(home) if mode == "live" else nullcontext() as server:
            if wsl_sync.target(home, local, "codex") != target:
                raise ValueError("目标项目已变化，请重新核对")
            if server:
                if plan["state"] == "new":
                    result["backup"] = codex_app.backup(home, dest)
                server.project(dest, plan["name"], plan["state"] == "new")
            elif plan["state"] != "exists":
                result["backup"] = wsl_sync.register(home, local, "codex", target["token"])
            if not refs:
                return complete(home, result, mode, server)
            group, member = ensure_group(home, source, dest, group)
            result.update(group=group["id"], groupName=group["name"])
            args = dict(group=group["id"], version=group["version"], targets=[member["id"]],
                        selections=[dict(source=source["id"], id=r["id"], revision=r["revision"]) for r in refs])
            preview = native_sync.exchange(home, dict(args, op="nativePreview"), server=server)
            if preview["conflicts"]:
                return dict(result, review=preview, request=dict(args, continuation=mode), members=group["members"])
            if preview["writes"]:
                if server and not result["backup"]:
                    result["backup"] = codex_app.backup(home, dest)
                preview = native_sync.exchange(home, dict(args, op="nativeConfirm", token=preview["token"]), server=server)
            result.update(written=preview.get("written", 0), targets=preview["targets"], items=preview["items"])
            return complete(home, result, mode, server)
    except native_sync.ERRORS as exc:
        result["error"] = str(exc) if type(exc) is ValueError else "接续未完成，请检查客户端与备份后重新预览"
    return result
