"""Read-only WSL worker, executed via python3 -I with a fixed script and literal arguments."""
import hashlib
import json
import os
import stat
import sys
from pathlib import Path


def export(path, stream):
    root = Path(path)
    if not root.is_absolute() or root.resolve(strict=True) != root:
        raise ValueError("项目根目录包含链接")
    rows, skipped = [], []
    # Directory descriptors pin each level, including when a source changes during the copy.
    def visit(fd, prefix):
        for name in sorted(os.listdir(fd)):
            rel = prefix + name
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                try:
                    if not os.path.samestat(info, os.fstat(child)):
                        raise ValueError("源目录已变化")
                    if not stream:
                        rows.append([rel, True, 0, 0, ""])
                    visit(child, rel + "/")
                finally:
                    os.close(child)
            elif stat.S_ISREG(info.st_mode):
                digest = hashlib.sha256()
                file = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
                with os.fdopen(file, "rb") as reader:
                    if not os.path.samestat(info, os.fstat(file)):
                        raise ValueError("源文件已变化")
                    while data := reader.read(1024 * 1024):
                        if stream:
                            sys.stdout.buffer.write(data)
                        else:
                            digest.update(data)
                    after = os.fstat(file)
                    if (after.st_size, after.st_mtime_ns) != (info.st_size, info.st_mtime_ns):
                        raise ValueError("源文件已变化")
                if not stream:
                    rows.append([rel, False, info.st_size, info.st_mtime_ns, digest.hexdigest()])
            else:
                skipped.append(rel)

    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        visit(fd, "")
    finally:
        os.close(fd)
    if not stream:
        print(json.dumps([rows, skipped], ensure_ascii=True))
