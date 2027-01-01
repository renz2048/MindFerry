"""Pure merge rules. Compare structured messages, never parse role markers in text."""
from dataclasses import dataclass
from collections import defaultdict
from heapq import heappush, heappop

from .sources import fingerprint
from .native import dump


@dataclass(frozen=True)
class Event:
    id: str
    object_id: str
    source: str
    parents: tuple
    revision: str
    title: str
    body: str
    recipients: tuple = ("all",)


@dataclass(frozen=True)
class MergeResult:
    events: tuple
    new: tuple
    branches: tuple
    conflicts: tuple
    unresolved: tuple


def merge_events(events, known_ids=()):
    unique, collisions = {}, set()
    for event in events:
        if unique.setdefault(event.id, event) != event:
            collisions.add(event.id)
    waiting, children, queue = {}, defaultdict(list), []
    for eid, event in unique.items():
        waiting[eid] = len(event.parents)
        for parent in event.parents:
            children[parent].append(eid)
        if not event.parents and eid not in collisions:
            heappush(queue, (event.source, eid))
    ordered, versions, heads = [], defaultdict(list), set()
    while queue:
        _, eid = heappop(queue)
        event = unique[eid]
        ordered.append(event)
        heads.difference_update(event.parents)
        heads.add(eid)
        versions[event.object_id].append(event)
        for child in children[eid]:
            waiting[child] -= 1
            if not waiting[child] and child not in collisions:
                heappush(queue, (unique[child].source, child))
    conflicts = [dict(kind="identity", event_id=k) for k in sorted(collisions)]
    for obj, items in versions.items():
        if len({event.revision for event in items}) > 1:
            conflicts.append(dict(kind="revision", object_id=obj, events=[e.id for e in items]))
    known = set(known_ids)
    return MergeResult(tuple(ordered), tuple(e for e in ordered if e.id not in known),
                       tuple((k,) for k in sorted(heads)), tuple(conflicts),
                       tuple(sorted(set(unique) - {e.id for e in ordered})))


def project_events(events, target, allowed_sources):
    result, available = [], set()
    for event in events:
        if event.source not in allowed_sources:
            continue
        if target not in event.recipients and "all" not in event.recipients:
            continue
        if available.issuperset(event.parents):
            result.append(event)
            available.add(event.id)
    return tuple(result)


def turns(messages):
    """One or more visible user inputs followed by the visible response."""
    result, current = [], []
    for role, text in messages:
        if role not in ("用户", "助手") or not isinstance(text, str) or not text.strip():
            raise ValueError("无法确认问答角色或正文")
        if role == "用户" and current and current[-1][0] == "助手":
            result.append(current)
            current = []
        if not current and role != "用户":
            raise ValueError("缺少可见用户输入")
        current.append([role, text])
    if not current or current[-1][0] != "助手":
        raise ValueError("会话尚未完成")
    return result + [current]


def digests(rounds):
    return [fingerprint(dump(turn)) for turn in rounds]


def codex_replies(messages):
    """Keep distinct user inputs and one ordered final answer per Codex turn."""
    output = []
    for role, body in messages:
        if role == "助手" and output and output[-1][0] == role:
            output[-1][1] += "\n\n" + body
        else:
            output.append([role, body])
    return output


def compare(source, target, base, managed):
    """Compare with the last confirmed prefix, including local rollbacks."""
    common = 0
    for left, right in zip(source, target):
        if left != right:
            break
        common += 1
    if source[:len(base)] != base or target[:len(base)] != base:
        return "conflict", common
    if common == len(source):
        return "verified", common
    if managed and common == len(target) == len(base):
        return "append", common
    return "conflict", common


def sequence(thread, binding, rounds, prior_ids=()):
    """An inherited, proven prefix reuses the original event IDs."""
    result, parents = [], ()
    for i, digest in enumerate(digests(rounds)):
        eid = prior_ids[i] if i < len(prior_ids) else fingerprint(dump([thread, binding, parents, digest]))
        result.append(Event(eid, eid, binding, parents, digest, "", ""))
        parents = (eid,)
    return result


def extension_diff(old, new):
    before = {x["id"]: x for x in old}
    after = {x["id"]: x for x in new}
    return dict(added=[after[k] for k in sorted(after.keys() - before.keys())],
                removed=[before[k] for k in sorted(before.keys() - after.keys())],
                changed=[dict(before=before[k], after=after[k]) for k in sorted(before.keys() & after.keys())
                         if before[k] != after[k]])
