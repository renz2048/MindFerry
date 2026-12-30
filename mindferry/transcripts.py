"""Conservative, read-only projections of DSH v4 and WorkBuddy local event logs."""
from collections import defaultdict
import io
import json
import re

from .sources import canonical, text_parts


def events(path):
    opener = open
    errors = (EOFError, OSError)
    if path.suffix == ".zstd":
        try:
            from compression import zstd
        except ImportError:
            import zstandard as zstd
        opener = zstd.open
        errors += (zstd.ZstdError,)
    try:
        with opener(path, "rb") as data, io.BufferedReader(data) as stream:
            for raw in stream:
                if not raw.endswith(b"\n"):
                    raise ValueError("日志尾部不完整")
                yield json.loads(raw)
    except errors as exc:
        raise ValueError("日志读取失败") from exc


def dsh(records, tid, roots):
    header = next(records, {})
    if (header.get("type") != "session" or header["version"] != 4 or header["id"] != tid
            or header.get("parentSession") or header.get("origin") or header.get("delegationDepth") != 0
            or canonical(header["cwd"]) not in roots):
        raise ValueError("DSH 头记录与工作区不一致")
    result, skipped = [], 0
    turn = None
    for seq, event in enumerate(records):
        if event["seq"] != seq:
            raise ValueError("DSH 缺少前序")
        kind, data = event["type"], event.get("data", {})
        if kind == "turn/start":
            if turn is not None:
                raise ValueError("DSH 轮次交错")
            turn = data["turn"]
            questions, answer, step, ended = [], "", None, False
        elif turn is None:
            continue
        elif kind == "step/start":
            step, answer, ended = data["step"], "", False
        elif kind == "user/message" and data.get("source", {}).get("kind") == "user":
            answer = ""
            if data.get("role") == "user" and event.get("surfaceOp") == "append":
                questions.append(text_parts(data["content"]))
        elif kind in ("tool/call", "tool/result", "assistant/attempt"):
            answer = ""
        elif kind == "assistant/message":
            msg = data["message"]
            parts = msg["content"]
            answer = ""
            if (data.get("turn") == turn and data.get("step") == step and not ended
                    and msg["role"] == "assistant" and msg.get("source", {}).get("kind") == "model"
                    and event.get("surfaceOp") == "append"
                    and all(p["type"] in ("text", "reasoning") for p in parts)):
                answer = text_parts(parts)
        elif kind == "step/end":
            ended = data["turn"] == turn and data["step"] == step
        elif kind == "turn/end":
            if (data["turn"] == turn and data["reason"]["kind"] == "completed" and ended
                    and questions and all(questions) and answer):
                result.extend(("用户", q) for q in questions)
                result.append(("助手", answer))
            else:
                skipped += 1
            turn = None
    return result, skipped + int(turn is not None)


def workbuddy(records, tid, roots):
    requests = defaultdict(list)
    for event in records:
        kind = event.get("type")
        if kind not in ("message", "function_call", "function_call_result", "acp-terminal-state"):
            continue
        if event.get("cwd") and canonical(event["cwd"]) not in roots:
            raise ValueError("工作目录不一致")
        if event.get("sessionId", tid) != tid:
            raise ValueError("会话编号不一致")
        meta = event.get("providerData") or {}
        rid = event.get("requestId") if kind == "acp-terminal-state" else meta.get("conversationRequestId")
        if not rid:
            continue
        if any(meta.get(k) or event.get(k) for k in
               ("isCompacted", "compactionId", "isCompactInternal", "isSummary", "compactType")):
            continue
        if kind == "message" and event.get("sessionId") != tid:
            raise ValueError("缺少消息归属")
        requests[rid].append(event)
    result, skipped = [], 0
    for rid, batch in requests.items():
        end = batch[-1]
        if (len(batch) < 3 or end["type"] != "acp-terminal-state" or end.get("stopReason") != "end_turn"
                or end.get("rootRequestId") != rid or end.get("attempt") != 1
                or any(e["type"] == "acp-terminal-state" for e in batch[:-1])):
            skipped += 1
            continue
        ask, reply = batch[0], batch[-2]
        if (ask["type"] != "message" or ask.get("role") != "user"
                or ask["providerData"].get("startsNewUserRequest") is not True
                or any(e.get("role") == "user" or e.get("status") == "incomplete" for e in batch[1:-1])
                or reply["type"] != "message" or reply.get("role") != "assistant"
                or reply.get("status") != "completed"):
            skipped += 1
            continue
        # Never carry adjacent system reminders into the user's message.
        questions = [match[1].strip() for p in ask["content"] if p.get("type") == "input_text"
                     if (match := re.fullmatch(r"<user_query>(.*?)</user_query>", p["text"].strip(), re.S))]
        answer = "\n".join(p["text"] for p in reply["content"] if p.get("type") == "output_text").strip()
        if len(questions) == 1 and questions[0] and answer:
            result.extend([("用户", questions[0]), ("助手", answer)])
        else:
            skipped += 1
    return result, skipped


def read(root, agent, tid, roots):
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", tid):
        raise ValueError("无法确认日志位置")
    if agent == "dsh":
        files = list((root / "sessions").glob(f"*/{tid}/session.v4.jsonl*"))
        files = [p for p in files if p.name in ("session.v4.jsonl", "session.v4.jsonl.zstd")]
        reader = dsh
    else:
        files = list((root / "projects").glob(f"*/{tid}.jsonl"))
        reader = workbuddy
    if len(files) != 1 or files[0].resolve() != files[0] or not files[0].is_file():
        raise ValueError("日志缺失或位置不唯一")
    path = files[0]
    before = path.stat()
    result = reader(events(path), tid, {canonical(p) for p in roots})
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError("日志已变化")
    return result
