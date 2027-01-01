"""Preview and explicitly restore a MindHub record to one local Codex workspace."""
from collections import defaultdict
from pathlib import Path
import uuid

from . import catalog, conversation_store as store, mindhub, sync_engine
from . import transfer, wsl_continue, wsl_local, wsl_sync
from .bridge import Bridge
from .sources import canonical, database


def selected(data, req):
    include = req.get("memories", True)
    chats = req.get("chats", True)
    if type(include) is not bool or type(chats) is not bool:
        raise ValueError("请核对导入范围")
    docs = []
    if chats:
        docs.extend(dict(chat, kind="chat") for chat in data["chats"])
    if include:
        for record in data["memories"]:
            docs.append(dict(kind="memory", origin=record["origin"], title="项目记忆 · " + data["name"],
                             messages=[["用户", mindhub.MEMORY_PROMPT], ["助手", record["text"]]]))
    for doc in docs:
        doc["key"] = catalog.key(doc["kind"], doc["origin"], doc["messages"])
    if "selection" in req:
        keys = req["selection"]
        if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
            raise ValueError("请重新核对选择")
        selected_keys = set(keys)
        docs = [doc for doc in docs if doc["key"] in selected_keys]
        if len(docs) != len(keys):
            raise ValueError("所选会话或记忆已变化，请重新核对")
    if not docs:
        raise ValueError("请至少选择一项会话或项目记忆")
    return docs


def project(home, dest, key):
    member = wsl_continue.codex_member(home, dest)
    bound, links = mindhub.bindings(home)
    mid = member["id"] if member else None
    if (any(proj == key and m != mid for m, (proj, _) in bound.items())
            or (mid in bound and bound[mid][0] != key)):
        raise ValueError("该项目已绑定其他目录或来源，请核对本机路径和项目编号")
    return member, {tid: link for (owner, tid), link in links.items() if owner == mid}


def plan_items(home, dest, member, links, data, docs):
    root = home / ".codex"
    known = defaultdict(list)
    memory = set()
    if member:
        mid = member["id"]
        rows = next(rows for m, rows in catalog.entries_for(home, "codex") if m["id"] == mid)
        local = {r["id"]: r for r in rows}
        existing = mindhub.memory_texts(root, set(local))
        for texts in existing.values():
            memory.update(catalog.key("hub-memory", mindhub.redact(text)) for text in texts)
        for tid, row in local.items():
            origin, kind, seal = links.get(tid, (catalog.key("hub-thread", mid, tid), "chat", ""))
            known[origin].append((tid, row, kind, seal))
            if kind == "memory":
                known[catalog.key("memory-followup", origin)].append((tid, row, "followup", ""))
        for tid, (origin, _, _) in links.items():
            if tid not in local and any(d["origin"] == origin for d in docs):
                raise ValueError("受管会话已归档、删除或更换项目，保留本机选择")
    rows, claimed = [], set()
    with database(root / "state_5.sqlite") as db:
        for doc in docs:
            origin = doc["origin"]
            messages = doc["messages"]
            row = dict(doc, state="new", common=0, seal="", tid=None)
            rows.append(row)
            candidates = known[origin]
            if doc["kind"] == "memory" and origin in memory and not candidates:
                row.update(state="verified")
                continue
            if candidates:
                row["state"] = "branch"
            for tid, local, kind, prior in candidates:
                if kind == "followup":
                    actual = mindhub.text_messages(root, local)
                    if (actual and actual[0][1] == mindhub.MEMORY_PROMPT
                            and actual[2:2+len(messages)] == messages):
                        row.update(state="verified", tid=None, common=len(messages))
                        break
                    continue
                if doc["kind"] != kind:
                    raise ValueError("会话来源和记忆记录不匹配")
                actual = mindhub.text_messages(root, local)
                if actual[:len(messages)] == messages:
                    row.update(state="verified", tid=tid, common=len(messages))
                    break
                if (kind == "chat" and prior and tid not in claimed and actual and
                        messages[:len(actual)] == actual and local["history_mode"] == "legacy"
                        and store.seal(home, member, tid) == prior and len(actual) > row["common"]):
                    row.update(state="append", common=len(actual), seal=prior, tid=tid)
            if row["state"] == "append":
                claimed.add(row["tid"])
            if row["state"] in ("new", "branch"):
                seed = catalog.key("hub-copy", data["project"], canonical(dest), origin, messages)
                tid = str(uuid.uuid5(uuid.NAMESPACE_URL, seed))
                if db.execute("SELECT 1 FROM threads WHERE id=?", (tid,)).fetchone():
                    if not member or store.read(home, member, tid) != [tuple(m) for m in messages]:
                        raise ValueError("同编号会话已变动，请在 Codex 核对原件")
                    row.update(state="recover")
                row["tid"] = tid
    return rows


def preview(home, folder, req, packet):
    data = packet["data"]
    dest = wsl_local.destination(home, dict(destination=str(folder)), req["destination"])
    member, links = project(home, dest, data["project"])
    name = member["name"] if member else data["name"]
    state, pid = wsl_sync.codex_state(home / ".codex", dest, name)
    docs = selected(data, req)
    rows = plan_items(home, dest, member, links, data, docs)
    memory_file = next((name for name in ("memories_v2_1.sqlite", "memories_1.sqlite")
                        if (home / ".codex" / name).is_file()), None)
    if not memory_file and any(
            row["kind"] == "memory" and row["state"] in ("new", "branch") for row in rows):
        raise ValueError("目标 Codex 缺少可用的项目记忆库，可取消勾选记忆后导入会话")
    stamp = wsl_local.identity(dest) if dest.exists() else None
    token = catalog.key("hub-import", str(folder), req["snapshot"], packet["digest"], str(dest),
                        stamp, pid, name, state, memory_file, rows)
    return dict(token=token, destination=str(dest), name=name, projectState=state, newFolder=not stamp,
                memoryFile=memory_file,
                branches=sum(row["state"] == "branch" for row in rows),
                rows=rows, running=transfer.running("codex")), pid


def exchange(home, folder, req, packet):
    view, pid = preview(home, folder, req, packet)
    if req["op"] == "hubPreview":
        return view
    if req.get("token") != view["token"]:
        raise ValueError("目录记录或目标已变化，请重新预览")
    wsl_sync.idle("codex")
    dest = Path(view["destination"])
    if view["newFolder"]:
        dest.mkdir(parents=True, exist_ok=False)
    wsl_local.destination(home, dict(destination=str(folder)), str(dest))
    bridge = Bridge(dest, home=home)
    if (bridge.folder.resolve() != home.resolve() / ".mindferry" / bridge.folder.name
            or (bridge.folder / "backups").resolve() != bridge.folder / "backups"):
        raise ValueError("本机备份目录异常")
    key = packet["data"]["project"]
    rows = view["rows"]
    new = [r for r in rows if r["state"] in ("new", "branch")]
    entries = [dict(id=r["tid"], title=r["title"] + (" · 分支" if r["state"] == "branch" else ""),
                    messages=r["messages"]) for r in new]
    memories = {r["tid"]: r["messages"][1][1] for r in new if r["kind"] == "memory"}
    plan = dict(target="codex", name=view["name"], path=str(dest), entries=entries,
                memory="", projectMemories=memories, memoryFile=view["memoryFile"])
    result = transfer.apply(bridge, plan, expected=(pid, [r["tid"] for r in new]), preserve_loose=True)
    backups = [result["backup"]] if result["backup"] else []
    member, _ = project(home, dest, key)
    if not member:
        raise ValueError("无法核实本机 Codex 项目")
    mid = member["id"]
    appended = 0
    verified = []
    with mindhub.ledger(home, True) as db:
        db.execute("INSERT OR IGNORE INTO hub_bindings VALUES (?,?,?)", (key, mid, str(dest)))
        if not db.execute("SELECT 1 FROM hub_bindings WHERE project=? AND member=?", (key, mid)).fetchone():
            raise ValueError("本机绑定发生变化，请重新核对")
        for r in rows:
            tid = r["tid"]
            if not tid:
                continue
            if r["state"] == "append":
                batch = sync_engine.turns(r["messages"][r["common"]:])
                start = len(sync_engine.turns(r["messages"][:r["common"]]))
                backups.append(store.write(home, member, tid, r["title"], batch, start, r["seal"]))
                appended += 1
            actual = store.read(home, member, tid)
            if not actual or [[role, mindhub.redact(text)] for role, text in actual][:len(r["messages"])] != r["messages"]:
                raise ValueError("导入的上下文回读不一致，请检查本机备份")
            if r["state"] != "verified":
                signature = store.seal(home, member, tid)
                db.execute("INSERT OR REPLACE INTO hub_links VALUES(?,?,?,?,?)",
                           (mid, tid, r["origin"], r["kind"], signature))
                verified.append(dict(tid=tid, state="verified"))
            elif db.execute("SELECT 1 FROM hub_links WHERE member=? AND tid=?", (mid, tid)).fetchone():
                verified.append(dict(tid=tid, state="verified"))
    ready, backup = wsl_continue.desktop_ready(home, dest, member["name"], verified, True)
    if backup:
        backups.append(backup)
    return dict(name=member["name"], destination=str(dest), created=len(new), appended=appended,
                skipped=sum(r["state"] == "verified" for r in rows), branches=view["branches"],
                sidebarReady=ready, backups=backups)
