"""Standard-library worker run in the device's own filesystem namespace."""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from .bridge import Bridge
from .sources import Chat, Source, database, zcode_memories, zcode_messages
from .transfer import checked_ids, describe, project_id, pending, apply


def inventory(root, source):
    """Read only project registration in the selected WSL account."""
    with database(root / "v2/tasks-index.sqlite") as db:
        rows = db.execute("""SELECT p.project_id,p.host_id,p.name,r.root_path,
                 (SELECT count(*) FROM tasks t WHERE t.project_id=p.project_id
                  AND t.host_id=p.host_id AND t.workspace_path=r.root_path
                  AND t.provider IS NOT NULL AND coalesce(t.deleted,0)=0
                  AND coalesce(t.archived,0)=0 AND coalesce(t.cli_deleted,0)=0)
                 FROM projects p JOIN project_roots r USING(project_id)
                 WHERE p.deleted=0 AND p.host_id IN (?, 'local')
                 ORDER BY p.position,r.position""", (source["host"],))
        return dict(projects=[dict(project=p, host=h, name=n, path=r, count=c)
                              for p, h, n, r, c in rows])


def export_project(root, path, source, group=False, chats_only=False):
    """Only consider workspace keys attested by this project's own index."""
    data = Source()
    pid, host = source["project"], source["host"]
    with database(root / "v2/tasks-index.sqlite") as tasks:
        project_rows = tasks.execute("""SELECT p.project_id, p.host_id FROM projects p
                JOIN project_roots r USING(project_id)
                WHERE r.root_path=? AND p.deleted=0""", (path,)).fetchall()
        candidates = [(p, h) for p, h in project_rows if (not pid or pid == p)
                      and h in (host, "local")]
        if len(candidates) != 1:
            raise ValueError("无法唯一匹配设备上的项目，请在 ZCode 刷新远程项目。")
        pid, host = candidates[0]
        records = list(tasks.execute("""SELECT task_id,title,workspace_key,workspace_identity,
                        archived,deleted,cli_deleted,provider,task_status FROM tasks
                    WHERE project_id=? AND host_id=? AND workspace_path=?""", (pid, host, path)))
    keys = set()
    visible = {}
    for record in records:
        key = record["workspace_identity"] or record["workspace_key"]
        if key and (key == path or (key.startswith("remote:") and key.endswith(":" + path))):
            keys.add(key)
        if group and (not record["provider"] or record["task_status"] != "completed"):
            continue
        if not (record["archived"] or record["deleted"] or record["cli_deleted"]):
            visible[record["task_id"]] = record
    if not keys:
        keys.add(path if host == "local" else host + ":" + path)
    if visible:
        with database(root / "cli/db/db.sqlite") as sessions:
            for session in sessions.execute("""SELECT id,time_updated,revert,workspace_id
                    FROM session WHERE directory=? AND parent_id IS NULL AND task_type='interactive'
                    AND time_deleted IS NULL AND time_archived IS NULL""", (path,)):
                record = visible.get(session["id"])
                if record is None:
                    continue
                if session["workspace_id"] and session["workspace_id"] not in (
                        record["workspace_identity"], record["workspace_key"]):
                    data.warnings.append("已跳过工作区信息不一致的会话。")
                    continue
                try:
                    messages = zcode_messages(sessions, session)
                except (KeyError, ValueError):
                    data.warnings.append("已跳过回退边界无法识别的会话。")
                    continue
                if group and chats_only and messages and messages[-1][0] == "用户" and not any(
                        "【MindFerry 导入记录】" in text for _, text in messages):
                    while messages and messages[-1][0] == "用户":
                        messages.pop()
                    data.warnings.append("已略过末尾尚无答复的输入，只接续已完成的问答。")
                if group and messages and (messages[0][0] != "用户" or messages[-1][0] != "助手"
                        or (record["title"] or "").startswith("来自 ")
                        or any("【MindFerry 导入记录】" in text for _, text in messages)):
                    data.warnings.append("已跳过不完整的问答或旧导入。")
                    continue
                if messages:
                    data.chats.append(Chat(session["id"], session["time_updated"], messages, record["title"]))
    data.sort()
    if chats_only:
        return describe(data)
    for index, key in enumerate(sorted(keys)):
        try:
            for name, body in zcode_memories(root, key).items():
                if group and name.casefold() == "memory.md":
                    continue
                label = name if len(keys) == 1 else f"{index + 1} · {name}"
                data.memories[label] = body
        except (OSError, ValueError):
            data.warnings.append("部分项目记忆无法读取，请检查文件权限和目录。")
    return describe(data)


def target_state(root, path, entries):
    with database(root / "state_5.sqlite") as db:
        pid = project_id(db, "codex", path)
        checked_ids(db, {"entries": entries}, pid, path)
        ids = [e["id"] for e in pending(db, "codex", entries)]
    return dict(pid=pid, todo=ids, root=str(root))


def run(request):
    home = Path.home()
    path = request["path"]
    if request["action"] == "inventory":
        return inventory(home / ".zcode", request["source"])
    if request["action"] == "extensions":
        from . import extension_scan
        project = request["source"]
        rows = inventory(home / ".zcode", project)["projects"]
        if not any(r["project"] == project["project"] and r["host"] == project["host"]
                   and r["path"] == path for r in rows):
            raise ValueError("无法确认设备项目")
        items, _ = extension_scan.inventory(home, dict(agent="zcode", roots=[path]))
        return dict(items=[dict(i, installable=False) for i in items])
    if request["action"] == "read":
        return export_project(home / ".zcode", path, request["source"], request.get("group", False),
                              request.get("chats_only", False))
    root = Path(os.environ.get("CODEX_HOME") or home / ".codex").expanduser().resolve()
    if not (root / "state_5.sqlite").is_file():
        raise ValueError("远端 Codex 尚未初始化，请先在该主机打开一次 Codex 项目。")
    if request["action"] == "status":
        return target_state(root, path, request["entries"])
    if request["action"] != "write" or request["plan"]["target"] != "codex":
        raise ValueError("未知设备操作")
    plan = request["plan"]
    expected = request["expected"]
    if str(root) != expected["root"] or plan["path"] != path:
        raise ValueError("远端 Codex 目录已变化。")
    bridge = Bridge(path, home=home, codex_home=root)
    if str(bridge.project) != path:
        raise ValueError("请先在 ZCode 中选择实际项目目录。")
    result = apply(bridge, plan, desktop=False, expected=(expected["pid"], expected["todo"]))
    saved = target_state(root, path, plan["entries"])
    if saved["todo"] or not saved["pid"]:
        raise ValueError("远端 Codex 索引回读失败，请刷新。")
    return dict(**result, pid=saved["pid"], root=str(root))


def respond(request):
    try:
        return {"result": run(request)}
    except sqlite3.Error:
        return {"error": "设备数据库不可用，请检查客户端初始化状态、版本和访问权限。"}
    except (OSError, TypeError, KeyError, ValueError) as exc:
        if type(exc) is ValueError and str(exc).startswith(("远端", "请", "已有", "无法", "目标", "相同")):
            return {"error": str(exc)}
        return {"error": "设备数据读取或写入失败，请检查项目路径、运行用户及权限。"}
