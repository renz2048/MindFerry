"""Codex app-server bridge for local WSL continuation. Never sends a prompt."""
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import uuid

from . import catalog, groups, native, sidebar, sources, transfer
from .bridge import Bridge
from .sources import canonical, database

HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def executable():
    name = "codex.exe" if os.name == "nt" else "codex"
    binary = shutil.which(name)
    if binary and Path(binary).is_absolute():
        return binary
    # Desktop's bundled CLI is not necessarily on Explorer's PATH.
    if os.name == "nt":
        shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        result = subprocess.run([str(shell), "-NoProfile", "-NonInteractive", "-Command",
            "(Get-AppxPackage -Name OpenAI.Codex | Select-Object -First 1).InstallLocation"],
            capture_output=True, timeout=12, creationflags=HIDDEN)
        folder = Path(result.stdout.decode("mbcs").strip())
        bundled = folder / "app/resources/codex.exe"
        if folder.is_absolute() and bundled.is_file():
            return str(bundled)
    raise ValueError("找不到 Codex 命令行程序，请检查桌面安装或选择退出后同步")


def environment(home):
    return dict(os.environ, CODEX_HOME=str(home / ".codex"))


def open_project(home, dest):
    subprocess.run([executable(), "app", str(dest)], cwd=home, env=environment(home),
                   check=True, timeout=20, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   creationflags=HIDDEN)


def open_thread(home, request):
    """Only allow deep links to a verified managed thread still in its bound project."""
    from . import conversation_store as store
    tid = request["tid"]
    if str(uuid.UUID(tid)) != tid:
        raise ValueError("会话编号无效")
    with groups.ledger(home) as db:
        group = groups.current(db, request)
        members = [m for m in group["members"] if m["agent"] == "codex" and db.execute(
            "SELECT 1 FROM native_links WHERE group_id=? AND binding=? AND tid=? AND managed=1",
            (group["id"], m["binding"], tid)).fetchone()]
    if len(members) != 1 or not store.read(home, members[0], tid):
        raise ValueError("无法核实会话与本机项目的关联")
    try:
        os.startfile("codex://threads/" + tid)
    except (OSError, AttributeError) as exc:
        raise ValueError("无法打开 Codex 链接，请在 Codex「最近」中按会话标题查找") from exc
    return dict(opened=True)


def backup(home, dest):
    root = home / ".codex"
    folder = Bridge(dest, home=home).folder / "backups" / f"{native.now()}-codex-{native.uid()[:8]}"
    if folder.resolve() != folder:
        raise ValueError("备份目录异常")
    index = root / transfer.INDEX["codex"]
    with closing(sqlite3.connect(index.as_uri() + "?mode=ro", uri=True, timeout=4)) as db:
        transfer.snapshot(db, {"main": index}, folder)
    return str(folder)


class Server:
    """One local stdio process per batch. Only the spawned child is closed."""
    def __init__(self, home):
        self.home = home
        self.root = home / ".codex"
        self.seq = 0

    def __enter__(self):
        self.proc = subprocess.Popen([executable(), "app-server"], cwd=self.home, env=environment(self.home),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=HIDDEN)
        try:
            hello = self.call("initialize", clientInfo=dict(name="mindferry", title="MindFerry", version="0.5.2"),
                              capabilities=dict(experimentalApi=True))
            if canonical(hello["codexHome"]) != canonical(self.root):
                raise ValueError("Codex 服务使用了其他数据目录，已停止")
            self.send(dict(method="initialized"))
        except BaseException:
            self.close()
            raise
        return self

    def close(self):
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            self.proc.kill()
            self.proc.wait(timeout=5)
        finally:
            self.proc.stdout.close()

    def __exit__(self, *args):
        self.close()

    def send(self, packet):
        self.proc.stdin.write((native.dump(packet) + "\n").encode())
        self.proc.stdin.flush()

    def call(self, method, **params):
        self.seq += 1
        timer = threading.Timer(60, self.proc.kill)
        timer.start()
        try:
            self.send(dict(method=method, id=self.seq, params=params))
            while line := self.proc.stdout.readline():
                packet = json.loads(line)
                if "method" in packet or packet.get("id") != self.seq:
                    continue
                if "error" in packet:
                    raise ValueError(f"本机 Codex 服务未完成 {method}，请检查版本或选择退出后同步")
                return packet["result"]
            raise ValueError("本机 Codex 服务中断，请重新核对后重试")
        finally:
            timer.cancel()

    def project(self, dest, name, create):
        with database(self.root / transfer.INDEX["codex"]) as db:
            pid = transfer.project_id(db, "codex", dest)
        if create:
            if pid:
                raise ValueError("本机项目已变化，请重新预览")
            project = self.call("project/create", name=name, roots=[dict(path=str(dest))],
                                idempotencyKey=catalog.key("mindferry", canonical(dest)))["project"]
            pid = project["id"]
        if not pid:
            raise ValueError("未找到本机项目，请重新预览")
        actual = self.call("project/read", projectId=pid)["project"]
        if actual["id"] != pid or [canonical(r["path"]) for r in actual["roots"]] != [canonical(dest)]:
            raise ValueError("Codex 服务中的项目目录与预览不一致")
        with database(self.root / transfer.INDEX["codex"]) as db:
            if transfer.project_id(db, "codex", dest) != pid:
                raise ValueError("新项目未能在本机索引中核实")
        self.dest, self.pid = dest, pid

    def fork(self, seed, rounds):
        with tempfile.TemporaryDirectory(prefix="mindferry-") as tmp:
            file = Path(tmp) / (seed + ".jsonl")
            file.write_bytes(native.codex_rollout(seed, self.dest, native.now(), "openai", "0.177.4",
                                                  [msg for turn in rounds for msg in turn]))
            thread = self.call("thread/fork", threadId=seed, path=str(file), cwd=str(self.dest),
                               runtimeWorkspaceRoots=[str(self.dest)], sandbox="read-only",
                               approvalPolicy="on-request", threadSource="user", excludeTurns=True)["thread"]
        if (thread.get("forkedFromId") != seed or canonical(thread["cwd"]) != canonical(self.dest)
                or thread.get("projectId") not in (None, self.pid)):
            raise ValueError("Codex 返回了不匹配的会话，已暂停")
        return str(uuid.UUID(thread["id"]))

    def assign(self, tid, title):
        self.call("thread/name/set", threadId=tid, name=title)
        self.call("thread/metadata/update", threadId=tid, projectId=self.pid)

    def verify(self, tid, rounds):
        rows = self.call("thread/list", includedThreadIds=[tid], projectId=self.pid,
                         currentAccountOnly=True)["data"]
        if (len(rows) != 1 or rows[0]["id"] != tid or rows[0].get("projectId") != self.pid
                or canonical(rows[0]["cwd"]) != canonical(self.dest)):
            raise ValueError("Codex 当前账号的项目列表尚未确认这条会话")
        cursor, visible = None, []
        while len(visible) < len(rounds):
            page = self.call("thread/turns/list", threadId=tid, itemsView="full",
                             sortDirection="asc", limit=30, cursor=cursor)
            for turn in page["data"]:
                if turn["status"] != "completed":
                    raise ValueError("Codex 回读的轮次尚未完成")
                visible.append([[r, t] for r, t in map(sources.codex_item, turn["items"]) if t])
                if len(visible) == len(rounds):
                    break
            cursor = page.get("nextCursor")
            if not cursor or not page["data"]:
                break
        if visible != rounds:
            raise ValueError("Codex 服务回读的可见问答与预览不一致")


def interrupted(home, dest, seed, rounds):
    """Recover a lost fork reply only by its unique persisted parent and approved text."""
    from . import sync_engine
    root = home / ".codex"
    found = []
    with database(root / transfer.INDEX["codex"]) as db:
        pid = transfer.project_id(db, "codex", dest)
        for row in db.execute("SELECT * FROM threads WHERE history_mode='legacy'"):
            if not row["cwd"] or canonical(row["cwd"]) != canonical(dest):
                continue
            file = Path(sources.normal_path(row["rollout_path"]))
            if not file.resolve().is_relative_to(root / "sessions") or not file.is_file():
                continue
            with file.open("rb") as stream:
                meta = json.loads(stream.readline())["payload"]
            if meta.get("forked_from_id") != seed:
                continue
            if (not pid or row["project_id"] not in (None, pid) or row["archived"]
                    or row["thread_source"] != "user" or row["agent_role"] or row["memory_mode"] != "enabled"
                    or sync_engine.turns(sources.legacy(root, row, canonical(dest))) != rounds):
                raise ValueError("上次创建的会话已变动，未覆盖")
            found.append(row["id"])
    if len(found) != 1:
        raise ValueError("上次在线写入结果不明确，已暂停以避免重复创建")
    with database(root / sidebar.DESKTOP) as db:
        load, _ = sidebar.settings(db, "main")
        if found[0] in load("projectless-thread-ids", list):
            raise ValueError("上次在线会话已移出项目，保留现状")
        sidebar.changes(db, root, dest, pid, "", found, 0, schema="main")
    return found[0]
