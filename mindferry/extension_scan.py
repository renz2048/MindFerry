"""Read-only extension declarations, also used on the WSL side."""
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

from .native import dump
from .sources import fingerprint
from .bridge import redact

SKILLS = {"codex": ".agents/skills", "zcode": ".zcode/skills", "antigravity": ".agents/skills",
          "dsh": ".dsh/skills", "workbuddy": ".codebuddy/skills"}
PLUGINS = {"codex": ".codex/plugins/cache", "zcode": ".zcode/cli/plugins/cache",
           "workbuddy": ".workbuddy/plugins/cache"}
NAME = re.compile(r"^[\w@][\w.@/-]{0,119}$")


def usable(path):
    return path.resolve() == path and not path.is_symlink()


def metadata(path, *, jsonc=False):
    if not path.is_file() or not usable(path) or path.stat().st_size > 2000000:
        return {}
    try:
        data = path.read_text(encoding="utf-8-sig")
        if path.suffix == ".toml":
            import tomllib
            result = tomllib.loads(data)
        else:
            if jsonc:
                # Preserve quoted strings, including URLs and escaped quotes.
                quoted = r'"(?:\\.|[^"\\])*"'
                data = re.sub(quoted + r'|//[^\n]*|/\*.*?\*/',
                              lambda m: m[0] if m[0].startswith('"') else " ", data, flags=re.S)
                data = re.sub('(' + quoted + r')|,(?=\s*[\]}])', r'\1', data)
            result = json.loads(data)
        return result if isinstance(result, dict) else {}
    except (OSError, ValueError):
        return {}


def dsh_servers(path):
    """Read literal MCP rows only. Cordis scripts and YAML tags are never evaluated."""
    if not path.is_file() or not usable(path) or path.stat().st_size > 2000000:
        return
    text = path.read_text(encoding="utf-8-sig")
    for row in re.split(r"(?m)^\s*-\s+(?=id:|name:)", text):
        if not re.search(r'''(?m)^\s*name:\s*['"]?@deepseek-ai/dsh-mcp-(?:client|manager/server)['"]?\s*$''', row):
            continue
        name = re.search(r'''(?m)^\s*serverName:\s*['"]?([\w-]{1,32})['"]?\s*$''', row)
        mode = re.search(r'''(?m)^\s*transport:\s*['"]?(stdio|streamable-http)['"]?\s*$''', row)
        if name:
            yield name[1], mode[1] if mode else "unknown"


def inventory(home, member):
    agent = member["agent"]
    items, files = {}, {}

    def add(kind, name, scope, package="", version="", digest="", **extra):
        if not isinstance(name, str) or not NAME.fullmatch(name) or redact(name) != name:
            return
        ident = fingerprint(dump([kind, scope, package, name]))
        items[ident] = dict(id=ident, kind=kind, name=name, scope=scope, package=package,
                            version=version, digest=digest, installable=False, **extra)
        return items[ident]

    def servers(obj, scope, package="", version=""):
        if not isinstance(obj, dict):
            return
        for name, cfg in obj.items():
            if isinstance(cfg, dict):
                remote = cfg.get("url") or (agent == "antigravity" and cfg.get("serverUrl"))
                transport = "stdio" if cfg.get("command") else "http" if remote else "unknown"
                spec = add("mcp", name, scope, package, version, transport=transport)
                if (not spec or package or agent not in ("codex","zcode") or transport != "http"
                        or set(cfg) - {"type","url","enabled"} or cfg.get("type","http") != "http"
                        or not re.fullmatch(r"[\w-]{1,32}", name)):
                    continue
                url = cfg["url"]
                if (not isinstance(url, str) or not re.fullmatch(r"https://[A-Za-z0-9.-]+(?::\d+)?(?:/mcp)?/?", url)
                        or not urlsplit(url).hostname or redact(url) != url):
                    continue
                spec["installable"] = True
                spec["digest"] = fingerprint(url)
                files[spec["id"]] = (None, url.encode())

    def skill(file, scope, package="", version="", *, builtin=False):
        if not usable(file) or not file.is_file() or file.stat().st_size > 512000:
            return
        data = file.read_bytes()
        name = file.parent.name
        try:
            text = data.decode("utf-8-sig").replace("\r\n", "\n")
        except UnicodeError:
            text = ""
        if agent == "antigravity" and text.startswith("---\n"):
            header = text.split("\n---", 1)[0]
            declared = re.search(r'''(?m)^name:[ \t]*['"]?([\w.-]+)['"]?[ \t]*$''', header)
            if declared and declared[1] != name:
                scope += " · " + name
                name = declared[1]
        item = add("skill", name, scope, package, version, hashlib.sha256(data).hexdigest())
        if not item or package or builtin or name != file.parent.name or len(list(file.parent.iterdir())) != 1:
            return
        if (text.strip() and redact(text) == text.strip()
                and re.fullmatch(r"[\w-]{1,64}", name)
                and not re.search(r"(?im)^\s*(hooks|scripts|allowed-tools|tools|permissions|mcp)\s*:", text)):
            item["installable"] = True
            files[item["id"]] = (file, data)

    def scan_skills(folder, scope, package="", version=""):
        if folder.is_dir() and usable(folder):
            for file in folder.glob("*/SKILL.md"):
                skill(file, scope, package, version)

    if agent == "antigravity":
        from . import antigravity_extensions
        antigravity_extensions.scan(home, member, add, skill, servers)
        return sorted(items.values(), key=lambda x: (x["kind"], x["name"], x["id"])), files

    for index, location in enumerate([home] + [Path(p) for p in member["roots"]]):
        scope = "用户" if index == 0 else f"项目 {index}"
        if not location.is_dir() or not usable(location):
            continue
        scan_skills(location / SKILLS[agent], scope)
        if agent in ("dsh", "zcode"):
            scan_skills(location / ".agents/skills", scope+" · 通用")
        if agent == "workbuddy" and not index:
            scan_skills(location / ".workbuddy/skills", "用户 · WorkBuddy")
        if agent == "codex":
            config = metadata(location / ".codex/config.toml")
            servers(config.get("mcp_servers"), scope)
        if agent == "zcode":
            primary = metadata(location / (".zcode/config.json" if index else ".zcode/cli/config.json"))
            for cfg in [primary, metadata(location / "zcode.json") if index else {}]:
                mcp = cfg.get("mcp", {})
                if isinstance(mcp, dict):
                    servers(mcp.get("servers"), scope)
            servers(metadata(location / ".agents/mcp.json").get("mcpServers"), scope+" · 兼容")
        if agent == "workbuddy":
            servers(metadata(location / (".codebuddy/mcp.json" if index else ".workbuddy/mcp.json"))
                    .get("mcpServers"), scope)
    if agent in PLUGINS:
        cache = home / PLUGINS[agent]
        if usable(cache) and cache.is_dir():
            for folder in cache.glob("*/*/*"):
                if not folder.is_dir() or not usable(folder):
                    continue
                market, name, version = folder.relative_to(cache).parts
                if not all(NAME.fullmatch(v) and redact(v) == v for v in (market, name, version)):
                    continue
                package = name + "@" + market
                scope = "包缓存 · " + version
                add("plugin", name, scope, package, version)
                scan_skills(folder / "skills", scope, package, version)
                for path in [folder / ".mcp.json", *folder.glob(".*-plugin/plugin.json")]:
                    servers(metadata(path).get("mcpServers"), scope, package, version)
    if agent == "dsh":
        for folder in [home / ".dsh", home / ".dsh/profiles/desktop"]:
            for name, mode in dsh_servers(folder / "cordis.patch.yml"):
                add("mcp", name, "DSH · " + folder.name, transport=mode)
        config = metadata(home / ".dsh/profiles/desktop/package.json")
        bundles = config.get("dsh", {}).get("profile", {}).get("bundles", [])
        for pos, name in enumerate(bundles):
            if isinstance(name, str):
                version = str(config.get("dependencies", {}).get(name, ""))
                add("bundle", name, "Desktop Profile", name, version if NAME.fullmatch(version) else "", order=pos)
    if agent == "workbuddy" and member.get("team") and re.fullmatch(r"[\w-]+", member["team"]):
        path = home / ".workbuddy/project-resources" / member["team"] / "mcp.json"
        servers(metadata(path).get("mcpServers"), "协作项目")
    return sorted(items.values(), key=lambda x: (x["kind"], x["name"], x["id"])), files
