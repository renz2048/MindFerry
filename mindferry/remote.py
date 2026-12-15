"""Project-only handoff from cached device metadata. Never fetch remote chats."""
from __future__ import annotations

import sqlite3
from contextlib import closing

from . import devices, sidebar
from .bridge import Bridge
from .native import dump, now, uid
from .sources import database, fingerprint


def register_server(home, item, expected):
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
        with db:
            db.execute("BEGIN IMMEDIATE")
            project, updates = sidebar.remote_changes(db, item)
            if (project, updates) != expected:
                raise ValueError("目标项目已变化，请刷新后重试。")
            sidebar.write(db, updates, schema="main")
            if sidebar.remote_changes(db, item) != (project, {}):
                raise ValueError("Codex 远程项目回读失败。")
            (folder / "import.json").write_text(dump(dict(project=project["id"], host=project["hostId"],
                                                         sessions=[], files=[])), encoding="utf-8")
    return dict(count=0, added=True, backup=str(folder))


def dispatch(request, home):
    from .transfer import INDEX, apply, make_plan, project_id, running
    if request["origin"] != "zcode" or request.get("chats") or request.get("memories"):
        raise ValueError("远程设备只支持从 ZCode 同步项目到 Codex。")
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
    info = dict(chats=[], memories=[], warnings=[], mode=mode, destination=destination,
                targetName=name, exists=False)
    with database(root / sidebar.DESKTOP) as desktop:
        if mode == "remote":
            project, updates = sidebar.remote_changes(desktop, item)
            info.update(targetName=project["label"], exists=not updates, host=project["hostId"])
        else:
            with database(root / INDEX["codex"]) as db:
                pid = project_id(db, "codex", destination)
                if pid:
                    info["targetName"] = db.execute("SELECT name FROM projects WHERE id=?", (pid,)).fetchone()[0]
                    info["exists"] = not sidebar.changes(desktop, root, destination, pid, name, [], 0,
                                                          schema="main")
                info["projectId"] = pid
    revision = fingerprint(dump([item, info]))
    if request["action"] == "inspect":
        return dict(**info, revision=revision)
    token = fingerprint("confirm-remote:" + revision)
    if request["action"] == "preview" and request.get("revision") == revision:
        return dict(**info, token=token, added=not info["exists"], count=0,
                    skipped=0, titles=[], remote=True)
    if request["action"] != "confirm" or request.get("token") != token:
        raise ValueError("设备、目录或目标已变化，请刷新并重新确认。")
    if info["exists"]:
        return dict(count=0, added=False, backup=None, targetName=info["targetName"], remote=True)
    if running("codex"):
        raise ValueError("请完全退出 Codex 桌面端（包括 ChatGPT 后台进程）再确认。")
    if mode == "remote":
        result = register_server(home, item, (project, updates))
    else:
        bridge = Bridge(destination, home=home)
        plan = make_plan(bridge, "zcode", name, info, [], [])
        result = apply(bridge, plan)
    return dict(**result, targetName=info["targetName"], remote=True)
