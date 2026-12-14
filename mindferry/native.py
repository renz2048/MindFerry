"""Offline import adapters for local Codex Desktop and ZCode v2.

Only additive writes. Each content revision has its own identity. The caller
opens the transaction and manages backup / cleanup of new external files.
"""
from __future__ import annotations

import json
import os
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .sources import canonical, fingerprint


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def insert(db, table, **values):
    names = ",".join(values)
    placeholders = ",".join("?" for _ in values)
    db.execute(f"INSERT INTO {table} ({names}) VALUES ({placeholders})", tuple(values.values()))


def uid():
    return str(uuid.uuid4())


def now():
    return int(time.time() * 1000)


def codex_project(db, path, name, ms):
    pid = uid()
    position = db.execute("SELECT coalesce(max(position),-1)+1 FROM projects").fetchone()[0]
    insert(db, "projects", id=pid, name=name, position=position, created_at_ms=ms, updated_at_ms=ms)
    insert(db, "project_roots", project_id=pid, path=str(path), position=0)
    return pid


def zcode_project(db, path, name, ms):
    host = db.execute("SELECT host_id FROM hosts WHERE kind='local' AND host_id='local'").fetchone()
    if not host:
        raise ValueError("未找到 ZCode 本机工作区，请先在 ZCode 中初始化一个本机项目")
    pid = uid()
    if db.execute("SELECT 1 FROM projects WHERE deleted=0 AND host_id='local' AND name=?",
                  (name,)).fetchone():
        name += " · " + fingerprint(canonical(path))[:6]
    position = db.execute("SELECT coalesce(min(position),0)-1 FROM projects").fetchone()[0]
    insert(db, "projects", project_id=pid, host_id="local", name=name, position=position,
           created_at=ms, updated_at=ms)
    insert(db, "project_roots", project_id=pid, root_path=str(path), position=0, is_primary=1)
    return pid


def write_new(root, path, content, created):
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("客户端写入路径异常")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        created.append(path)
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())


def codex_rollout(tid, cwd, ms, provider, version, messages):
    """Record UI events and the corresponding model-visible text separately."""
    timestamp = datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    data = bytearray()

    def push(kind, **payload):
        data.extend((dump(dict(timestamp=timestamp, type=kind, payload=payload)) + "\n").encode())

    def event(kind, **values):
        push("event_msg", type=kind, **values)

    push("session_meta", id=tid, session_id=tid, timestamp=timestamp, cwd=str(cwd),
         originator="Codex Desktop", cli_version=version, source="vscode",
         thread_source="user", history_mode="legacy", model_provider=provider,
         runtime_workspace_roots=[str(cwd)])
    turn = None
    last = None

    def complete():
        event("task_complete", turn_id=turn, root_turn_id=turn, last_agent_message=last,
              started_at=ms // 1000, completed_at=ms // 1000, duration_ms=0)

    for role, body in messages:
        user = role == "用户"
        if turn is None or (user and last is not None):
            if turn:
                complete()
            turn, last = uid(), None
            event("task_started", turn_id=turn, root_turn_id=turn, started_at=ms // 1000,
                  collaboration_mode_kind="default")
        iid = uid()
        if user:
            item = dict(type="UserMessage", id=iid, client_id=None,
                        content=[dict(type="text", text=body, text_elements=[])])
        else:
            last = body
            item = dict(type="AgentMessage", id=iid, content=[dict(type="Text", text=body)],
                        phase="final_answer")
        event("item_completed", thread_id=tid, turn_id=turn, item=item,
              started_at_ms=ms, completed_at_ms=ms)
        if user:
            event("user_message", message=body, images=[], local_images=[], text_elements=[])
        else:
            event("agent_message", message=body, phase="final_answer")
        push("response_item", type="message", role="user" if user else "assistant",
             content=[dict(type="input_text" if user else "output_text", text=body)],
             **({} if user else {"phase": "final_answer"}))
    if turn:
        complete()
    return bytes(data)


def to_codex(db, root, path, pid, entry, ms, created):
    tid, title, messages = entry["id"], entry["title"], entry["messages"]
    sample = db.execute("""SELECT model_provider,cli_version FROM threads
        WHERE source='vscode' AND thread_source='user' ORDER BY updated_at DESC LIMIT 1""").fetchone()
    provider, version = sample or ("openai", "0.177.4")
    local = datetime.fromtimestamp(ms / 1000)
    file = root / "sessions" / local.strftime("%Y/%m/%d") / (
        local.strftime("rollout-%Y-%m-%dT%H-%M-%S-") + tid + ".jsonl")
    write_new(root, file, codex_rollout(tid, path, ms, provider, version, messages), created)
    first = next((body for role, body in messages if role == "用户"), title)
    insert(db, "threads", id=tid, rollout_path=str(file), created_at=ms // 1000, updated_at=ms // 1000,
           created_at_ms=ms, updated_at_ms=ms, source="vscode", thread_source="user",
           model_provider=provider, cwd=str(path), originator="Codex Desktop", title=title,
           name=title, preview=first[:500], first_user_message=first, has_user_event=1,
           sandbox_policy=dump({"type": "read-only"}), approval_mode="on-request",
           project_id=pid, history_mode="legacy", cli_version=version)


def zcode_id(kind, ms):
    chars = "0123456789abcdefghijklmnopqrstuvwxyz"
    code = ""
    while ms:
        ms, n = divmod(ms, 36)
        code = chars[n] + code
    return f"{kind}_{code}_{uid()}"


def zcode_message(db, tid, seq, ms, role, text, cwd, model, parent, turn):
    user = role == "用户"
    mid = zcode_id("msg", ms)
    info = dict(role="user" if user else "assistant", time={"created": ms}, agent="zcode-agent",
                semantics=dict(origin="real_user" if user else "agent_runtime",
                               kind="user_prompt" if user else "assistant_response",
                               uiVisibility="visible", providerVisibility="visible",
                               transcriptVisibility="visible"))
    if user:
        parent, turn = mid, "turn_" + uid()
        info.update(anchor=dict(turnId=turn, origin="realUser", sourceCommandId=uid()),
                    modelSelection=model,
                    model=dict(providerID=model["providerId"], modelID=model["modelId"]))
    else:
        info["time"]["completed"] = ms
        info.update(parentID=parent, modelId=model["modelId"], providerId=model["providerId"],
                    mode="build", planEnabled=False, path=dict(cwd=cwd, root=cwd), cost=0,
                    tokens=dict(total=0, input=0, output=0, reasoning=0, cache=dict(read=0, write=0)),
                    finish="stop", anchor=dict(turnId=turn, historyRoundCount=seq // 2,
                                               orderedMessageIds=[parent, mid], boundaryMessageId=mid,
                                               goalBoundary={"kind": "none"}))
    insert(db, "cli.message", id=mid, session_id=tid, sequence=seq, time_created=ms,
           time_updated=ms, data=dump(info))
    part = dict(type="text", text=text, time=dict(start=ms, end=ms))
    if not user:
        part["blockIndex"] = 0
    insert(db, "cli.part", id=zcode_id("part", ms), message_id=mid, session_id=tid,
           sequence=0, time_created=ms, time_updated=ms, data=dump(part))
    return parent, turn


def to_zcode(db, root, path, pid, entry, ms, created):
    tid, title, messages = entry["id"], entry["title"], entry["messages"]
    sample = db.execute("""SELECT s.version,e.data FROM cli.session s
         JOIN cli.session_entry e ON e.session_id=s.id
         WHERE e.type='runtime/model_selection' AND s.parent_id IS NULL
         AND s.time_deleted IS NULL ORDER BY s.time_updated DESC LIMIT 1""").fetchone()
    if not sample:
        raise ValueError("请先在 ZCode 中完成一次本机对话，以确定版本和模型")
    version, raw = sample
    selection = json.loads(raw)["modelSelection"]
    model = {k: selection[k] for k in ("providerId", "modelId")}
    model_name = model["providerId"] + "/" + model["modelId"]
    cwd, trace = str(path), uid()
    old = db.execute("SELECT project_id FROM cli.session WHERE directory=? LIMIT 1", (cwd,)).fetchone()
    key = old[0] if old else "proj_" + re.sub("[^a-z0-9]+", "-", cwd.lower()).strip("-")
    begin = ms - len(messages)
    insert(db, "cli.session", id=tid, project_id=key, slug=tid, directory=cwd, path=cwd,
           title=title, version=version, time_created=begin, time_updated=ms, task_type="interactive",
           title_source="custom", time_title_updated=ms, trace_id=trace, last_outcome="completed")
    for suffix, payload in [("execution_state", dict(mode="build", planEnabled=False)),
                            ("model_selection", dict(modelSelection=model))]:
        insert(db, "cli.session_entry", id=tid + ":runtime-" + suffix.replace("_", "-"),
               session_id=tid, type="runtime/" + suffix, time_created=begin,
               time_updated=ms, data=dump(payload))
    parent = turn = None
    for i, (role, text) in enumerate(messages):
        parent, turn = zcode_message(db, tid, i, begin + i, role, text, cwd, model, parent, turn)
    meta = dict(taskId=tid, traceId=trace, title=title, titleOverridden=True, workspacePath=cwd,
                createdAt=begin, updatedAt=ms, mode="build", model=model_name,
                provider="glm", status="completed")
    insert(db, "tasks", workspace_key=cwd, workspace_path=cwd, task_id=tid, title=title,
           task_status="completed", provider="glm", mode="build", model=model_name,
           created_at=begin, updated_at=ms, title_overridden=1, meta_json=dump(meta),
           searchable_text="\n".join(body for _, body in messages)[:50000],
           host_id="local", root_path=cwd, project_id=pid, cli_title=title,
           cli_title_source="custom", cli_created_at=begin, cli_updated_at=ms,
           cli_last_outcome="completed", cli_deleted=0)
