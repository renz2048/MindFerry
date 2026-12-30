"""Explicitly approved local installation or non-sensitive manifest exchange."""
import json
import hashlib
import tomllib
from pathlib import Path

from . import catalog, groups, native, transport, extension_scan, bridge
from .extension_scan import SKILLS, usable
from .sync_engine import extension_diff


def inventory(home, member):
    if member.get("wsl"):
        _, route = catalog.wsl_source(home, member["id"])
        items = transport.exchange(route, "extensions")["items"]
        return items, {}
    return extension_scan.inventory(home, member)


def mcp_file(root, agent, name, url):
    """A minimal, disabled project declaration. Never import a command, headers or token."""
    if agent not in ("codex", "zcode"):
        raise ValueError("目标未验证项目级停用，已跳过")
    file = root / (".codex/config.toml" if agent == "codex" else ".zcode/config.json")
    if (not usable(file) or not file.resolve().is_relative_to(root)
            or file.exists() and (file.stat().st_nlink != 1 or file.stat().st_size > 2000000)):
        raise ValueError("项目配置位置异常")
    before = file.read_bytes() if file.exists() else None
    text = before.decode("utf-8-sig") if before is not None else ""
    entry = dict(url=url, enabled=False)
    if agent == "codex":
        config = tomllib.loads(text)
        servers = config.get("mcp_servers", {})
        if name not in servers:
            body = text.rstrip() + f'\n\n[mcp_servers."{name}"]\nurl = "{url}"\nenabled = false\n'
            if tomllib.loads(body)["mcp_servers"][name] != entry:
                raise ValueError("无法保留现有配置")
    else:
        if (root / "zcode.json").exists():
            raise ValueError("存在另一份 ZCode 项目配置，需手动合并")
        def unique(pairs):
            if len(pairs) != len(dict(pairs)):
                raise ValueError("配置包含重复字段")
            return dict(pairs)
        config = json.loads(text, object_pairs_hook=unique) if before is not None else {}
        servers = config.setdefault("mcp", {}).setdefault("servers", {})
        if not servers and (root / ".agents/mcp.json").exists():
            raise ValueError("新配置可能覆盖兼容文件，已暂停")
        entry["type"] = "http"
        if name not in servers:
            body = json.dumps({**config, "mcp": {**config["mcp"], "servers": {**servers, name: entry}}},
                              ensure_ascii=False, indent=2) + "\n"
    if name in servers:
        if servers[name] != entry:
            raise ValueError("同名服务配置不同，未覆盖")
        return file, before, before
    if name.casefold() in {k.casefold() for k in servers}:
        raise ValueError("存在近似同名服务")
    return file, before, body.encode()


def install(home, req, group, source, selected, files, targets):
    rows, jobs, items, occupied = [], [], [], set()
    for spec in selected:
        if spec["id"] not in files:
            raise ValueError("仅可安装无脚本和附属文件的独立 Markdown 技能")
        _, data = files[spec["id"]]
        service = spec["kind"] == "mcp"
        if service and len(selected) != 1:
            raise ValueError("请一次核对一项 MCP 配置")
        items.append(dict(spec, body=data.decode("utf-8-sig")))
        for member in targets:
            if len(member["roots"]) != 1:
                raise ValueError("目标需要唯一的项目根")
            root = Path(member["roots"][0])
            if service:
                row = dict(target=member["id"], name=spec["name"], status="blocked", path="")
                rows.append(row)
                try:
                    if not root.is_dir() or not usable(root) or root.resolve() == home.resolve():
                        raise ValueError("项目范围异常")
                    path, before, after = mcp_file(root, member["agent"], spec["name"], data.decode())
                    if path in occupied:
                        raise ValueError("目标重复")
                    occupied.add(path)
                    row.update(path=str(path), status="verified" if before == after else "new",
                               previous=hashlib.sha256(before).hexdigest() if before is not None else None)
                    if before != after:
                        jobs.append((row, root, path, after, before))
                except catalog.ERRORS as exc:
                    row["reason"] = str(exc) if type(exc) is ValueError else "无法安全读取配置"
                continue
            path = root / SKILLS[member["agent"]] / spec["name"] / "SKILL.md"
            if (not root.is_dir() or not usable(path) or not path.resolve().is_relative_to(root)
                    or path in occupied or root.resolve() == home.resolve()):
                raise ValueError("目标路径重复、范围异常或已重定向")
            occupied.add(path)
            state = "new"
            if path.parent.exists():
                state = "verified" if path.is_file() and path.read_bytes() == data else "blocked"
            row = dict(target=member["id"], name=spec["name"], path=str(path), status=state)
            rows.append(row)
            if state == "new":
                jobs.append((row, root, path, data, None))
    token = catalog.key("install", group["version"], source["binding"], selected, rows)
    reply = dict(items=items, deliveries=rows, token=token, writes=len(jobs))
    if req["op"] == "extensionPreview":
        return reply
    if token != req.get("token"):
        raise ValueError("技能或项目位置已变化，请重新预览")
    written = 0
    for row, root, path, data, before in jobs:
        try:
            if not usable(path):
                raise ValueError("目标已变化")
            if before is not None:
                folder = home.resolve() / ".mindferry" / "backups" / native.uid()
                if not usable(folder) or path.read_bytes() != before:
                    raise ValueError("配置已变化")
                backup = folder / path.name
                native.write_new(home.resolve(), backup, before, [])
                row["backup"] = str(backup)
                if path.read_bytes() != before:
                    raise ValueError("配置已变化")
                bridge.save(path, data.decode())
            else:
                if path.name == "SKILL.md":
                    path.parent.mkdir(parents=True, exist_ok=False)
                native.write_new(root, path, data, [])
            if path.read_bytes() != data:
                raise ValueError("写入后回读不一致")
            row["status"] = "verified"
            written += 1
        except (ValueError, OSError):
            row["status"] = "failed"
    return dict(reply, written=written)


def exchange(home, req):
    op = req["op"]
    projects, _ = catalog.discover(home)
    with groups.ledger(home, op != "extensionPreview") as db:
        group = groups.current(db, req)
        if req.get("version") != group["version"]:
            raise ValueError("请刷新同步组")
        source = groups.provider(group, projects, req["member"])
        specs, files = inventory(home, source)
        if op == "extensions":
            row = db.execute("SELECT data FROM extension_inventory WHERE group_id=? AND member_id=?",
                             (group["id"], source["binding"])).fetchone()
            old = json.loads(row[0]) if row else []
            db.execute("INSERT OR REPLACE INTO extension_inventory VALUES(?,?,?)",
                       (group["id"], source["binding"], native.dump(specs)))
            return dict(items=specs, diff=extension_diff(old, specs))
        ids = req.get("selected", [])
        selected = [s for s in specs if s["id"] in ids]
        if not isinstance(ids, list) or not ids or len(ids) != len(selected):
            raise ValueError("扩展选择已变化，请重新扫描")
        targets = [m for m in group["members"] if m["id"] in req["targets"] and m["id"] != source["id"]
                   and m["id"] in projects and not m.get("wsl") and m["role"] in ("both", "receive")]
        if not targets or len(targets) != len(req["targets"]):
            raise ValueError("请指定获准的本机成员")
        if req.get("install") is True:
            return install(home, req, group, source, selected, files, targets)
        content = json.dumps(selected, ensure_ascii=False, indent=2)
        doc = dict(catalog.record(source["id"], "extension", "manifest", "扩展清单", content),
                   binding=source["binding"], source=source["id"], origin=catalog.NAMES[source["agent"]])
        reply, jobs = groups.plan(home, db, group, projects, req, [doc])
        for row in reply["deliveries"]:
            # Compare only against the corresponding target. Secret settings stay in place.
            member = next(m for m in targets if m["id"] == row["target"])
            installed, _ = inventory(home, member)
            row["matches"] = sum(any(x["kind"] == s["kind"] and x["name"] == s["name"]
                                     and x["package"] == s["package"] and x["version"] == s["version"]
                                     and x["digest"] == s["digest"] for x in installed) for s in selected)
        reply["token"] = catalog.key(reply["token"], group["version"], reply["deliveries"])
        if op == "extensionPreview":
            return reply
        if req.get("token") != reply["token"]:
            raise ValueError("清单或目标已变化，请重新预览")
        db.executemany("""INSERT OR IGNORE INTO deliveries
            (operation,group_id,binding,object_id,revision,digest) VALUES(?,?,?,?,?,?)""",
            [params for row, _, _, params in jobs if row["status"] == "new"])
    reply["written"] = sum(groups.deliver(home, req, job) for job in jobs)
    return reply
