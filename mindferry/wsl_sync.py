"""Route local Codex continuation and optional shared-folder registrations."""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess

from . import catalog, sidebar, transfer
from .bridge import Bridge, save
from .native import dump, now, uid
from .sources import canonical, database, normal_path


STORES = {"codex": ".codex/state_5.sqlite", "dsh": ".dsh/storages/workspace.json",
          "workbuddy": ".workbuddy/workbuddy.db"}


def local_store(home, agent):
    path = home.resolve() / STORES[agent]
    if not path.is_file() or path.resolve() != path or path.stat().st_nlink != 1:
        raise ValueError("找不到可用的本机项目索引，请先初始化客户端")
    return path


def equivalent(a, b):
    def split(path):
        text = normal_path(path).replace("/", "\\")
        if catalog.wsl_unc(text):
            host, _, tail = text[2:].partition("\\")
            distro, _, folder = tail.partition("\\")
            return distro.casefold(), folder.rstrip("\\")
        return canonical(text)
    return split(a) == split(b)


def dsh_registry(path, dest):
    raw = path.read_bytes()
    data = json.loads(raw.decode("utf-8-sig"))
    if data["unit"] != {"name": "workspace", "version": 3}:
        raise ValueError("仅支持 DSH v3 工作区")
    ids = data["global"]["workspaceIds"]
    tables = data["tables"]
    workspaces, environments = tables["workspaces"], tables["environments"]
    if (not isinstance(ids, list) or not isinstance(workspaces, dict)
            or not isinstance(environments, dict) or len(ids) != len(set(ids))
            or not set(ids).issubset(workspaces)):
        raise ValueError("DSH 工作区列表异常")
    matches = []
    for wid, workspace in workspaces.items():
        resources = environments[workspace["defaultEnvironmentId"]]["resources"]
        if any(r.get("kind") == "dir" and equivalent(r["path"], dest) for r in resources):
            if wid not in ids or not equivalent(resources[0]["path"], dest):
                raise ValueError("该目录已关联其他工作区，请先在 DSH 核实")
            matches.append(wid)
    if len(matches) > 1:
        raise ValueError("DSH 存在多个同目录工作区，请先核实")
    return data, raw, bool(matches)


def workbuddy_state(db, dest):
    fields = {row[1] for row in db.execute("PRAGMA table_info(workspaces)")}
    if fields != {"path", "last_opened_at"}:
        raise ValueError("不支持此 WorkBuddy 工作空间格式")
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' AND tbl_name='workspaces'").fetchone():
        raise ValueError("工作空间存在未知附加操作")
    return any(equivalent(path, dest) for (path,) in db.execute("SELECT path FROM workspaces"))


def codex_state(root, dest, name):
    with database(root / transfer.INDEX["codex"]) as db:
        paths = [p for _, _, p in transfer.registered(db, "codex")]
        if any(equivalent(p, dest) and canonical(p) != canonical(dest) for p in paths):
            raise ValueError("Codex 已用其他 WSL 路径访问该目录，请核实原项目")
        if any(canonical(p) == canonical(dest) and not equivalent(p, dest) for p in paths):
            raise ValueError("Codex 已有仅大小写不同的 WSL 项目")
        pid = transfer.project_id(db, "codex", dest)
    desktop = root / sidebar.DESKTOP
    if not desktop.is_file() or desktop.resolve() != desktop:
        raise ValueError("请先初始化 Codex 桌面端")
    with database(desktop) as db:
        if pid:
            repair = bool(sidebar.changes(db, root, dest, pid, name, [], 0, schema="main"))
            return ("repair" if repair else "exists"), pid
        load, _ = sidebar.settings(db, "main")
        if any(equivalent(p, dest) for info in load(sidebar.PROJECTS).values() for p in info["rootPaths"]):
            raise ValueError("Codex 侧栏已有该目录，项目索引未匹配")
    return "new", None


def target(home, source, agent):
    dest, name = source["destination"], source["name"]
    path = local_store(home, agent)
    if agent == "codex":
        state, version = codex_state(path.parent, dest, name)
    elif agent == "dsh":
        _, raw, exists = dsh_registry(path, dest)
        state, version = ("exists" if exists else "new"), hashlib.sha256(raw).hexdigest()
    else:
        with database(path) as db:
            state = "exists" if workbuddy_state(db, dest) else "new"
            version = db.execute("PRAGMA schema_version").fetchone()[0]
    token = catalog.key("wsl-project", source["id"], name, dest, agent, state, version, path.stat().st_ino)
    return dict(agent=agent, state=state, token=token)


def idle(agent):
    if transfer.running(agent):
        raise ValueError("请完全退出 " + catalog.NAMES[agent] + " 后重试")


def register_dsh(path, folder, source):
    dest = source["destination"]
    data, raw, exists = dsh_registry(path, dest)
    if exists:
        raise ValueError("工作区已变化，请刷新")
    folder.mkdir(parents=True, mode=0o700)
    (folder / path.name).write_bytes(raw)
    wid, eid = uid(), uid()
    stamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    data["tables"]["workspaces"][wid] = dict(title=source["name"], defaultEnvironmentId=eid,
                                            sessionIds=[], createdAt=stamp, updatedAt=stamp)
    data["tables"]["environments"][eid] = dict(resources=[dict(kind="dir", path=dest)],
                                              createdAt=stamp, updatedAt=stamp)
    data["global"]["workspaceIds"].append(wid)
    idle("dsh")
    if path.read_bytes() != raw:
        raise ValueError("DSH 工作区已变化，未覆盖")
    save(path, dump(data))
    if dsh_registry(path, dest)[0] != data:
        raise ValueError("DSH 回读异常，请检查备份")


def register_workbuddy(path, folder, dest):
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=4)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        transfer.snapshot(db, {"main": path}, folder)
        idle("workbuddy")
        db.execute("BEGIN IMMEDIATE")
        if workbuddy_state(db, dest):
            raise ValueError("WorkBuddy 工作空间已变化，请刷新")
        db.execute("INSERT INTO workspaces(path,last_opened_at) VALUES (?,?)", (dest, now()))
        if not workbuddy_state(db, dest):
            raise ValueError("WorkBuddy 工作空间回读失败")
        db.commit()


def register(home, source, agent, expected):
    idle(agent)
    dest = source["destination"]
    if not Path(dest).is_dir() or Path(dest).resolve() != Path(dest):
        raise ValueError("WSL 目录已变化，请重新核对")
    if target(home, source, agent)["token"] != expected:
        raise ValueError("本机项目状态已变化，请重新预览")
    bridge = Bridge(dest, home=home)
    if bridge.folder.resolve() != home.resolve() / ".mindferry" / bridge.folder.name:
        raise ValueError("备份位置异常")
    backup = bridge.folder / "backups"
    if backup.resolve() != backup:
        raise ValueError("备份位置异常")
    folder = backup / f"{now()}-{agent}-{uid()[:8]}"
    path = local_store(home, agent)
    if agent == "dsh":
        register_dsh(path, folder, source)
    elif agent == "workbuddy":
        register_workbuddy(path, folder, dest)
    else:
        _, pid = codex_state(path.parent, dest, source["name"])
        plan = dict(target="codex", path=dest, name=source["name"], entries=[], memory="")
        result = transfer.apply(bridge, plan, expected=(pid, []))
        folder = result["backup"]
    if target(home, source, agent)["state"] != "exists":
        raise ValueError("项目回读失败，请检查本机登记与备份")
    return str(folder)


def dispatch(req, home):
    source, _ = catalog.wsl_source(home, req["source"])
    if req["op"] in ("wslContext", "wslContinue"):
        from . import wsl_continue
        return wsl_continue.dispatch(req, home, source)
    rows = []
    for agent in STORES:
        try:
            rows.append(target(home, source, agent))
        except catalog.ERRORS as exc:
            reason = str(exc) if type(exc) is ValueError else "无法读取本机项目索引，请检查客户端版本"
            rows.append(dict(agent=agent, state="blocked", reason=reason))
    if req["op"] == "wslPreview":
        from . import wsl_local
        try:
            local = wsl_local.suggest(home, source)
        except catalog.ERRORS:
            local = dict(destination="", choices=[], error="无法读取本机 Codex 项目，请检查客户端是否已初始化")
        return dict(source=source["id"], name=source["name"], destination=source["destination"],
                    scope=source["scope"], local=local, targets=rows)
    choices = req.get("targets")
    if not isinstance(choices, dict) or not choices or not choices.keys() <= STORES.keys():
        raise ValueError("请选择有效的本机目标")
    selected = [r for r in rows if r["agent"] in choices]
    if any(r["state"] not in ("new", "repair") or choices[r["agent"]] != r["token"] for r in selected):
        raise ValueError("目录或本机项目已变化，请重新预览")
    results = []
    for row in selected:
        agent = row["agent"]
        try:
            backup = register(home, source, agent, row["token"])
            results.append(dict(agent=agent, state="registered", backup=backup))
        except (*catalog.ERRORS, RuntimeError, subprocess.SubprocessError) as exc:
            message = str(exc) if type(exc) is ValueError else "无法完成登记，请检查权限并刷新核对"
            results.append(dict(agent=agent, state="failed", reason=message))
    return dict(results=results)
