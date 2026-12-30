"""One WSL-to-local Codex operation, backed by the normal group and native ledgers."""
from pathlib import Path

from . import catalog, groups, native_sync, sync_engine, transfer, wsl_local, wsl_sync
from .sources import canonical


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
    target = wsl_sync.target(home, local, "codex")
    member = codex_member(home, dest)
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
        if any(sum(role == "助手" for role, _ in turn) > 1 for turn in rounds):
            data["warnings"].append("含多段助手答复的会话已跳过，请使用材料交接核对。")
            continue
        chats.append(dict(item, turns=len(rounds)))
    token = catalog.key("continue", source["id"], source["destination"], stamp, target,
                        group and group["version"], [(r["id"], r["revision"]) for r in chats])
    view = dict(source=source["id"], destination=str(dest), copy=entries is not None,
                files=files, state=target["state"], name=member["name"] if member else source["name"],
                groupName=group and group["name"], token=token, items=chats, warnings=data["warnings"])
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


def dispatch(req, home, source):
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
        raise ValueError("所选会话无效，请重新读取")
    project_only = req.get("projectOnly", False)
    if type(project_only) is not bool or project_only == bool(refs):
        raise ValueError("请选择要接续的会话，或明确选择仅准备项目")
    dest = Path(local["destination"])
    wsl_sync.idle("codex")
    if entries is not None:
        wsl_local.copy_project(home, source, dest, entries, plan["files"], stamp)
    result = dict(copied=plan["copy"], destination=str(dest), name=plan["name"], state=plan["state"],
                  backup=None, written=0, targets=[], group=None)
    try:
        if plan["state"] != "exists":
            result["backup"] = wsl_sync.register(home, local, "codex", target["token"])
        elif wsl_sync.target(home, local, "codex") != target:
            raise ValueError("目标项目已变化，请重新核对")
        if not refs:
            return result
        group, member = ensure_group(home, source, dest, group)
        result.update(group=group["id"], groupName=group["name"])
        args = dict(group=group["id"], version=group["version"], targets=[member["id"]],
                    selections=[dict(source=source["id"], id=r["id"], revision=r["revision"]) for r in refs])
        preview = native_sync.exchange(home, dict(args, op="nativePreview"))
        if preview["conflicts"]:
            return dict(result, review=preview, request=args, members=group["members"])
        if preview["writes"]:
            preview = native_sync.exchange(home, dict(args, op="nativeConfirm", token=preview["token"]))
        result.update(written=preview.get("written", 0), targets=preview["targets"])
    except native_sync.ERRORS as exc:
        result["error"] = str(exc) if type(exc) is ValueError else "接续未完成，请检查客户端与备份后重新预览"
    return result
