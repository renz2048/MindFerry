"""Send packaged code and literal JSON through stdin, without installing a remote agent."""
from __future__ import annotations

import json
import re
import subprocess
from importlib.resources import files

from .devices import ssh_details


def command(item):
    python = ["python3", "-I", "-B", "-X", "utf8", "-"]
    user = item["source"].get("user")
    if user and not re.fullmatch(r"[\w][\w.-]*", user):
        raise ValueError("设备用户名无效。")
    if item["mode"] == "wsl":
        if not re.fullmatch(r"[\w][\w .-]*", item["device"]):
            raise ValueError("WSL 发行版名称无效。")
        return ["wsl.exe", "-d", item["device"], *(["-u", user] if user else []), "--exec", *python]
    if item["mode"] == "bind":
        container = item["containerId"]
        if not re.fullmatch("[0-9a-f]{64}", container):
            raise ValueError("无法确认容器身份。")
        return ["docker", "exec", "-i", *(["--user", user] if user else []), container, *python]
    endpoint = item["endpoint"]
    address = endpoint.get("hostname") or ""
    username, _, host = address.rpartition("@")
    alias = endpoint.get("alias")
    ssh = ssh_details(dict(host=host or alias, username=username,
                           port=endpoint.get("port"), sshConfigAlias=alias))
    args = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
            "-o", "ConnectTimeout=8", "-o", "ClearAllForwardings=yes"]
    if not ssh["alias"]:
        args.extend(["-p", str(ssh["port"])])
    return [*args, "--", ssh["alias"] or ssh["hostname"], *python]


def worker_input(request):
    # A fixed module list works in the source tree, zipapp and PyInstaller.
    # The JSON payload is a string literal, never a command or Python source.
    root = files("mindferry")
    names = ["sources", "bridge", "native", "devices", "sidebar", "transfer", "device_worker"]
    if request["action"] == "extensions":
        names.append("extension_scan")
    modules = {name: root.joinpath(name + ".py").read_text(encoding="utf-8") for name in names}
    script = """import json,sys,types
pkg = types.ModuleType('mindferry')
pkg.__path__ = []
sys.modules['mindferry'] = pkg
for name, source in MODULES.items():
    full = 'mindferry.' + name
    mod = types.ModuleType(full)
    mod.__package__ = 'mindferry'
    setattr(pkg, name, mod)
    sys.modules[full] = mod
    exec(compile(source, full, 'exec'), mod.__dict__)
print(json.dumps(pkg.device_worker.respond(json.loads(REQUEST)), ensure_ascii=True))
"""
    return ("MODULES = " + ascii(modules) + "\nREQUEST = " + ascii(json.dumps(request)) +
            "\n" + script).encode("ascii")


def exchange(item, action, **params):
    if action in ("inventory", "extensions") and item["mode"] != "wsl":
        raise ValueError("仅支持 WSL 项目清单。")
    if action not in ("read", "inventory", "extensions") and item["mode"] != "remote":
        raise ValueError("只有 SSH 主机支持远端 Codex 操作。")
    request = dict(action=action, path=item["path"], source=item["source"], **params)
    try:
        proc = subprocess.run(command(item), input=worker_input(request), capture_output=True,
                              timeout={"write": 90, "inventory": 10}.get(action, 35), check=True,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        packet = json.loads(proc.stdout)
    except (subprocess.SubprocessError, OSError, json.JSONDecodeError, UnicodeError) as exc:
        message = "无法访问设备，请确认设备上有 Python 3.10+、SQLite 和 ZCode。"
        if item["mode"] == "remote":
            message += "请检查 SSH 主机指纹与免交互登录。"
        if action == "write":
            message += "远端写入状态未知，请刷新后再试。"
        raise ValueError(message) from exc
    if not isinstance(packet, dict) or not isinstance(packet.get("result"), dict):
        raise ValueError(str(packet.get("error", "设备响应格式不正确。"))[:240]
                         if isinstance(packet, dict) else "设备响应格式不正确。")
    return packet["result"]
