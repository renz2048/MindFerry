"""ZCode's cached device projects. Never expose the raw host profile to the UI."""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from .native import dump
from .sources import fingerprint


class DeviceUnavailable(ValueError):
    """A device status message suitable for display in the desktop UI."""


def read_json(text, fallback):
    try:
        obj = json.loads(text or "")
        return obj if isinstance(obj, type(fallback)) else fallback
    except (ValueError, TypeError):
        return fallback


def command(args):
    return subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, timeout=6, check=True,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout


def running_distros():
    if sys.platform != "win32":
        return set()
    raw = command(["wsl.exe", "--list", "--running", "--quiet"])
    text = raw.decode("utf-16-le" if b"\0" in raw else "utf-8").lstrip("\ufeff")
    return {line.strip().casefold() for line in text.splitlines() if line.strip()}


def wsl_path(distro, path):
    if (not re.fullmatch(r"[\w][\w .-]*", distro) or ":" in path or "\\" in path
            or not path.startswith("/") or path.startswith("//") or ".." in PurePosixPath(path).parts
            or any(ord(ch) < 32 for ch in path)):
        return None
    for host in ("wsl.localhost", "wsl$"):
        unc = Path(f"\\\\{host}\\{distro}").joinpath(*PurePosixPath(path).parts[1:])
        if unc.is_dir():
            return str(unc)
    return None


def inspect_container(container):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", container):
        raise DeviceUnavailable("容器名无效")
    engine = os.environ.get("DOCKER_HOST")
    if not engine or os.environ.get("DOCKER_CONTEXT"):
        engine = command(["docker", "context", "inspect", "--format",
                          "{{.Endpoints.docker.Host}}"]).decode().strip()
    if not engine.startswith(("unix:///", "npipe:////./pipe/")):
        raise DeviceUnavailable("仅支持本机 Docker 引擎的绑定挂载。")
    template = "{{json .State.Running}}\n{{json .Mounts}}\n{{.Id}}"
    lines = command(["docker", "container", "inspect", "--format", template, container]).decode().splitlines()
    if len(lines) != 3 or lines[0] != "true" or not re.fullmatch("[0-9a-f]{64}", lines[2]):
        raise DeviceUnavailable("容器未运行")
    return lines[2], json.loads(lines[1]) or []


def bind_path(mounts, path):
    if os.name == "nt" and ":" in path:
        raise DeviceUnavailable("挂载目录不能转换为 Windows 路径。")
    remote = PurePosixPath(path)
    candidates = [(PurePosixPath(m["Destination"]), m) for m in mounts if m.get("Destination")
                  and remote.is_relative_to(m["Destination"])]
    if not candidates:
        raise DeviceUnavailable("项目未绑定挂载到本机，请先配置 Docker 目录挂载。")
    point, mount = max(candidates, key=lambda pair: len(pair[0].parts))
    if mount.get("Type") != "bind":
        raise DeviceUnavailable("该项目使用 Docker 内部卷，需改用本机目录绑定挂载。")
    source = mount.get("Source", "")
    if os.name == "nt":
        source = re.sub(r"^/(?:run/desktop/mnt/host|host_mnt)/([a-zA-Z])/", r"\1:/", source)
    local = Path(source)
    if not local.is_absolute() or str(local).startswith("\\\\"):
        raise DeviceUnavailable("挂载来源不是可用的本机目录。")
    folder = local.joinpath(*remote.relative_to(point).parts)
    if folder.is_dir() and folder.resolve().is_relative_to(local.resolve()):
        return str(folder.resolve())
    raise DeviceUnavailable("本机挂载目录不可访问，请检查目录和权限。")


def active_connections():
    """Only read established connections owned by ZCode and its SSH children."""
    try:
        import psutil
    except ImportError as exc:
        raise DeviceUnavailable("缺少 psutil 组件，无法验证服务器连接。请使用完整安装包。") from exc
    result = set()
    for proc in psutil.process_iter(["name"]):
        name = (proc.info["name"] or "").casefold().removesuffix(".exe")
        if not name.startswith("zcode") and name != "ssh":
            continue
        try:
            if name == "ssh" and not any(p.name().casefold().startswith("zcode") for p in proc.parents()):
                continue
            for conn in proc.net_connections(kind="tcp"):
                if conn.status == psutil.CONN_ESTABLISHED and conn.raddr:
                    result.add((conn.raddr.ip.removeprefix("::ffff:"), conn.raddr.port))
        except (psutil.Error, OSError):
            continue
    return result


def server_connected(target, cache=None):
    if cache is None:
        cache = {}
    if "connections" not in cache:
        cache["connections"] = active_connections()
    if "url" in target:
        url = urlsplit(target["url"])
        host, port = url.hostname, url.port or (443 if url.scheme in ("https", "wss") else 80)
    else:
        host, port = target.get("host"), int(target.get("port") or 22)
    if not host or not any(p == port for _, p in cache["connections"]):
        return False
    # Resolve only the configured device. Never initiate a new server connection.
    if (host, port) not in cache:
        cache[host, port] = any((addr[0], port) in cache["connections"]
                                for *_, addr in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
    return cache[host, port]


def ssh_details(target):
    alias = target.get("sshConfigAlias") or ""
    host = target.get("host") or ""
    user = target.get("username") or ""
    port = int(target.get("port") or 22)
    if not 1 <= port <= 65535 or not re.fullmatch(r"[\w][\w.-]*|[0-9a-fA-F:]+", host):
        raise DeviceUnavailable("SSH 地址无效")
    for field in (user, alias):
        if field and not re.fullmatch(r"[\w][\w.-]*", field):
            raise DeviceUnavailable("SSH 用户名或别名无效")
    return dict(alias=alias, hostname=(user + "@" if user else "") + host, port=port)


def cached_devices(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='remote_project_entries'").fetchone():
        return
    fields = {col[1] for col in db.execute("PRAGMA table_info(remote_project_entries)")}
    deleted = "AND coalesce(r.cached_deleted,0)=0" if "cached_deleted" in fields else ""
    for row in db.execute(f"""SELECT h.host_id,h.kind,h.target_json,h.last_connection_status,
                    r.entry_id,r.remote_project_id,r.cached_name,r.cached_roots_json,r.legacy_workspace_json
              FROM remote_project_entries r JOIN hosts h ON r.host_id=h.host_id
              WHERE h.host_id!='local' {deleted}
              ORDER BY h.host_id,r.cached_name,r.entry_id"""):
        legacy = read_json(row["legacy_workspace_json"], {})
        target = read_json(row["target_json"], {}) or legacy.get("target") or {}
        if not isinstance(target, dict):
            target = {}
        kind = target.get("kind", row["kind"])
        if kind not in ("ssh", "server", "wsl", "docker"):
            continue
        roots = read_json(row["cached_roots_json"], [])
        paths = [x.get("rootPath") if isinstance(x, dict) else x for x in roots]
        paths = [p for p in paths if isinstance(p, str) and p]
        if not paths:
            paths = [legacy.get("workspacePath") or target.get("workspacePath") or ""]
        status = row["last_connection_status"] or legacy.get("lastConnectionStatus")
        for path in dict.fromkeys(p for p in paths if isinstance(p, str)):
            yield row, kind, target, status, path


def projects(db, zroot, only=None):
    cache = {}
    try:
        settings = read_json((zroot / "v2/setting.json").read_text(encoding="utf-8-sig"), {})
    except OSError:
        settings = {}
    for row, kind, target, status, path in cached_devices(db):
        ident = fingerprint(dump([row["host_id"], row["entry_id"], path]))
        if only and ident != only:
            continue
        server = row["host_id"].removeprefix("remote:server:")
        profiles = [p for p in (settings.get("connectionProfiles") or []) if isinstance(p, dict)
                    and p.get("sourceServerId") == server and p.get("lifecycleState", "active") == "active"]
        info = next((s for s in (settings.get("sourceServers") or []) if isinstance(s, dict)
                     and s.get("sourceServerId") == server), {})
        label = row["cached_name"] or PurePosixPath(path).name or "未命名项目"
        item = dict(remoteId=ident, path=path, name=label, kind=kind, connected=False,
                    device=info.get("displayName") or kind.upper(), targetName=label,
                    mode="remote", reason="设备未连接，请在 ZCode 中连接后刷新。")
        if only:
            item["source"] = dict(host=row["host_id"], project=row["remote_project_id"],
                                  user=target.get("user") or info.get("osUser"))
        try:
            if kind == "wsl":
                item.update(device=target.get("distro") or "WSL", targetName="ZCode-wsl-" + label, mode="wsl")
            elif kind == "docker":
                item.update(device=target.get("container") or "Docker", targetName="ZCode-docker-" + label,
                            mode="bind")
            elif kind == "ssh":
                item["device"] = target.get("sshConfigAlias") or target.get("host") or item["device"]
            else:
                item["device"] = target.get("name") or urlsplit(target.get("url", "")).hostname or item["device"]
            if not path.startswith("/") or path.startswith("//") or ".." in PurePosixPath(path).parts \
                    or "\\" in path or any(ord(ch) < 32 for ch in path):
                raise DeviceUnavailable("远端项目目录无效，无法同步。")
            if (status and str(status).lower() not in {"connected", "online", "ready"}) \
                    or info.get("installState") == "uninstalled":
                raise DeviceUnavailable(item["reason"])
            if kind == "wsl":
                if "distros" not in cache:
                    cache["distros"] = running_distros()
                distro = target.get("distro", "")
                if distro.casefold() not in cache["distros"]:
                    raise DeviceUnavailable("WSL 发行版未运行或无法确定，请在 ZCode 中连接后刷新。")
                local = wsl_path(distro, path)
                if not local:
                    raise DeviceUnavailable("WSL 项目目录无法访问。")
                item["destination"] = local
            elif kind == "docker":
                name = target.get("container", "")
                key = ("docker", name)
                if key not in cache:
                    cache[key] = inspect_container(name)
                container, mounts = cache[key]
                item["containerRunning"] = True
                item["destination"] = bind_path(mounts, path)
                item["containerId"] = container
            else:
                # The service URL is not an SSH endpoint. Only use its hostname to match
                # an existing Codex connection, or reuse a linked SSH transport.
                ssh = next((p for p in profiles if p.get("transport") == "ssh"
                            and not p.get("lastConnectError")), {})
                if not server_connected(target, cache):
                    raise DeviceUnavailable(item["reason"])
                if kind == "ssh" or ssh:
                    endpoint = ssh_details(target if kind == "ssh" else ssh["target"])
                    item["device"] = endpoint["alias"] or endpoint["hostname"]
                else:
                    hostname = urlsplit(target.get("url", "")).hostname
                    if not hostname:
                        raise DeviceUnavailable("服务器缺少有效的地址。")
                    endpoint = dict(matchHost=hostname)
                item.update(endpoint=endpoint, destination=path)
            item.update(connected=True, reason="")
        except DeviceUnavailable as exc:
            item["reason"] = str(exc)
        except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, AttributeError):
            if kind == "docker":
                item["reason"] = "无法读取 Docker 容器，请检查本机 Docker 服务及容器状态。"
        yield item
