import argparse
import os
import sys
from pathlib import Path

from .bridge import Bridge, CLIENTS, OTHER, ERRORS, preview, stamp


def main(argv=None):
    parser = argparse.ArgumentParser(description="MindFerry · 在 ZCode 和 Codex 间接续同一项目")
    parser.add_argument("action", nargs="?", default="status",
                        choices=("status", "list", "read", "sync", "remember", "gui"))
    parser.add_argument("--project", default=Path.cwd(), help="项目根目录，默认当前目录")
    parser.add_argument("--to", choices=CLIENTS, help="接收端，自动读取另一端")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--thread", help="来源会话的完整 ID")
    selection.add_argument("--all", action="store_true", help="包括本项目全部可见会话")
    parser.add_argument("--full", action="store_true", help="显示完整正文和记忆")
    parser.add_argument("--text", help="要追加的共享记忆")
    parser.add_argument("--codex-home", default=os.getenv("CODEX_HOME") or None)
    parser.add_argument("--zcode-home", default=os.getenv("ZCODE_HOME") or None)
    parser.add_argument("--output", help="本地存储根目录，默认 ~/.mindferry")
    args = parser.parse_args(argv)
    if args.action == "read" and not args.to:
        parser.error("read 需要 --to codex 或 --to zcode")
    if args.thread and (not args.to or args.action not in ("read", "sync")):
        parser.error("--thread 需要 read 或 sync 并指定 --to")
    if (args.all or args.full) and args.action not in ("read", "sync"):
        parser.error("--all 和 --full 只能用于 read 或 sync")
    if args.action == "remember" and not (args.text or "").strip():
        parser.error("remember 需要 --text")
    bridge = Bridge(args.project, codex_home=args.codex_home, zcode_home=args.zcode_home,
                    output=args.output)
    if args.action == "gui":
        from .desktop import run
        run(bridge)
        return 0
    if args.action == "remember":
        before = bridge.shared()
        line = "- " + args.text.strip()
        if line not in before.splitlines():
            bridge.set_shared((before + "\n" + line).strip(), before)
        print(f"共享记忆已保存到 {bridge.memory}")
        return 0
    if args.action != "read":
        print(f"项目 {bridge.project}\n共享记忆 {len(bridge.shared())} 字")
    failed = False
    for target in ([args.to] if args.to else OTHER):
        origin = OTHER[target]
        try:
            source = bridge.read_source(origin)
            for warning in source.warnings:
                print(f"注意 · {warning}", file=sys.stderr)
            if args.action == "read":
                print(bridge.handoff(target, source, args.thread, args.full, args.all), end="")
                continue
            print(f"{CLIENTS[origin]} → {CLIENTS[target]}  "
                  f"{len(source.chats)} 条会话，{len(source.memories)} 条记忆记录")
            if args.action == "list":
                for c in source.chats:
                    print(f"  {stamp(c)}  {c.id}  {preview(c)}")
            elif args.action == "sync":
                if not bridge.roots[origin].is_dir():
                    raise ValueError("来源目录缺失，未更新快照")
                path, changed = bridge.sync(target, source, args.thread, args.full, args.all)
                print(f"  {'已更新' if changed else '无变化'}  {path}")
        except ERRORS as exc:
            print(f"{CLIENTS[origin]} 读取或同步失败，{exc}", file=sys.stderr)
            failed = True
    return int(failed)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ERRORS as error:
        print(f"MindFerry 出错，{error}", file=sys.stderr)
        sys.exit(1)
