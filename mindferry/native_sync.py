"""Group conversation synchronization. The coordinator stores IDs and hashes, not transcripts."""
import json
import subprocess
import uuid

from . import catalog, conversation_store as store, groups, sync_engine as engine
from .native import dump, now
from .bridge import redact

ERRORS = catalog.ERRORS + (RuntimeError, ImportError, subprocess.SubprocessError)


def links(db, gid):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='native_links'").fetchone():
        return {}, {}
    rows = db.execute("""SELECT binding,item,thread,tid,history,managed,active
                         FROM native_links WHERE group_id=?""", (gid,))
    known = {(b, item): dict(thread=thread, tid=tid, managed=bool(managed), active=bool(active),
                             **json.loads(history)) for b, item, thread, tid, history, managed, active in rows}
    pending = {(b, item): json.loads(op) for b, item, op in db.execute(
        "SELECT binding,item,operation FROM native_pending WHERE group_id=?", (gid,))}
    return known, pending


def native_id(agent, seed):
    return {"zcode": "sess_", "dsh": "session-"}.get(agent, "") + str(uuid.uuid5(uuid.NAMESPACE_URL, seed))


def build(home, db, group, projects, req, docs, *, live=False):
    gid = group["id"]
    members = {m["id"]: m for m in group["members"]}
    targets = req.get("targets")
    choices = req.get("resolutions", {})
    if not isinstance(targets, list) or not targets or len(set(targets)) != len(targets):
        raise ValueError("请选择不重复的接收成员")
    if not isinstance(choices, dict) or not docs or any(d["kind"] != "chat" for d in docs):
        raise ValueError("原生同步仅支持已核对的会话，请将摘要和记忆单独交接")
    known, pending = links(db, gid)
    jobs, rows, conflicts, proposed = [], [], [], {}
    docs.sort(key=lambda d: (known.get((d["binding"], d["id"]), {}).get("managed", False),
                             d["binding"], d["id"]))
    for doc in docs:
        src = known.get((doc["binding"], doc["id"]))
        thread = src["thread"] if src else catalog.key(gid, doc["binding"], doc["id"])
        rounds = engine.turns(doc["messages"])
        # A WSL source can have several visible answers before the next user
        # input. Keep the source revision intact and normalize only for Codex.
        joined = 0
        if members[doc["source"]].get("wsl"):
            normalized = engine.codex_replies(doc["messages"])
            joined = len(doc["messages"]) - len(normalized)
            if joined:
                rounds = engine.turns(normalized)
        hashes = engine.digests(rounds)
        previous = src["hashes"] if src else []
        changed = hashes[:len(previous)] != previous
        prefix = 0
        for a, b in zip(previous, hashes):
            if a != b:
                break
            prefix += 1
        sequence = engine.sequence(thread, doc["binding"], rounds, src["events"][:prefix] if src else ())
        merged = engine.merge_events(sequence, known_ids=src["events"] if src else ())
        if merged.unresolved or merged.conflicts:
            raise ValueError("轮次前序无法核对")
        for target in targets:
            member = members.get(target)
            if not member or member["role"] not in ("both", "receive") or member.get("wsl"):
                raise ValueError("目标未获原生接收许可")
            if target == doc["source"]:
                continue
            binding = member["binding"]
            key = catalog.key(gid, thread, doc["binding"], doc["id"], binding)
            row = dict(key=key, target=target, agent=member["agent"], item=doc["id"],
                       title=doc["title"], state="blocked", added=0, total=len(rounds))
            rows.append(row)
            if member["agent"] == "antigravity":
                row.update(reason="Antigravity 尚不支持原生历史写入，请改用材料交接")
                continue
            if target not in projects:
                row.update(state="offline", reason="目标离线或项目已变更")
                continue
            try:
                evidence = store.check(home, member)
                agent = member["agent"]
                if joined and agent != "codex":
                    raise ValueError("含多段助手答复，请先用材料交接核对")
                if joined:
                    row["joinedReplies"] = joined
                if agent == "workbuddy" and any(len(t) != 2 or "</user_query>" in t[0][1] for t in rounds):
                    raise ValueError("WorkBuddy 不支持本轮的多段输入，请使用材料交接")
                if any(sum(m[0] == "助手" for m in t) > 1 for t in rounds):
                    raise ValueError("含多段助手答复，请先用材料交接核对")
                copies = [link for (b, _), link in known.items() if b == binding and link["thread"] == thread]
                ids = [e.id for e in sequence]
                def rank(link):
                    count = 0
                    for left, right in zip(ids, link["events"]):
                        if left != right:
                            break
                        count += 1
                    return count, link["active"], link["tid"]
                prior = max(copies, key=rank, default=None)
                inherited = set()
                if src and src["managed"]:
                    inherited = {eid for eid, owner in db.execute(
                        "SELECT event_id,source FROM sync_events WHERE group_id=? AND object_id=?",
                        (gid, thread)) if owner != doc["binding"] and eid in src["events"]}
                if src and src["managed"] and (not prior or not inherited.issubset(prior["events"])):
                    raise ValueError("不能把已接收的副本转授另一成员，请从原始来源选择")
                intent = pending.get((binding, key))
                account = catalog.key(doc["revision"], member["binding"], doc["binding"])
                tid = prior["tid"] if prior else native_id(agent, key)
                if intent:
                    tid = intent["tid"]
                retry = intent and intent.get("seed")
                if retry:
                    from . import codex_app
                    if intent["account"] != account or member["agent"] != "codex":
                        raise ValueError("上次在线同步尚未核对，请先恢复原选择")
                    tid = codex_app.interrupted(home, member["roots"][0], retry, rounds)
                    row.update(seed=retry, branch=intent.get("branch", False))
                    if not live:
                        store.read(home, member, tid)
                    actual = [msg for turn in rounds for msg in turn]
                else:
                    actual = store.read(home, member, tid)
                actual_rounds = engine.turns(actual) if actual else []
                current = engine.digests(actual_rounds)
                signature = store.seal(home, member, tid) if actual and (
                    not prior or prior["managed"] or intent) else ""
                row.update(evidence=evidence, signature=signature, existing=catalog.key(current))
                state, common = "new", 0
                if intent and intent["account"] != account and actual and (
                        not prior or current != prior["hashes"]):
                    raise ValueError("上次写入未核对，请先恢复当时的来源版本")
                if intent and current == hashes:
                    state, common = "recover", len(hashes)
                elif prior:
                    base = prior["hashes"]
                    state, common = engine.compare(hashes, current, base, prior["managed"])
                    if state == "append" and (signature != prior["seal"] or signature == "paginated"):
                        state = "conflict"
                    if live and state == "append":
                        row.update(state="waiting", reason="已有会话需要追加轮次，请选择退出后继续")
                        continue
                    if changed or not actual:
                        state = "conflict"
                elif actual:
                    raise ValueError("目标编号已有未映射内容，已暂停")
                elif changed:
                    state = "conflict"
                destination = (binding, tid)
                if destination in proposed and state == "append":
                    other, other_rounds = proposed[destination]
                    if ids == other[:len(ids)]:
                        state = "covered"
                    else:
                        current, actual_rounds = engine.digests(other_rounds), other_rounds
                        common = next((i for i, pair in enumerate(zip(ids, other)) if pair[0] != pair[1]),
                                      min(len(ids),len(other)))
                        state = "conflict"
                if state == "conflict":
                    conflict_id = catalog.key(key, current, hashes, signature)
                    choice = choices.get(conflict_id)
                    row["conflictId"] = conflict_id
                    conflict = dict(key=conflict_id, target=target, title=doc["title"], common=common,
                                    sourceExtra=len(hashes)-common, targetExtra=len(current)-common,
                                    reason=("同批来源从同一处续写" if destination in proposed else
                                            "已确认历史发生变化" if changed or not actual else "两端已有不同的续写"),
                                    sourceText=rounds[common:common+1],
                                    targetText=[[[r, redact(body)] for r, body in turn]
                                                for turn in actual_rounds[common:common+1]]
                                               if member["role"] == "both" else [])
                    conflicts.append(conflict)
                    if choice == "fork":
                        tid = native_id(agent, catalog.key(key, hashes, current, "fork"))
                        if store.read(home, member, tid) is not None:
                            raise ValueError("已有同编号分支，请先核对")
                        state = "fork"
                    elif choice == "skip":
                        state = "skip"
                    else:
                        row.update(state="conflict")
                        continue
                start = common if state == "append" else 0
                row.update(state=state, tid=tid, common=common,
                           added=len(rounds)-start if state in ("new","fork","append") else 0)
                if state in ("new","fork","append","recover"):
                    proposed[binding,tid] = (ids, rounds)
                    jobs.append((row, member, doc, thread, sequence, rounds, start, account, src))
            except ERRORS as exc:
                row.update(state="blocked", reason=str(exc) if type(exc) is ValueError else "目标格式、权限或依赖不兼容")
    if not rows:
        raise ValueError("请选择来源之外的接收成员")
    if set(choices) - {c["key"] for c in conflicts}:
        raise ValueError("分支状态已变化，请重新预览")
    token = catalog.key(gid, group["version"], rows, [(d["id"], d["revision"]) for d in docs], choices, live)
    return dict(token=token, writes=len(jobs), targets=rows, conflicts=conflicts, items=docs), jobs


def link(db, gid, binding, item, tid, thread, events, seal, managed, active):
    history = dump(dict(events=[e.id for e in events], hashes=[e.revision for e in events], seal=seal))
    if active:
        db.execute("UPDATE native_links SET active=0 WHERE group_id=? AND binding=? AND thread=?",
                   (gid, binding, thread))
    db.execute("INSERT OR REPLACE INTO native_links VALUES(?,?,?,?,?,?,?,?)",
               (gid, binding, item, thread, tid, history, int(managed), int(active)))


def apply_job(home, req, job, server=None):
    row, member, doc, thread, sequence, rounds, start, account, src = job
    gid, binding, tid = req["group"], member["binding"], row["tid"]
    with groups.ledger(home, True) as db:
        groups.current(db, req)
        if server and (row["state"] != "recover" or row.get("seed")):
            if start or member["agent"] != "codex" or store.directory(member) != server.dest:
                raise ValueError("在线接续仅支持在已核对的本机 Codex 项目新建会话")
            branch = row.get("branch") or row["state"] == "fork"
            if not row.get("seed"):
                if store.read(home, member, tid) is not None:
                    raise ValueError("目标已变化，未覆盖")
                tid = row["tid"] = server.fork(tid, rounds)
            server.assign(tid, doc["title"] + (" · 分支" if branch else ""))
        elif row["state"] != "recover":
            if store.read(home, member, tid) is not None and not start:
                raise ValueError("目标已变化，未覆盖")
            title = doc["title"] if row["state"] != "fork" else doc["title"] + " · 分支"
            row["backup"] = store.write(home, member, tid, title, rounds[start:], start, row["signature"])
        actual = store.read(home, member, tid)
        if not actual or engine.turns(actual) != rounds:
            raise ValueError("写后回读不一致，暂停重复写入")
        if server:
            server.verify(tid, rounds)
        signature = store.seal(home, member, tid)
        for event in sequence:
            db.execute("""INSERT OR IGNORE INTO sync_events VALUES(?,?,?,?,?,?,?,?)""",
                       (gid, event.id, thread, event.source, event.revision, dump(event.parents), "{}", now()))
        # A revised source must not silently become the baseline of an old branch.
        if (not src or row["state"] == "fork" or row.get("branch")
                or [e.revision for e in sequence][:len(src["hashes"])] == src["hashes"]):
            link(db, gid, doc["binding"], doc["id"], doc["nativeId"], thread, sequence,
                 src["seal"] if src else "", bool(src and src["managed"]), not src or src["active"])
        link(db, gid, binding, catalog.key(member["id"], "chat", tid), tid, thread, sequence, signature, True, True)
        db.execute("DELETE FROM native_pending WHERE group_id=? AND binding=? AND item=?", (gid,binding,row["key"]))


def exchange(home, req, *, server=None):
    projects, _ = catalog.discover(home)
    with groups.ledger(home) as db:
        group = groups.current(db, req)
    if req.get("version") != group["version"]:
        raise ValueError("请刷新同步组")
    docs = groups.selected(home, group, projects, req)
    confirm = req["op"] == "nativeConfirm"
    reservations = {}
    with groups.ledger(home, confirm) as db:
        groups.current(db, req)
        plan, jobs = build(home, db, group, projects, req, docs, live=server is not None)
        if not confirm:
            return plan
        if req.get("token") != plan["token"]:
            raise ValueError("目标、来源或分支已变化，请重新预览")
        if any(r["state"] == "conflict" for r in plan["targets"]):
            raise ValueError("请选择保留分支或跳过冲突")
        for row, member, _, _, _, _, _, account, _ in jobs:
            if row["state"] == "recover":
                continue
            intent = dict(tid=row["tid"], account=account)
            if server:
                # Reserve the job without claiming a fork has started. Another adapter
                # may supersede a queued job, but cannot issue the same fork twice.
                intent["queued"] = uuid.uuid4().hex
                reservations[row["key"]] = intent
            db.execute("INSERT OR REPLACE INTO native_pending VALUES(?,?,?,?)",
                       (group["id"], member["binding"], row["key"], dump(intent)))
    written = 0
    for job in jobs:
        row = job[0]
        try:
            if server and row["state"] != "recover":
                with groups.ledger(home, True) as db:
                    groups.current(db, req)
                    queued = reservations[row["key"]]
                    intent = dict(queued, seed=row["tid"], branch=row["state"] == "fork")
                    changed = db.execute("""UPDATE native_pending SET operation=?
                        WHERE group_id=? AND binding=? AND item=? AND operation=?""",
                        (dump(intent), group["id"], job[1]["binding"], row["key"], dump(queued)))
                    if changed.rowcount != 1:
                        raise ValueError("同步记录已变化，请重新预览")
            apply_job(home, req, job, server)
            written += int(row["state"] != "recover")
            row.update(state="verified")
        except ERRORS as exc:
            row.update(state="failed", reason=str(exc) if type(exc) is ValueError else "未能确认写入，请核对备份与目标")
    return dict(plan, written=written)
