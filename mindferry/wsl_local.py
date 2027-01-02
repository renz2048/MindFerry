"""Resolve and materialize a local workspace for a verified ZCode WSL root."""
import hashlib
from importlib.resources import files as resources
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import tempfile
import threading

from . import catalog, groups, transfer, transport
from .sources import canonical, database, normal_path


def local_path(value):
    return Path(value).is_absolute() and not str(value).replace("/", "\\").startswith("\\\\")


def suggest(home, source):
    """Use the WSL home-relative layout. Other same-name paths are suggestions only."""
    root = PurePosixPath(source["roots"][0])
    parts = root.parts
    if parts[:2] == ("/", "home") and len(parts) > 3:
        default = home.joinpath(*parts[3:])
    elif parts[:2] == ("/", "root") and len(parts) > 2:
        default = home.joinpath(*parts[2:])
    elif (os.name == "nt" and parts[:2] == ("/", "mnt") and len(parts) > 3
          and re.fullmatch("[a-zA-Z]", parts[2])):
        default = Path(parts[2].upper() + ":/").joinpath(*parts[3:])
    else:
        default = home / "Projects" / root.name
    candidates, bound = {}, {}
    with groups.ledger(home) as db:
        for group in groups.groups(db):
            if not any(m["id"] == source["id"] for m in group["members"]):
                continue
            for m in group["members"]:
                if m["agent"] == "codex" and len(m["roots"]) == 1 and local_path(m["roots"][0]):
                    path = m["roots"][0]
                    bound[canonical(path)] = path
    with database(home / ".codex" / transfer.INDEX["codex"]) as db:
        for _, _, raw in transfer.registered(db, "codex"):
            path = normal_path(raw or "")
            if local_path(path) and Path(path).name.casefold() == root.name.casefold():
                candidates[canonical(path)] = path
    for base in (home / "GitHub", home / "Projects", home):
        path = base / root.name
        if path.is_dir() and path != Path(source["destination"]):
            candidates[canonical(path)] = str(path)
    exact = canonical(default)
    candidates.update(bound)
    exact_match = default.is_dir() or exact in candidates
    candidates.setdefault(exact, str(default))
    # Never silently select a same-name repository under an unrelated parent.
    options = bound or ({exact: str(default)} if exact_match else candidates)
    return dict(destination=next(iter(options.values())) if len(options) == 1 else "",
                choices=list(candidates.values()))


def valid_component(part):
    if (not part or part.endswith((" ", ".")) or re.search(r'[<>:"/\\|?*\x00-\x1f]', part)
            or re.fullmatch(r"(?i)(con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[0-9¹²³])",
                            part.partition(".")[0].rstrip())):
        raise ValueError(f"Windows 无法安全使用名称「{part}」，请更换路径或处理源文件")


def linked(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def destination(home, source, value):
    if not isinstance(value, str) or not local_path(value):
        raise ValueError("请填写本机磁盘上的绝对目录，不能使用网络或 WSL 路径")
    path = Path(value)
    for part in path.parts[1:]:
        valid_component(part)
    src = Path(source["destination"])
    if (not path.name or home.is_relative_to(path) or path.is_relative_to(src) or src.is_relative_to(path)
            or any(path.is_relative_to(home / p) for p in (".codex", ".mindferry", ".zcode", ".workbuddy", ".dsh", ".gemini"))):
        raise ValueError("请使用独立的本机项目目录，不能使用用户根目录、客户端数据目录或来源目录")
    if os.name == "nt":
        import ctypes
        if ctypes.windll.kernel32.GetDriveTypeW(path.anchor) not in (2, 3):
            raise ValueError("请选择本机磁盘上的项目目录")
    if path.resolve() != path:
        raise ValueError("本机目录包含链接或路径跳转，请指定实际位置")
    for part in [path, *path.parents]:
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if linked(info) or not stat.S_ISDIR(info.st_mode):
            raise ValueError("本机目录包含链接或同名文件，请重新选择")
    return path


def identity(path):
    info = path.lstat()
    if linked(info) or not stat.S_ISDIR(info.st_mode) or path.resolve() != path:
        raise ValueError("项目根目录已变化或包含链接")
    return [info.st_dev, info.st_ino]


def inventory(root):
    """Include dotfiles and empty directories. Never traverse reparse points or special files."""
    entries, skipped = [], []
    def visit(folder):
        seen = set()
        with os.scandir(folder) as listing:
            for item in sorted(listing, key=lambda e: e.name):
                path = Path(item.path)
                rel = path.relative_to(root)
                info = item.stat(follow_symlinks=False)
                if linked(info) or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
                    skipped.append(str(rel))
                    continue
                valid_component(item.name)
                if item.name.casefold() in seen:
                    raise ValueError(f"WSL 中存在 Windows 无法区分的同名路径「{rel}」")
                seen.add(item.name.casefold())
                directory = stat.S_ISDIR(info.st_mode)
                # Directory timestamps may lag behind NTFS enumeration. Membership is
                # already covered by the sorted relative paths of every child.
                entries.append((str(rel), directory, 0 if directory else info.st_size,
                                0 if directory else info.st_mtime_ns))
                if directory:
                    visit(path)
    visit(root)
    return entries, skipped


def validate_manifest(entries):
    seen = set()
    folders = {""}
    for rel, directory, size, modified, digest in entries:
        parts = rel.split("/")
        for part in parts:
            valid_component(part)
        if (rel.casefold() in seen or "/".join(parts[:-1]) not in folders or type(directory) is not bool
                or type(size) is not int or size < 0 or type(modified) is not int
                or (directory and (size or modified or digest))
                or (not directory and not re.fullmatch("[0-9a-f]{64}", digest))):
            raise ValueError("WSL 文件清单存在不兼容的路径、重名或无效记录")
        seen.add(rel.casefold())
        if directory:
            folders.add(rel)


def receive(reader, scratch, entries):
    validate_manifest(entries)
    for rel, directory, size, modified, digest in entries:
        path = scratch / rel
        if directory:
            path.mkdir()
            continue
        remaining = size
        actual = hashlib.sha256()
        with path.open("xb") as writer:
            while remaining:
                data = reader.read(min(remaining, 1024 * 1024))
                if not data:
                    raise ValueError("WSL 文件传输中断，未发布本机目录")
                actual.update(data)
                writer.write(data)
                remaining -= len(data)
        if actual.hexdigest() != digest or path.stat().st_size != size:
            raise ValueError("WSL 文件校验未通过，请重新预览")
        os.utime(path, ns=(modified, modified))
    if reader.read(1):
        raise ValueError("WSL 文件数量或大小已变化，请重新预览")


def stream_project(home, source, scratch=None, entries=None):
    current, machine = catalog.wsl_source(home, source["id"])
    if (current["destination"] != source["destination"] or machine["mode"] != "wsl"
            or machine["path"] != source["roots"][0]):
        raise ValueError("WSL 项目位置已变化，请重新核对")
    worker = resources("mindferry").joinpath("wsl_reader.py").read_text(encoding="utf-8")
    payload = (worker + "\nexport(" + ascii(machine["path"]) + ", " + str(scratch is not None) + ")\n").encode()
    with subprocess.Popen(transport.command(machine), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as child:
        timer = threading.Timer(1800, child.kill)
        timer.start()
        try:
            child.stdin.write(payload)
            child.stdin.close()
            if scratch is None:
                data = child.stdout.read()
            else:
                receive(child.stdout, scratch, entries)
            if child.wait():
                raise ValueError("读取 WSL 目录失败，请检查文件权限或重新预览")
        finally:
            timer.cancel()
            if child.poll() is None:
                child.kill()
    if scratch is None:
        records, skipped = json.loads(data)
        validate_manifest(records)
        return records, skipped


def inspect(home, source, value):
    root = Path(source["destination"])
    dest = destination(home, source, value)
    source_id = identity(root)
    if dest.is_dir():
        return dest, None, dict(count=0, size=0, skipped=[]), catalog.key(source_id, identity(dest))
    posix = PurePosixPath(source["roots"][0])
    if (len(posix.parts) < 2 or posix.parts[1] in ("dev", "proc", "sys")
            or (posix.parts[1] in ("mnt", "home") and len(posix.parts) <= 3)
            or str(posix) in {"/root", "/etc", "/var", "/usr", "/bin", "/tmp", "/opt", "/run"}):
        raise ValueError("请选择具体项目目录，不能复制整个系统、用户目录或挂载点")
    entries, skipped = stream_project(home, source) if catalog.wsl_unc(root) else inventory(root)
    files = dict(count=sum(not row[1] for row in entries),
                 size=sum(row[2] for row in entries if not row[1]), skipped=skipped)
    return dest, entries, files, catalog.key(source_id, entries, skipped)


def copy_project(home, source, dest, entries, files, expected):
    """Publish a complete tree once, with a same-volume, no-overwrite rename on Windows."""
    root = Path(source["destination"])
    dest.parent.mkdir(parents=True, exist_ok=True)
    destination(home, source, str(dest))
    if dest.exists():
        raise ValueError("本机目录已出现，未覆盖，请重新核对")
    if shutil.disk_usage(dest.parent).free < files["size"]:
        raise ValueError("目标磁盘空间不足，未复制项目")
    with tempfile.TemporaryDirectory(prefix=".mindferry-", dir=dest.parent) as tmp:
        scratch = Path(tmp) / "project"
        scratch.mkdir()
        if catalog.wsl_unc(root):
            stream_project(home, source, scratch, entries)
        else:
            copy_files(root, scratch, entries)
        if inspect(home, source, str(dest))[3] != expected or os.path.lexists(dest):
            raise ValueError("WSL 或本机目录已变化，请重新预览")
        scratch.rename(dest)


def copy_files(root, scratch, entries):
    for rel, directory, size, modified in entries:
        src, dst = root / rel, scratch / rel
        info = src.lstat()
        if linked(info) or src.resolve() != src or (not directory and info.st_mtime_ns != modified):
            raise ValueError("WSL 目录或文件已变化，请重新预览")
        if directory:
            if not stat.S_ISDIR(info.st_mode):
                raise ValueError("WSL 目录已变化，请重新预览")
            dst.mkdir()
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_size != size:
            raise ValueError("WSL 文件已变化，请重新预览")
        with src.open("rb") as reader, dst.open("xb") as writer:
            if not os.path.samestat(info, os.fstat(reader.fileno())):
                raise ValueError("WSL 文件位置已变化，请重新预览")
            shutil.copyfileobj(reader, writer)
        if dst.stat().st_size != size:
            raise ValueError("项目文件未完整复制，已取消")
        os.utime(dst, ns=(info.st_atime_ns, modified))
