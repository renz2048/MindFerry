"""Inventory declarations inside a bound project or Antigravity's own config roots."""
from pathlib import Path

from .extension_scan import NAME, metadata, usable
from .bridge import redact
from .sources import fingerprint


def matches(path, patterns, *, relative=None):
    for pattern in patterns:
        if not isinstance(pattern, str):
            continue
        if "/" not in pattern:
            if pattern == path.name:
                return True
        elif relative is None:
            if path.as_posix().endswith(pattern):
                return True
        elif not pattern.startswith("/") and ".." not in pattern and pattern == relative:
            return True
    return False


def allowed(path, entry, relative=None):
    only, exclude = entry.get("include_only", []), entry.get("exclude", [])
    return (isinstance(only, list) and isinstance(exclude, list)
            and (not only or matches(path, only, relative=relative)) and not matches(path, exclude))


def declared(manifest, base, home, visited=()):
    # Do not let a checked-out project redirect the scanner to unrelated user data.
    if manifest in visited or len(visited) >= 8:
        return
    cfg = metadata(manifest, jsonc=True)
    for field in ("entries", "inherits"):
        entries = cfg.get(field)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            raw = entry.get("path") if isinstance(entry, dict) else None
            if not isinstance(raw, str) or not raw or "\x00" in raw:
                continue
            path = home / raw[2:] if raw.startswith("~/") else base / raw
            if ".." in path.parts or not path.is_relative_to(base) or not usable(path):
                continue
            if field == "inherits":
                if path.suffix != ".json" or path.name.lower() in ("config.json", "auth.json", "remote_plugin_sync_state.json"):
                    continue
                for child in declared(path, base, home, (*visited, manifest)):
                    if allowed(child, entry):
                        yield child
            elif path.is_dir():
                for child in path.iterdir():
                    if child.is_dir() and usable(child) and allowed(child, entry, child.name):
                        yield child


def scan(home, member, add, skill, servers):
    config = home / ".gemini/config"
    builtin = home / ".gemini/antigravity/builtin"
    locations = [(config, config, "用户"), (builtin, builtin, "内置")]
    for index, value in enumerate(member["roots"], 1):
        project = Path(value)
        for alias in (".agents", ".agent", "_agents", "_agent"):
            locations.append((project / alias, project, f"项目 {index} · {alias}"))

    def safe(value):
        return isinstance(value, str) and NAME.fullmatch(value) and redact(value) == value

    def children(folder):
        if usable(folder) and folder.is_dir():
            yield from (p for p in folder.iterdir() if usable(p) and p.is_dir())

    def roots(location, base, kind, scope):
        for folder in children(location / kind):
            yield folder, scope
        for folder in declared(location / (kind + ".json"), base, home):
            yield folder, scope + " · 声明 " + fingerprint(str(folder.parent))[:6]

    seen = set()
    for location, base, scope in locations:
        if not usable(location) or not location.is_dir():
            continue
        if location == config:
            servers(metadata(config / "mcp_config.json").get("mcpServers"), scope)
        for folder, origin in roots(location, base, "skills", scope):
            if (folder, "skill") in seen or not safe(folder.name):
                continue
            seen.add((folder, "skill"))
            skill(folder / "SKILL.md", origin, builtin=location == builtin)
        for folder, origin in roots(location, base, "plugins", scope):
            if (folder, "plugin") in seen or not safe(folder.name):
                continue
            manifest = next((p for p in (folder / "plugin.json", folder / ".antigravity-plugin/plugin.json",
                                         folder / ".gemini-plugin/plugin.json") if p.is_file() and usable(p)), None)
            if not manifest:
                continue
            seen.add((folder, "plugin"))
            info = metadata(manifest, jsonc=True)
            name, version = info.get("name"), info.get("version")
            package = folder.name
            version = version if safe(version) else ""
            add("plugin", name if safe(name) else package, origin, package, version)
            for sub in children(folder / "skills"):
                if safe(sub.name):
                    skill(sub / "SKILL.md", origin, package, version)
            servers(metadata(folder / "mcp_config.json").get("mcpServers"), origin, package, version)
