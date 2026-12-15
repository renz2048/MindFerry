"""Codex Desktop has a separate local project registry from app-server."""
import json
import uuid
from copy import deepcopy
from urllib.parse import quote

from .native import dump
from .sources import canonical

DESKTOP = ".codex-global-state.sqlite"
PROJECTS = "local-projects"
MAPPING = "app-server-project-id-by-legacy-project-id-by-host"
ORDER = "unified-sidebar-project-order-v1"
ASSIGNMENTS = "thread-project-assignments"
HOSTS = "thread-project-membership-host-ids"


def settings(db, schema):
    original = {}
    updated = {}

    def load(key, kind=dict, scope="global"):
        row = db.execute(f"SELECT value FROM {schema}.settings WHERE scope=? AND key=?",
                         (scope, key)).fetchone()
        value = json.loads(row[0]) if row else kind()
        if not isinstance(value, kind):
            raise ValueError(f"无法识别 Codex 桌面设置 {key}，未修改")
        original[scope, key] = deepcopy(value)
        updated[scope, key] = value
        return value

    return load, lambda: {key: value for key, value in updated.items() if original[key] != value}


def changes(db, root, path, server_id, name, tids, ms, schema="desktop"):
    """Compute a minimal set of JSON changes. Never move a manually assigned thread."""
    load, diff = settings(db, schema)
    local = load(PROJECTS)
    maps = load(MAPPING)
    host = "local:" + str(root)
    matches = [h for h in maps if h.startswith("local:") and canonical(h[6:]) == canonical(root)]
    if len(matches) > 1:
        raise ValueError("Codex 主机映射不唯一")
    host = matches[0] if matches else host
    mapping = maps.setdefault(host, {})
    if not isinstance(mapping, dict):
        raise ValueError("Codex 主机映射格式不兼容")
    by_path = [key for key, info in local.items()
               if any(canonical(p) == canonical(path) for p in info["rootPaths"])]
    by_id = [key for key, sid in mapping.items() if sid == server_id]
    if len(set(by_path + by_id)) > 1:
        raise ValueError("Codex 侧栏项目映射冲突，请检查同路径项目")
    # New desktop records can use the same UUID as the server. Reuse existing IDs.
    pid = next(iter(by_path + by_id), server_id)
    if (pid in local and pid not in by_path) or mapping.get(pid, server_id) != server_id:
        raise ValueError("Codex 侧栏项目已关联到其他目录，未覆盖")
    mapping[pid] = server_id
    local.setdefault(pid, dict(id=pid, name=name, rootPaths=[str(path)], createdAt=ms, updatedAt=ms))
    order = load("project-order", list)
    if pid not in order:
        order.append(pid)
    scopes = db.execute(f"SELECT scope FROM {schema}.settings WHERE key=? AND scope LIKE ?",
                        (ORDER, "electron-owner-atoms:%")).fetchall()
    # Only supplement lists that already display local projects for this host.
    for (scope,) in scopes:
        sidebar = load(ORDER, list, scope)
        item = "codex:project:" + pid
        if item not in sidebar and (len(scopes) == 1 or any(
                "codex:project:" + k in sidebar for k in mapping)):
            sidebar.append(item)

    assigned = load(ASSIGNMENTS)
    hosts = load(HOSTS)
    loose = load("projectless-thread-ids", list)
    for tid in tids:
        existing = assigned.get(tid)
        if (existing and (existing.get("projectKind"), existing.get("projectId")) != ("local", pid)
                or hosts.get(tid, "local") != "local"):
            raise ValueError("会话已分配给其他项目或主机，保留现有关联")
        assigned.setdefault(tid, dict(projectKind="local", projectId=pid))
        hosts[tid] = "local"
    ids = set(tids)
    loose[:] = [tid for tid in loose if tid not in ids]
    return diff()


def remote_changes(db, item, tids=(), server=None):
    """Register the SSH project, with its actual execution host for imported threads."""
    load, diff = settings(db, "main")
    connections = load("codex-managed-remote-connections", list)
    projects = load("remote-projects", list)
    endpoint = item["endpoint"]
    alias = endpoint.get("alias")

    def matches(conn):
        label = conn.get("alias") or conn.get("sshAlias")
        address = conn.get("hostname") or conn.get("sshHost") or ""
        if "matchHost" in endpoint:
            host = endpoint["matchHost"].casefold()
            return host in {address.split("@")[-1].casefold(), (label or "").casefold()}
        if alias:
            return alias == label
        return address == endpoint["hostname"] and (conn.get("sshPort") or 22) == endpoint["port"]

    found = [conn for conn in connections if matches(conn)]
    if len(found) > 1:
        raise ValueError("多个 Codex 主机对应此服务器，请先在 Codex 中确认主机。")
    if found:
        host = found[0]["hostId"]
        if "matchHost" in endpoint:
            conn = found[0]
            endpoint = dict(alias=conn.get("alias") or conn.get("sshAlias") or "",
                            hostname=conn.get("hostname") or conn.get("sshHost"),
                            port=conn.get("sshPort") or 22)
    else:
        if "matchHost" in endpoint:
            raise ValueError("此地址是 ZCode 服务地址。请先在 Codex 添加同名 SSH 主机，再刷新。")
        host = ("remote-ssh-discovered:" + quote(alias, safe="") if alias else
                str(uuid.uuid5(uuid.NAMESPACE_URL, "mindferry:ssh:" + dump(endpoint))))
        if any(conn["hostId"] == host for conn in connections):
            raise ValueError("Codex 主机配置冲突，未覆盖。")
        connections.append(dict(hostId=host, displayName=item["device"], identity=None,
                                source="discovered" if alias else "codex-managed",
                                alias=alias or None, hostname=None if alias else endpoint["hostname"],
                                sshPort=None if alias else endpoint["port"]))
    path = item["path"].rstrip("/") or "/"
    existing = [p for p in projects if p["hostId"] == host and
                (p["remotePath"].rstrip("/") or "/") == path]
    if len(existing) > 1:
        raise ValueError("Codex 中存在多个相同远端目录，无法确定项目。")
    if existing:
        project = existing[0]
    else:
        pid = str(uuid.uuid5(uuid.NAMESPACE_URL, "mindferry:remote:" + dump([host, path])))
        project = dict(id=pid, hostId=host, remotePath=path, label=item["name"])
        projects.append(project)
    pid = project["id"]
    order = load("project-order", list)
    if pid not in order:
        order.append(pid)
    scopes = db.execute("SELECT scope FROM settings WHERE key=? AND scope LIKE ?",
                        (ORDER, "electron-owner-atoms:%")).fetchall()
    if len(scopes) == 1:
        sidebar = load(ORDER, list, scopes[0][0])
        entry = "codex:project:" + pid
        if entry not in sidebar:
            sidebar.append(entry)
    if tids:
        assignments = load(ASSIGNMENTS)
        hosts = load(HOSTS)
        loose = load("projectless-thread-ids", list)
        for tid in tids:
            previous = assignments.get(tid, {})
            if (hosts.get(tid, host) != host or previous.get("projectId", pid) != pid
                    or previous.get("hostId", host) != host or previous.get("projectKind", "remote") != "remote"):
                raise ValueError("会话已分配给其他项目或主机，已停止导入。")
            assignments[tid] = dict(projectKind="remote", projectId=pid, hostId=host)
            hosts[tid] = host
        loose[:] = [tid for tid in loose if tid not in tids]
        if server and server["pid"]:
            mapping = load(MAPPING).setdefault(host + ":" + server["root"], {})
            if mapping.get(pid, server["pid"]) != server["pid"]:
                raise ValueError("远端项目已有其他映射，未覆盖。")
            mapping[pid] = server["pid"]
    return project, diff(), endpoint


def write(db, updates, schema="desktop"):
    for (scope, key), value in updates.items():
        db.execute(f"""INSERT INTO {schema}.settings(scope,key,value) VALUES(?,?,?)
                       ON CONFLICT(scope,key) DO UPDATE SET value=excluded.value""",
                   (scope, key, dump(value)))
