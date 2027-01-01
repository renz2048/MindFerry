import contextlib
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mindferry.__main__ import main
from mindferry.bridge import Bridge, redact
from mindferry.sources import fingerprint


class Exchange(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.project = self.home / "演示 项目"
        self.project.mkdir()
        self.other = self.home / "other" / self.project.name
        self.other.mkdir(parents=True)
        self.bridge = Bridge(self.project, home=self.home)
        self.c = self.bridge.roots["codex"]
        self.z = self.bridge.roots["zcode"]
        self.state = self.create(self.c / "state_5.sqlite", """
            CREATE TABLE threads(id,cwd,updated_at,history_mode,rollout_path,archived,
                thread_source,agent_role,memory_mode);
        """)
        self.history = self.create(self.c / "thread_history_1.sqlite", """
            CREATE TABLE thread_turns(thread_id,turn_id,status,final_agent_item_id,rollout_ordinal);
            CREATE TABLE thread_items(thread_id,turn_id,item_id,item_type,item_json,rollout_ordinal);
        """)
        self.mem = self.create(self.c / "memories_1.sqlite", """
            CREATE TABLE stage1_outputs(thread_id,raw_memory,rollout_summary,selected_for_phase2);
        """)
        self.tasks = self.create(self.z / "v2/tasks-index.sqlite", """
            CREATE TABLE tasks(task_id,workspace_path,archived,deleted,cli_deleted);
        """)
        self.db = self.create(self.z / "cli/db/db.sqlite", """
            CREATE TABLE session(id,directory,parent_id,task_type,time_deleted,
                time_archived,time_updated,revert);
            CREATE TABLE message(id,session_id,sequence,data);
            CREATE TABLE part(message_id,session_id,sequence,data);
        """)
        self.codex_chat("cx", "Codex 正文")
        self.zcode_chat("zc", "ZCode 正文")
        self.folder = (self.z / "cli/memories/projects" /
                       ("demo-" + fingerprint(self.bridge.key)[:16]) / "memory")
        self.folder.mkdir(parents=True)
        (self.folder / "fact.md").write_text("项目使用中文", encoding="utf-8")
        with self.mem:
            self.mem.execute("INSERT INTO stage1_outputs VALUES ('cx','按模块测试','摘要',1)")

    def create(self, path, schema):
        path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        db.executescript(schema)
        return db

    def codex_chat(self, tid, answer, project=None, updated=20, status="completed"):
        with self.state:
            self.state.execute("INSERT INTO threads VALUES (?,?,?,'paginated','',0,'user',NULL,'enabled')",
                               (tid, str(project or self.project), updated))
        with self.history:
            self.history.execute("INSERT INTO thread_turns VALUES (?,1,?,3,0)", (tid, status))
            for i, item in enumerate([
                {"type": "userMessage", "content": [{"type": "text", "text": "请继续"}]},
                {"type": "commandExecution", "text": "工具输出"},
                {"type": "agentMessage", "text": "中间进度", "phase": "commentary"},
                {"type": "agentMessage", "text": answer, "phase": "final_answer"},
            ]):
                self.history.execute("INSERT INTO thread_items VALUES (?,1,?,?,?,?)",
                                     (tid, i, item["type"], json.dumps(item), i))

    def zcode_chat(self, tid, answer, project=None):
        cwd = str(project or self.project)
        with self.tasks:
            self.tasks.execute("INSERT INTO tasks VALUES (?,?,0,0,0)", (tid, cwd))
        with self.db:
            self.db.execute("INSERT INTO session VALUES (?,?,NULL,'interactive',NULL,NULL,5000,NULL)",
                            (tid, cwd))
            for i, (role, body) in enumerate([("user", "开始"), ("assistant", answer),
                                               ("assistant", "工具输出"), ("user", "隐藏内容")]):
                mid = tid + str(i)
                visibility = "hidden" if i == 3 else "visible"
                origin = "real_user" if role == "user" else "agent_runtime"
                data = {"role": role, "finish": "stop", "semantics": {
                    "origin": origin, "uiVisibility": visibility, "transcriptVisibility": visibility}}
                part = {"type": "tool" if i == 2 else "text", "text": body}
                self.db.execute("INSERT INTO message VALUES (?,?,?,?)", (mid, tid, i, json.dumps(data)))
                self.db.execute("INSERT INTO part VALUES (?,?,0,?)", (mid, tid, json.dumps(part)))

    def cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = main([*args, "--project", str(self.project), "--codex-home", str(self.c),
                         "--zcode-home", str(self.z), "--output", str(self.home / ".mindferry")])
        return code, out.getvalue()

    def test_both_directions_and_repeat(self):
        self.assertEqual(self.cli("sync")[0], 0)
        for target, answer, fact in [("codex", "ZCode 正文", "项目使用中文"),
                                     ("zcode", "Codex 正文", "按模块测试")]:
            path = self.bridge.folder / f"to-{target}.md"
            content = path.read_text(encoding="utf-8")
            self.assertIn(answer, content)
            self.assertIn(fact, content)
            self.assertEqual(self.cli("read", "--to", target), (0, content))
            for token in ("中间进度", "工具输出", "隐藏内容"):
                self.assertNotIn(token, content)
        self.assertEqual(self.cli("sync")[1].count("无变化"), 2)
        self.assertFalse(list(self.project.iterdir()))

    def test_path_and_state_isolation(self):
        self.codex_chat("other", "无关", self.other)
        self.codex_chat("failed", "失败", status="failed")
        self.codex_chat("private", "私密")
        self.codex_chat("archived", "归档")
        with self.state:
            self.state.execute("UPDATE threads SET memory_mode='disabled' WHERE id='private'")
            self.state.execute("UPDATE threads SET archived=1 WHERE id='archived'")
        self.zcode_chat("other", "无关", self.other)
        for tid in ("deleted", "archived", "child"):
            self.zcode_chat(tid, "排除")
        with self.tasks:
            self.tasks.execute("UPDATE tasks SET cli_deleted=1 WHERE task_id='deleted'")
            self.tasks.execute("UPDATE tasks SET archived=1 WHERE task_id='archived'")
        with self.db:
            self.db.execute("UPDATE session SET parent_id='zc' WHERE id='child'")
        self.assertEqual([c.id for c in self.bridge.read_source("codex").chats], ["cx"])
        self.assertEqual([c.id for c in self.bridge.read_source("zcode").chats], ["zc"])
        self.assertNotEqual(Bridge(self.other, home=self.home).folder, self.bridge.folder)

    def test_reverted_and_unsupported_branch(self):
        state = {"branchGeneration": 1, "branchCutAfterMessageID": "zc1", "keptMessageIDs": ["zc0"]}
        for generation in (1, 2):
            state["branchGeneration"] = generation
            with self.db:
                self.db.execute("UPDATE session SET revert=?", (json.dumps(state),))
            src = self.bridge.read_source("zcode")
            if generation == 1:
                self.assertEqual(src.chats[0].messages, [("用户", "开始")])
            else:
                self.assertEqual(len(src.chats), 0)
                self.assertTrue(src.warnings)

    def test_legacy_rollback(self):
        folder = self.c / "sessions"
        folder.mkdir()
        file = folder / "rollout-cx.jsonl"
        with self.state:
            self.state.execute("UPDATE threads SET history_mode='legacy',rollout_path=?", (str(file),))
        records = [{"type": "session_meta", "payload": {"id": "cx", "cwd": str(self.project)}}]
        for body in ("保留", "撤销"):
            item = {"type": "UserMessage", "content": [{"type": "text", "text": body}]}
            for event in ({"type": "task_started"}, {"type": "item_completed", "item": item},
                          {"type": "task_complete"}):
                records.append({"type": "event_msg", "payload": event})
        records.append({"type": "event_msg", "payload": {"type": "thread_rolled_back", "num_turns": 1}})
        file.write_text("".join(json.dumps(r) + "\n" for r in records) + '{"type"', encoding="utf-8")
        self.assertEqual(self.bridge.read_source("codex").chats[0].messages, [("用户", "保留")])

    def test_codex_fork_keeps_completed_visible_events_without_item_completed(self):
        folder = self.c / "sessions"
        folder.mkdir()
        file = folder / "rollout-cx.jsonl"
        with self.state:
            self.state.execute("UPDATE threads SET history_mode='legacy',rollout_path=?", (str(file),))
        records = [{"type": "session_meta", "payload": {"id": "cx", "cwd": str(self.project)}}]
        def emit(kind, **fields):
            records.append(dict(type="event_msg", payload=dict(type=kind, **fields)))
        emit("task_started")
        emit("user_message", message="甲")
        emit("user_message", message="乙")
        records.append(dict(type="response_item", payload=dict(type="message", role="user", text="不要读取")))
        emit("agent_message", message="中途消息")
        emit("agent_message", message="最终回答")
        emit("task_complete", last_agent_message="最终回答")
        emit("task_started")
        emit("user_message", message="被取消")
        emit("turn_aborted")
        emit("task_started")
        emit("user_message", message="未完成")
        file.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
        chat, = self.bridge.read_source("codex").chats
        self.assertEqual(chat.messages, [("用户", "甲"), ("用户", "乙"), ("助手","最终回答")])

    def test_memory_files_scoped_to_thread(self):
        folder = self.c / "memories_v2/rollout_summaries"
        folder.mkdir(parents=True)
        (folder / "other.md").write_text("thread_id: abc\n排除", encoding="utf-8")
        (folder / "ok.md").write_text("thread_id: cx\n保留", encoding="utf-8")
        with self.mem:
            self.mem.execute("DELETE FROM stage1_outputs")
        self.assertEqual(self.bridge.read_source("codex").memories, {"cx": "保留"})

    def test_redaction(self):
        for value in ("api_key = abc123", 'token": "abc123"', "密码：abc123", "Bearer abc123",
                      "https://user:abc123@example.com", "-----BEGIN PRIVATE KEY-----\nabc123"):
            self.assertNotIn("abc123", redact(value))
        with self.assertRaises(ValueError):
            self.bridge.set_shared("密码：abc123", "")

    def test_shared_updates_and_conflict(self):
        for _ in range(2):
            self.assertEqual(self.cli("remember", "--text", "先测试")[0], 0)
        for target in ("codex", "zcode"):
            self.assertEqual(self.cli("read", "--to", target)[1].count("先测试"), 1)
        with self.assertRaises(ValueError):
            self.bridge.set_shared("冲突", "")
        self.bridge.set_shared("", self.bridge.shared())
        self.assertEqual(self.bridge.shared(), "")

    def test_explicit_selection_and_limits(self):
        self.codex_chat("cx2", "前文" + "文" * 17000 + "结尾", updated=99)
        short = self.cli("read", "--to", "zcode")[1]
        self.assertIn("结尾", short)
        self.assertNotIn("前文", short)
        self.assertIn("前文", self.cli("read", "--to", "zcode", "--full")[1])
        self.assertIn("Codex 正文", self.cli("read", "--to", "zcode", "--thread", "cx")[1])
        self.assertNotEqual(self.cli("read", "--to", "zcode", "--thread", "bad")[0], 0)

    def test_failed_read_keeps_snapshot(self):
        self.cli("sync")
        path = self.bridge.folder / "to-zcode.md"
        old = path.read_bytes()
        with self.history:
            self.history.execute("DROP TABLE thread_items")
        self.assertEqual(self.cli("sync")[0], 1)
        self.assertEqual(old, path.read_bytes())

    def test_all_threads_and_pinned_preview(self):
        src = self.bridge.read_source("codex")
        original = self.bridge.handoff("zcode", src)
        path = self.bridge.pin("zcode", original)
        self.codex_chat("cx2", "最新会话", updated=40)
        self.assertEqual(self.cli("sync", "--all", "--full")[0], 0)
        current = (self.bridge.folder / "to-zcode.md").read_text(encoding="utf-8")
        self.assertLess(current.index("最新会话"), current.index("Codex 正文"))
        self.assertEqual(path.read_text(encoding="utf-8"), original)
        self.assertEqual(path, self.bridge.pin("zcode", original))

    def test_read_only_clients(self):
        files = [p for p in self.home.rglob("*") if p.is_file()]
        before = {p: p.read_bytes() for p in files}
        self.assertEqual(self.cli("sync")[0], 0)
        self.assertEqual(before, {p: p.read_bytes() for p in files})

    def test_desktop(self):
        try:
            import tkinter as tk
            from mindferry.desktop import Window
        except ImportError:
            self.skipTest("Tk not installed")
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("Display unavailable")
        root.withdraw()
        self.addCleanup(root.destroy)
        window = Window(root, self.bridge)
        root.update()
        self.assertIn("Codex 正文", window.body.get("1.0", "end"))
        window.target.set("codex")
        window.show()
        root.update()
        self.assertIn("ZCode 正文", window.body.get("1.0", "end"))
        with patch.object(root, "clipboard_clear"), patch.object(root, "clipboard_append") as copy:
            with patch("mindferry.desktop.messagebox.showerror", side_effect=AssertionError):
                window.copy()
                window.sync_both()
            self.assertIn("to-codex.md", copy.call_args.args[0])
            self.assertNotIn("ZCode 正文", copy.call_args.args[0])
