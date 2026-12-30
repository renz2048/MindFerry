"""Read ZCode in its own environment and import on the project's Codex host."""
from __future__ import annotations

import sqlite3
from contextlib import closing

from . import devices, sidebar, transport
from .bridge import Bridge
from .native import dump, now, uid
from .sources import database, fingerprint


def register_server(home, item, endpoint, expected, plan, state):
    from .transfer import running, snapshot
    root = home / ".codex"
    file = root / sidebar.DESKTOP
    if file.resolve().parent != root.resolve() or file.is_symlink():
        raise ValueError("Codex 桌面数据目录异常")
    folder = home / ".mindferry" / item["remoteId"] / "backups" / f"{now()}-codex-{uid()[:8]}"
    with closing(sqlite3.connect(file.as_uri() + "?mode=rw", uri=True, timeout=4)) as db:
        snapshot(db, {"main": file}, folder)
        if running("codex"):
            raise ValueError("请完全退出 Codex 后再确认。")
        ids = [entry["id"] for entry in plan["entries"]]
        remote_result = state
        if state and state["todo"]:
            remote_result = transport.exchange(dict(item, endpoint=endpoint), "write", plan=plan, expected=state)
        try:
            db.execute("BEGIN IMMEDIATE")
            project, updates, current = sidebar.remote_changes(db, item, ids, remote_result)
            if project != expected or current != endpoint or running("codex"):
                raise ValueError("目标项目已变化，请刷新后重试。")
            sidebar.write(db, updates, schema="main")
            if sidebar.remote_changes(db, item, ids, remote_result) != (project, {}, endpoint):
                raise ValueError("Codex 远程项目回读失败。")
            (folder / "import.json").write_text(dump(dict(project=project["id"], host=project["hostId"],
                                                         sessions=ids, files=[])), encoding="utf-8")
            db.commit()
        except Exception as exc:
            db.rollback()
            if remote_result and remote_result.get("count"):
                raise ValueError("远端已导入，本机侧栏登记失败。请重新同步相同选择以补齐关联。") from exc
            raise
    return dict(count=(remote_result or {}).get("count", 0), backup=str(folder),
                remoteBackup=(remote_result or {}).get("backup"))


def dispatch(request, home):
    from .transfer import INDEX, apply, checked_ids, make_plan, pending, project_id, running
    if request["origin"] != "zcode":
        raise ValueError("远程设备仅支持从 ZCode 同步到 Codex。")
    if str(request["remoteId"]).startswith("wsl-"):
        from . import catalog
        item = next(catalog.extra_wsl_projects(home, request["remoteId"]), None)
    else:
        with database(home / ".zcode" / INDEX["zcode"]) as db:
            item = next(devices.projects(db, home / ".zcode", request["remoteId"]), None)
    if not item or item["path"] != request["path"]:
        raise ValueError("远程项目已变化，请刷新列表。")
    if not item["connected"]:
        raise ValueError(item["reason"])
    root = home / ".codex"
    mode = item["mode"]
    name = item["targetName"]
    destination = item["destination"]
    device = item
    info = dict(chats=[], memories=[], warnings=[], mode=mode, destination=destination,
                targetName=name, exists=False)
    with database(root / sidebar.DESKTOP) as desktop:
        if mode == "remote":
            project, updates, endpoint = sidebar.remote_changes(desktop, item)
            device = dict(item, endpoint=endpoint)
            info.update(targetName=project["label"], exists=not updates, host=project["hostId"])
        else:
            with database(root / INDEX["codex"]) as db:
                pid = project_id(db, "codex", destination)
                if pid:
                    info["targetName"] = db.execute("SELECT name FROM projects WHERE id=?", (pid,)).fetchone()[0]
                    info["exists"] = not sidebar.changes(desktop, root, destination, pid, name, [], 0,
                                                          schema="main")
                info["projectId"] = pid
    action = request["action"]
    chats, memories = request.get("chats", []), request.get("memories", [])
    selected = bool(chats or memories)
    if selected or (action == "inspect" and request.get("content")):
        try:
            data = transport.exchange(device, "read")
            for key in ("chats", "memories", "warnings"):
                info[key] = data[key]
        except ValueError as exc:
            if selected:
                raise
            info["warnings"].append(str(exc))
    revision = fingerprint(dump([device, {k:v for k,v in info.items() if k not in
                                       ("chats", "memories", "warnings")}]))
    content_revision = fingerprint(dump([revision, info["memories"],
        sorted((c["id"], c["title"], c["messages"]) for c in info["chats"])]))
    if action == "inspect":
        return dict(**info, revision=content_revision, projectRevision=revision)
    if action == "preview" and request.get("revision") != (content_revision if selected else revision):
        if selected or request.get("revision") != content_revision:
            raise ValueError("设备或内容已变化，请刷新并重新选择。")
    if action not in ("preview", "confirm"):
        raise ValueError("未知操作")
    bridge = Bridge(home if mode == "remote" else destination, home=home)
    plan = make_plan(bridge, "zcode", info["targetName"], info, chats, memories,
                     source_id=item["remoteId"], destination=destination)
    entries = plan["entries"]
    ids = [entry["id"] for entry in entries]
    state = None
    repair = False
    if mode == "remote" and selected:
        state = transport.exchange(device, "status", entries=[dict(id=tid) for tid in ids])
        todo = state["todo"]
        with database(root / sidebar.DESKTOP) as desktop:
            _, changes, current = sidebar.remote_changes(desktop, item, ids, state)
            if current != endpoint:
                raise ValueError("远程主机已变化，请刷新后重试。")
            repair = bool(changes) and info["exists"] and not todo
    elif selected:
        with database(root / INDEX["codex"]) as db, database(root / sidebar.DESKTOP) as desktop:
            checked_ids(db, plan, pid, destination)
            todo = [entry["id"] for entry in pending(db, "codex", entries)]
            if pid and not todo:
                repair = bool(sidebar.changes(desktop, root, destination, pid, info["targetName"],
                                              ids, 0, schema="main"))
    else:
        todo = []
    token = fingerprint(dump([revision, plan["digest"], state, todo, repair]))
    if action == "preview":
        return dict(token=token, added=not info["exists"], count=len(todo), repair=repair,
                    skipped=len(entries)-len(todo), remote=True, mode=mode, destination=destination,
                    targetName=info["targetName"], titles=[e["title"] for e in entries if e["id"] in todo])
    if request["action"] != "confirm" or request.get("token") != token:
        raise ValueError("设备、目录或目标已变化，请刷新并重新确认。")
    if info["exists"] and not todo and not repair:
        return dict(count=0, added=False, backup=None, targetName=info["targetName"], remote=True)
    if running("codex"):
        raise ValueError("请完全退出 Codex 桌面端（包括 ChatGPT 后台进程）再确认。")
    if mode == "remote":
        result = register_server(home, item, endpoint, project, plan, state)
        result["added"] = not info["exists"]
    else:
        result = apply(bridge, plan, expected=(pid, todo))
    return dict(**result, targetName=info["targetName"], remote=True)
