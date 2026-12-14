"""Codex Desktop has a separate local project registry from app-server."""
import json
from copy import deepcopy

from .native import dump
from .sources import canonical

DESKTOP = ".codex-global-state.sqlite"
PROJECTS = "local-projects"
MAPPING = "app-server-project-id-by-legacy-project-id-by-host"
ORDER = "unified-sidebar-project-order-v1"
ASSIGNMENTS = "thread-project-assignments"
HOSTS = "thread-project-membership-host-ids"


def changes(db, root, path, server_id, name, tids, ms, schema="desktop"):
    """Compute a minimal set of JSON changes. Never move a manually assigned thread."""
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
    return {key: value for key, value in updated.items() if original[key] != value}


def write(db, updates, schema="desktop"):
    for (scope, key), value in updates.items():
        db.execute(f"""INSERT INTO {schema}.settings(scope,key,value) VALUES(?,?,?)
                       ON CONFLICT(scope,key) DO UPDATE SET value=excluded.value""",
                   (scope, key, dump(value)))
