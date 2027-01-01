"""Two independent Codex profiles exchange only user-chosen MindHub snapshots."""
from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3
import unittest

from mindferry import native, transfer
from mindferry.bridge import Bridge
from tests import test_transfer as fixture


class MindHub(unittest.TestCase):
    def setUp(self):
        fixture.NativeTests.setUp(self)
        self.hub = self.home / "另一个磁盘" / "MindHub"
        self.other = self.home / "电脑乙"
        self.dest = self.other / "work" / "新的目录"
        for original, schema in self.files.items():
            if original.parent == self.c:
                path = self.other / ".codex" / original.name
                path.parent.mkdir(parents=True, exist_ok=True)
                with closing(sqlite3.connect(path)) as db:
                    db.executescript(schema)
        self.source = "11223344-2222-4444-8888-001122334455"
        self.seed(self.home, self.project, self.source, "项目 A", "请继续", "完成\npassword=DO_NOT_COPY")
        self.memo("使用中文\napi_key=SECRET_VALUE")
        (self.project / "PRIVATE.txt").write_text("PRIVATE_FILES")
        (self.c / "auth.json").write_text("NO_ACCOUNT")
        folder = self.c / "memories_v2"
        folder.mkdir()
        (folder / "memory_summary.md").write_text("NO_GLOBAL")

    def seed(self, home, path, tid, name, question, answer):
        path.mkdir(parents=True, exist_ok=True)
        transfer.apply(Bridge(path, home=home), dict(target="codex", name=name, memory="", entries=[
            dict(id=tid, title="实现功能", messages=[["用户", question], ["助手", answer]])]))

    def memo(self, text):
        with closing(sqlite3.connect(self.c / "memories_1.sqlite")) as db, db:
            db.execute("INSERT OR REPLACE INTO stage1_outputs(thread_id,raw_memory,selected_for_phase2) VALUES(?,?,1)",
                       (self.source, text))

    def api(self, op, other=False, **args):
        return transfer.dispatch(dict(action="groups", op=op, **args), self.other if other else self.home)

    def enable(self, other=False):
        self.api("hubConfigure", other, directory=str(self.hub), enabled=True)
        return self.api("hubSave", other)

    def browse(self, other=True, folder=None):
        return self.api("hubList", other, directory=str(folder or self.hub))

    def preview(self, other=True, dest=None, folder=None, **options):
        record = next(p for p in self.browse(other, folder)["projects"] if not p["local"])
        req = dict(directory=str(folder or self.hub), snapshot=record["id"],
                   destination=str(dest or self.dest), **options)
        return req, self.api("hubPreview", other, **req)

    def restore(self, other=True, **options):
        args, view = self.preview(other, **options)
        return self.api("hubImport", other, token=view["token"], **args)

    def append(self, home, tid, path, answer):
        with transfer.database(home / ".codex/state_5.sqlite") as db:
            log = Path(db.execute("SELECT rollout_path FROM threads WHERE id=?", (tid,)).fetchone()[0])
        with log.open("ab") as file:
            file.write(native.codex_rollout(tid, path, native.now(), "openai", "0.177.4",
                [("用户", "下一步"), ("助手", answer)]).split(b"\n", 1)[1])

    def test_explicit_opt_in_only_and_disabled_preserves_directory(self):
        pref = self.api("hubSettings")
        self.assertFalse(pref["enabled"])
        self.assertEqual(Path(pref["directory"]), self.home / "MindHub")
        self.assertFalse(self.api("hubSave")["enabled"])
        self.assertFalse(Path(pref["directory"]).exists())
        self.running.return_value = True
        result = self.enable()
        self.assertEqual((result["written"], result["chats"], result["memories"]), (1, 1, 1))
        file, = self.hub.rglob("*.json")
        before = file.read_bytes()
        self.assertIn("请继续", before.decode())
        for secret in ("DO_NOT_COPY", "SECRET_VALUE", "PRIVATE_FILES", "NO_ACCOUNT", "NO_GLOBAL",
                       self.home.name, self.source, "PRIVATE.txt", "rollout_path"):
            self.assertNotIn(secret, before.decode())
        self.assertEqual(self.api("hubSave")["written"], 0)
        self.assertEqual(file.read_bytes(), before)
        self.assertFalse(self.api("hubConfigure", enabled=False, directory=str(self.hub))["enabled"])
        self.memo("变化")
        self.assertFalse(self.api("hubSave")["enabled"])
        self.assertEqual(file.read_bytes(), before)
        self.assertTrue(self.browse(False)["projects"][0]["local"])

    def test_extended_legacy_path_is_read_but_cannot_escape_sessions(self):
        from mindferry import catalog, conversation_store
        with closing(sqlite3.connect(self.c / "state_5.sqlite")) as db, db:
            log = db.execute("SELECT rollout_path FROM threads").fetchone()[0]
            db.execute("UPDATE threads SET rollout_path=?", ("\\\\?\\" + log,))
        saved = self.enable()
        self.assertEqual(saved["chats"], 1, saved)
        self.assertFalse(saved["warnings"])
        member, _ = next(catalog.entries_for(self.home, "codex"))
        self.assertEqual(conversation_store.read(self.home, member, self.source)[0], ("用户", "请继续"))
        self.assertEqual(len(conversation_store.seal(self.home, member, self.source)), 64)
        outside = self.home / Path(log).name
        shutil.copyfile(log, outside)
        with closing(sqlite3.connect(self.c / "state_5.sqlite")) as db, db:
            db.execute("UPDATE threads SET rollout_path=?", ("\\\\?\\" + str(outside),))
        with self.assertRaisesRegex(ValueError, "路径"):
            self.bridge.read_source("codex")

    def segmented_history(self, *, bad=False, detached=False):
        first = "12345678-aaaa-4444-8888-111122223333"
        active = "12345678-aaaa-4444-8888-444455556666"
        orphan = "12345678-aaaa-4444-8888-777788889999"
        folder = self.c / "sessions/2027/01/01"
        folder.mkdir(parents=True, exist_ok=True)
        for segment in (first, active, orphan):
            file = folder / f"rollout-2027-01-01T12-30-00-{self.source}_{segment}.jsonl"
            meta = dict(id=self.source, session_id=self.source, history_mode="paginated",
                        thread_source="user", cwd=str(self.other if bad and segment == first else self.project))
            if segment == active and not detached:
                meta["history_base"] = dict(thread_id=first, end_ordinal_exclusive=11, end_byte_offset=900)
            file.write_text(json.dumps(dict(type="session_meta", payload=meta)) + "\n" + " " * 1000)
            if segment == active:
                with closing(sqlite3.connect(self.c / "state_5.sqlite")) as db, db:
                    db.execute("UPDATE threads SET history_mode='paginated',rollout_path=?", ("\\\\?\\" + str(file),))
        with closing(sqlite3.connect(self.c / "thread_history_1.sqlite")) as db, db:
            db.executescript("""
                CREATE TABLE thread_turns(thread_id,turn_id,status,final_agent_item_id,rollout_ordinal,
                                          rollout_end_ordinal,rollout_end_byte_offset);
                CREATE TABLE thread_items(thread_id,turn_id,item_id,item_type,item_json,rollout_ordinal);
            """)
            for tid, start, answer in ((self.source, 1, "不应拼接旧根"), (first, 1, "保留前段"),
                                       (first, 11, "已撤回"), (orphan, 21, "其他分支"), (active, 12, "当前段")):
                db.execute("INSERT INTO thread_turns VALUES(?,?,'completed','a',?,?,?)",
                           (tid, start, start, start+8, start*100+600))
                for i, (key, msg) in enumerate((
                    ("u", dict(type="userMessage", content=[dict(type="text", text="问题")])),
                    ("progress", dict(type="agentMessage", text="进度", phase="commentary")),
                    ("a", dict(type="agentMessage", text=answer, phase="final_answer")))):
                    db.execute("INSERT INTO thread_items VALUES(?,?,?,?,?,?)",
                               (tid, start, key, msg["type"], json.dumps(msg), start+i+1))
        return first, active

    def test_segmented_session_uses_active_chain_and_keeps_only_retained_turns(self):
        self.segmented_history()
        result = self.enable()
        self.assertEqual(result["chats"], 1, result)
        expected = [["用户", "问题"], ["助手", "保留前段"], ["用户", "问题"], ["助手", "当前段"]]
        self.assertEqual(self.preview()[1]["rows"][0]["messages"], expected)
        self.assertEqual(self.bridge.read_source("codex").chats[0].messages, list(map(tuple, expected)))
        self.assertEqual(self.api("hubSave")["written"], 0)

    def test_segment_without_history_base_does_not_inherit_stale_root(self):
        self.segmented_history(detached=True)
        self.enable()
        self.assertEqual(self.preview()[1]["rows"][0]["messages"], [["用户", "问题"], ["助手", "当前段"]])

    def test_missing_projection_does_not_shorten_existing_snapshot(self):
        first, active = self.segmented_history()
        self.enable()
        path, = self.hub.glob("*.json")
        previous = path.read_bytes()
        with closing(sqlite3.connect(self.c / "thread_history_1.sqlite")) as db, db:
            db.execute("DELETE FROM thread_turns WHERE thread_id=?", (active,))
        saved = self.api("hubSave")
        self.assertTrue(saved["warnings"])
        self.assertEqual(path.read_bytes(), previous)

    def test_history_base_cannot_borrow_a_different_registered_thread(self):
        first, active = self.segmented_history()
        with closing(sqlite3.connect(self.c / "state_5.sqlite")) as db, db:
            db.execute("INSERT INTO threads(id,history_mode,thread_source,archived) VALUES(?,'paginated','user',1)",
                       (first,))
        result = self.enable()
        self.assertTrue(result["warnings"])
        self.assertEqual(result["chats"], 0)

    def test_compressed_parent_is_read_and_cyclic_reference_is_rejected(self):
        try:
            from compression import zstd
        except ImportError:
            import zstandard as zstd
        first, active = self.segmented_history()
        parent, = (self.c / "sessions").rglob("*_" + first + ".jsonl")
        compressed = parent.with_suffix(".jsonl.zst")
        with zstd.open(compressed, "wb") as file:
            file.write(parent.read_bytes())
        parent.unlink()
        self.assertEqual(self.enable()["turns"], 2)
        current, = (self.c / "sessions").rglob("*_" + active + ".jsonl")
        current.write_bytes(current.read_bytes().replace(first.encode(), active.encode()))
        self.assertTrue(self.api("hubSave")["warnings"])
        self.assertEqual(self.browse()["projects"][0]["turns"], 2)

    def test_segment_in_another_workspace_fails_closed_without_leaking_history(self):
        self.segmented_history(bad=True)
        saved = self.enable()
        self.assertEqual(saved["chats"], 0)
        self.assertTrue(saved["warnings"])
        # Independent memory with the correct thread ID remains exportable.
        self.assertEqual(saved["memories"], 1)
        self.assertNotIn("保留前段", str(self.preview()[1]))
        self.assertNotIn("当前段", str(self.preview()[1]))

    def test_memory_from_unassigned_thread_is_explained_without_exporting_it(self):
        with closing(sqlite3.connect(self.c / "memories_1.sqlite")) as db, db:
            db.execute("UPDATE stage1_outputs SET thread_id='loose'")
        saved = self.enable()
        self.assertEqual(saved["memories"], 0)
        self.assertEqual(saved["unmatchedMemories"], 1)
        self.assertNotIn("使用中文", str(self.preview()[1]))
        item, = self.browse()["projects"]
        self.assertEqual(item["agent"], "codex")
        self.assertEqual(item["turns"], 1)

    def test_other_machine_can_browse_without_enabling_and_restore_with_remapped_path(self):
        self.enable()
        mirror = self.other / "收到的目录"
        shutil.copytree(self.hub, mirror)
        listing = self.browse(folder=mirror)
        self.assertFalse(self.api("hubSettings", True)["enabled"])
        self.assertEqual(len(listing["projects"]), 1)
        self.assertNotIn("请继续", str(listing))
        req, preview = self.preview(folder=mirror)
        self.assertIn("请继续", str(preview))
        self.assertIn("使用中文", str(preview))
        self.assertFalse(self.dest.exists())
        self.running.return_value = True
        with self.assertRaisesRegex(ValueError, "退出"):
            self.api("hubImport", True, token=preview["token"], **req)
        self.assertFalse(self.dest.exists())
        self.running.return_value = False
        result = self.api("hubImport", True, token=preview["token"], **req)
        self.assertEqual(result["created"], 2)
        self.assertTrue(result["sidebarReady"])
        self.assertEqual(list(self.dest.iterdir()), [])
        state = Bridge(self.dest, home=self.other).read_source("codex")
        self.assertEqual(len(state.chats), 2)
        self.assertTrue(any(c.messages[0][1] == "请继续" for c in state.chats))
        self.assertIn("使用中文", str(state.memories))
        self.assertEqual(self.restore(folder=mirror)["created"], 0)
        self.assertEqual(self.browse(folder=mirror)["projects"][0]["destination"], str(self.dest))

    def test_new_turns_append_without_duplication_and_divergence_keeps_both(self):
        self.enable()
        self.restore()
        self.append(self.home, self.source, self.project, "A 的第二轮")
        self.assertEqual(self.api("hubSave")["written"], 1)
        result = self.restore()
        self.assertEqual((result["appended"], result["created"]), (1, 0))
        bridge = Bridge(self.dest, home=self.other)
        target = next(c for c in bridge.read_source("codex").chats if c.messages[0][1] == "请继续")
        self.assertEqual(len(target.messages), 4)
        self.append(self.other, target.id, self.dest, "乙继续")
        self.append(self.home, self.source, self.project, "甲继续")
        self.api("hubSave")
        before = self.preview()[1]
        self.assertEqual(before["branches"], 1)
        self.assertEqual(self.restore()["created"], 1)
        self.assertEqual(self.restore()["created"], 0)
        state = bridge.read_source("codex")
        self.assertEqual(len(state.chats), 3)
        self.assertIn("乙继续", str(state.chats))
        self.assertIn("甲继续", str(state.chats))

    def test_two_writers_do_not_overwrite_or_echo_imported_content(self):
        self.enable()
        self.restore()
        original, = self.hub.rglob("*.json")
        raw = original.read_bytes()
        self.enable(True)
        self.assertEqual(original.read_bytes(), raw)
        self.assertEqual(len(self.browse()["projects"]), 2)
        self.assertEqual(self.restore(False, dest=self.project)["created"], 0)
        self.assertEqual(len(self.bridge.read_source("codex").chats), 1)
        self.assertEqual(self.api("hubSave", True)["written"], 0)

    def test_stale_preview_and_partial_sync_are_not_imported(self):
        self.enable()
        req, plan = self.preview()
        self.memo("最新记忆")
        self.api("hubSave")
        with self.assertRaisesRegex(ValueError, "变化"):
            self.api("hubImport", True, token=plan["token"], **req)
        snap, = self.hub.rglob("*.json")
        snap.write_bytes(snap.read_bytes().replace("最新记忆".encode(), b"broken"))
        self.assertFalse(self.browse()["projects"])
        self.assertTrue(self.browse()["warnings"])
        with self.assertRaises(ValueError):
            self.api("hubImport", True, token=plan["token"], **req)
        self.assertFalse(self.dest.exists())

    def test_never_writes_client_project_or_hub_as_destination(self):
        for bad in (self.home, self.c / "MindHub", self.project / "MindHub", self.home / ".mindferry/hub"):
            with self.subTest(path=bad), self.assertRaises(ValueError):
                self.api("hubConfigure", enabled=True, directory=str(bad))
        self.enable()
        for bad in (self.hub, self.hub / "inner", self.other / ".codex", self.other, "relative"):
            with self.subTest(path=bad), self.assertRaises(ValueError):
                self.preview(dest=bad)
        with self.assertRaises(ValueError):
            self.api("hubPreview", True, directory=str(self.hub), snapshot="../bad", destination=str(self.dest))

    def test_v2_and_summary_memory_respect_project_membership_and_snapshot_choice(self):
        dbfile = self.c / "memories_v2_1.sqlite"
        shutil.copyfile(self.c / "memories_1.sqlite", dbfile)
        with closing(sqlite3.connect(dbfile)) as db, db:
            db.execute("UPDATE stage1_outputs SET raw_memory='新版记忆'")
            db.execute("INSERT INTO stage1_outputs(thread_id,raw_memory,selected_for_phase2) VALUES('unknown','无关记忆',1)")
        folder = self.c / "memories_v2/rollout_summaries"
        folder.mkdir()
        (folder / "yes.md").write_text("thread_id: "+self.source+"\n独立摘要", encoding="utf8")
        (folder / "no.md").write_text("thread_id: unknown\n其他摘要", encoding="utf8")
        self.enable()
        data = self.preview()[1]
        self.assertIn("新版记忆", str(data))
        self.assertIn("独立摘要", str(data))
        self.assertNotIn("无关记忆", str(data))
        self.assertNotIn("其他摘要", str(data))
        self.assertEqual(self.restore(memories=False)["created"], 1)
        state = Bridge(self.dest, home=self.other).read_source("codex")
        self.assertFalse(state.memories)
        self.assertNotIn("新版记忆", str(state.chats))

    def test_projectless_and_disabled_memory_sessions_never_leave_the_source(self):
        self.seed(self.home, self.project, "loose", "项目 A", "不要携带", "不应出现")
        self.seed(self.home, self.project, "disabled", "项目 A", "敏感话题", "不应出现")
        with closing(sqlite3.connect(self.c / "state_5.sqlite")) as db, db:
            db.execute("UPDATE threads SET memory_mode='disabled' WHERE id='disabled'")
        with closing(sqlite3.connect(self.c / ".codex-global-state.sqlite")) as db, db:
            db.execute("""INSERT INTO settings VALUES('global','projectless-thread-ids','["loose"]')""")
        self.enable()
        snapshot, = self.hub.rglob("*.json")
        self.assertNotIn("不应出现", snapshot.read_text(encoding="utf8"))
        self.assertEqual(self.browse()["projects"][0]["chats"], 1)

    def test_paginated_completed_history_only_and_existing_local_memory_survives(self):
        with closing(sqlite3.connect(self.c / "state_5.sqlite")) as db, db:
            db.execute("UPDATE threads SET history_mode='paginated'")
        with closing(sqlite3.connect(self.c / "thread_history_1.sqlite")) as db:
            db.executescript("""
                CREATE TABLE thread_turns(thread_id,turn_id,status,final_agent_item_id,rollout_ordinal);
                CREATE TABLE thread_items(thread_id,turn_id,item_id,item_type,item_json,rollout_ordinal);
            """)
            with db:
                for n, status in enumerate(("completed", "inProgress", "interrupted", "completed", "completed")):
                    db.execute("INSERT INTO thread_turns VALUES(?,?,?,?,?)",
                               (self.source, n, status, None if n == 3 else "a", n))
                    for i, (key, msg) in enumerate((
                        ("u", dict(type="userMessage", content=[dict(type="text", text=status)])),
                        ("tool", dict(type="commandExecution", text="TOOL_BODY")),
                        ("a", dict(type="agentMessage", text="最终答复", phase="final_answer")))):
                        if n == 3 and key != "u" or n == 4 and key == "u":
                            continue
                        db.execute("INSERT INTO thread_items VALUES(?,?,?,?,?,?)",
                                   (self.source, n, key, msg["type"], json.dumps(msg), i))
        self.seed(self.other, self.dest, "local", "原有本机项目", "本机问题", "本机回答")
        with closing(sqlite3.connect(self.other / ".codex/memories_1.sqlite")) as db, db:
            db.execute("INSERT INTO stage1_outputs(thread_id,raw_memory,selected_for_phase2) VALUES('local','原有记忆',1)")
        self.enable()
        reply = self.restore()
        self.assertEqual(reply["name"], "原有本机项目")
        read = Bridge(self.dest, home=self.other).read_source("codex")
        self.assertEqual(read.memories["local"], "原有记忆")
        self.assertIn("使用中文", str(read.memories))
        self.assertIn("completed", str(read.chats))
        restored, = [c for c in read.chats if c.messages[0][1] == "completed"]
        self.assertEqual(restored.messages, [("用户", "completed"), ("助手", "最终答复")])
        for excluded in ("TOOL_BODY", "inProgress", "interrupted"):
            self.assertNotIn(excluded, str(read.chats))

    def test_read_only_view_does_not_require_local_codex_or_import(self):
        self.enable()
        item, = self.browse()["projects"]
        (self.other / ".codex/state_5.sqlite").unlink()
        data = self.api("hubRead", True, directory=str(self.hub), snapshot=item["id"])
        self.assertIn("请继续", str(data))
        self.assertIn("使用中文", str(data))
        self.assertFalse((self.other / ".mindferry").exists())

    def test_interrupted_or_unreadable_thread_does_not_block_initial_save_of_other_threads(self):
        self.seed(self.home, self.project, "broken", "项目 A", "不要携带", "不应出现")
        with closing(sqlite3.connect(self.c / "state_5.sqlite")) as db, db:
            db.execute("UPDATE threads SET history_mode='future' WHERE id='broken'")
        saved = self.enable()
        self.assertEqual(saved["chats"], 1)
        self.assertTrue(saved["warnings"])
        self.assertIn("请继续", str(self.preview()[1]))
        self.assertNotIn("不要携带", str(self.preview()[1]))

    def test_only_selected_chats_are_restored_and_stale_selection_is_refused(self):
        self.seed(self.home, self.project, "other", "项目 A", "不同问题", "不导入")
        self.enable()
        view = self.preview()[1]
        chat = next(r for r in view["rows"] if r["messages"][0][1] == "请继续")
        with self.assertRaises(ValueError):
            self.preview(selection=["forged"])
        restored = self.restore(selection=[chat["key"]], memories=False)
        self.assertEqual(restored["created"], 1)
        chats = Bridge(self.dest, home=self.other).read_source("codex").chats
        self.assertEqual(len(chats), 1)
        self.assertNotIn("不同问题", str(chats))

    def test_memory_only_restores_to_initialized_v2_only_profile(self):
        (self.other / ".codex/memories_1.sqlite").rename(self.other / ".codex/memories_v2_1.sqlite")
        self.enable()
        restored = self.restore(chats=False)
        self.assertEqual(restored["created"], 1)
        with transfer.database(self.other / ".codex/memories_v2_1.sqlite") as db:
            self.assertIn("使用中文", db.execute("SELECT raw_memory FROM stage1_outputs").fetchone()[0])
        self.assertEqual(self.restore(chats=False)["created"], 0)

    def test_long_titles_can_be_opened_and_auto_save_keeps_updating_healthy_threads(self):
        self.seed(self.home, self.project, "broken", "项目 A", "第一条", "应该保留")
        with closing(sqlite3.connect(self.c / "state_5.sqlite")) as db, db:
            db.execute("UPDATE threads SET name=? WHERE id=?", ("x" * 159 + " next", self.source))
        self.enable()
        self.assertEqual(len(self.browse()["projects"]), 1)
        with closing(sqlite3.connect(self.c / "state_5.sqlite")) as db, db:
            db.execute("UPDATE threads SET history_mode='future' WHERE id='broken'")
        self.append(self.home, self.source, self.project, "健康会话的新回答")
        result = self.api("hubSave")
        self.assertEqual(result["written"], 1)
        view = str(self.preview()[1])
        self.assertIn("应该保留", view)
        self.assertIn("健康会话的新回答", view)

    def test_confirmation_detects_a_changed_directory_record_even_before_preview(self):
        self.enable()
        item, = self.browse()["projects"]
        req = dict(directory=str(self.hub), snapshot=item["id"])
        first = self.api("hubRead", True, **req)
        self.memo("更新后")
        self.api("hubSave")
        with self.assertRaisesRegex(ValueError, "变化"):
            self.api("hubPreview", True, revision=first["revision"], destination=str(self.dest), **req)
        self.assertFalse(self.dest.exists())

    def test_edited_memory_is_kept_as_local_content_and_never_resurrected_by_id(self):
        self.enable()
        self.restore(chats=False)
        local = Bridge(self.dest, home=self.other)
        chat, = local.read_source("codex").chats
        self.append(self.other, chat.id, self.dest, "在记忆上继续")
        self.enable(True)
        self.assertEqual(self.restore(False, dest=self.project)["created"], 1)
        self.assertIn("在记忆上继续", str(self.bridge.read_source("codex").chats))
        self.api("hubSave")
        self.assertEqual(self.restore()["created"], 1)
        self.assertEqual(self.restore()["created"], 0)
        self.assertEqual(str(local.read_source("codex").chats).count("在记忆上继续"), 1)
