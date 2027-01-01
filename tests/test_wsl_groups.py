"""Run the WSL worker against a separate temporary profile and real target stores."""
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from contextlib import closing
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from mindferry import transfer
from mindferry.bridge import Bridge
from tests import test_device_content as fixture


class WslGroups(unittest.TestCase):
    def setUp(self):
        if self._testMethodName.startswith("test_running_codex_import"):
            # Windows may keep an empty profile directory open after app-server exits.
            temp = tempfile.TemporaryDirectory
            with patch.object(tempfile, "TemporaryDirectory", side_effect=lambda: temp(ignore_cleanup_errors=True)):
                fixture.DeviceContent.setUp(self)
        else:
            fixture.DeviceContent.setUp(self)
    add = fixture.DeviceContent.add
    execute = fixture.DeviceContent.execute
    sidebar = fixture.DeviceContent.sidebar

    def call(self, op, **kw):
        return transfer.dispatch(dict(action="groups", op=op, **kw), self.home)

    def sources(self):
        return [p for p in self.call("list")["projects"] if p.get("wsl")]

    def init_local(self):
        self.ws = self.home / ".dsh/storages/workspace.json"
        self.ws.parent.mkdir(parents=True)
        self.ws.write_text(json.dumps(dict(unit=dict(name="workspace", version=3),
            **{"global": dict(workspaceIds=[], initialized=True)},
            tables=dict(workspaces={}, environments={}))))
        self.work = self.home / ".workbuddy/workbuddy.db"
        self.work.parent.mkdir()
        with closing(sqlite3.connect(self.work)) as db:
            db.executescript("""CREATE TABLE workspaces(path TEXT PRIMARY KEY,last_opened_at INTEGER NOT NULL);
                CREATE TABLE sessions(id,cwd,project_id,user_id,deleted_at,is_background_automation);""")

    def preview(self):
        item, = self.sources()
        return self.call("wslPreview", source=item["id"])

    def confirm(self, plan, *agents):
        return self.call("wslConfirm", source=plan["source"],
                         targets={r["agent"]: r["token"] for r in plan["targets"] if r["agent"] in agents})

    def local_preview(self, destination=None):
        with closing(sqlite3.connect(self.source / "v2/tasks-index.sqlite")) as db, db:
            db.execute("UPDATE tasks SET provider='glm',task_status='completed' WHERE task_id='ok'")
        plan = self.preview()
        return self.call("wslContext", source=plan["source"], destination=destination or plan["local"]["destination"])

    def resume(self, plan, **changes):
        req = dict(source=plan["source"], destination=plan["destination"], token=plan["token"],
                   selections=[dict(id=c["id"], revision=c["revision"]) for c in plan["items"]])
        return self.call("wslContinue", **(req | changes))

    def test_wait_can_cancel_before_copy_and_reopens_only_after_verified(self):
        plan = self.local_preview()
        self.running.return_value = True
        self.assertTrue(self.call("wslStatus")["running"])
        self.assertEqual(self.resume(plan, mode="wait"), {"waiting": True})
        self.assertFalse(Path(plan["destination"]).exists())
        self.assertFalse(self.call("list")["groups"])
        self.running.return_value = False
        self.assertFalse(self.call("wslStatus")["running"])
        with patch("mindferry.codex_app.open_project") as launch:
            result = self.resume(plan, mode="wait")
            self.assertTrue(result["opened"])
            launch.assert_called_once_with(self.home, Path(plan["destination"]))
        self.assertTrue(result["sidebarReady"])
        self.assertEqual(result["written"], 1)

    def test_only_selected_revisions_block_wait_and_unknown_modes_fail_closed(self):
        with closing(sqlite3.connect(self.source / "v2/tasks-index.sqlite")) as db, db:
            db.execute("UPDATE tasks SET provider='glm',task_status='completed' WHERE task_id='second'")
        plan = self.local_preview()
        with self.assertRaises(ValueError):
            self.resume(plan, mode="force")
        selected = next(c for c in plan["items"] if c["nativeId"] == "ok")
        with closing(sqlite3.connect(self.source / "cli/db/db.sqlite")) as db, db:
            db.execute("UPDATE part SET data=? WHERE message_id='second2'", (json.dumps(dict(type="text",text="edited")),))
        with self.assertRaises(ValueError):
            self.resume(plan)
        with patch("mindferry.codex_app.open_project", side_effect=OSError):
            result = self.resume(plan, selections=[selected], mode="wait")
        self.assertEqual(result["written"], 1)
        self.assertFalse(result["opened"])
        self.assertTrue(result["openError"])
        self.assertEqual(len(self.sidebar()["thread-project-assignments"]), 1)

    def test_retry_repairs_missing_desktop_link_but_never_claims_projectless_thread(self):
        result = self.resume(self.local_preview())
        tid = result["targets"][0]["tid"]
        with closing(sqlite3.connect(self.c / ".codex-global-state.sqlite")) as db, db:
            db.execute("UPDATE settings SET value='{}' WHERE key='thread-project-assignments'")
        retry = self.resume(self.local_preview())
        self.assertTrue(retry["sidebarReady"])
        self.assertEqual(retry["written"], 0)
        self.assertIn(tid, self.sidebar()["thread-project-assignments"])
        with closing(sqlite3.connect(self.c / ".codex-global-state.sqlite")) as db, db:
            db.execute("INSERT OR REPLACE INTO settings VALUES ('global','projectless-thread-ids',?)", (json.dumps([tid]),))
        with patch("mindferry.codex_app.open_project") as launch:
            blocked = self.resume(self.local_preview(), mode="wait")
        launch.assert_not_called()
        self.assertEqual(blocked["targets"][0]["state"], "blocked")
        self.assertEqual(self.sidebar()["projectless-thread-ids"], [tid])

    def test_interrupted_question_preserves_completed_prefix_only(self):
        with closing(sqlite3.connect(self.source / "cli/db/db.sqlite")) as db, db:
            db.execute("INSERT INTO message(id,session_id,sequence,data) SELECT 'q',session_id,3,data FROM message WHERE id='ok0'")
            db.execute("INSERT INTO part(message_id,session_id,sequence,data) VALUES('q','ok',0,?)",
                       (json.dumps(dict(type="text",text="draft question")),))
        view = self.local_preview()
        self.assertEqual(len(view["items"]), 1)
        self.assertTrue(view["warnings"])
        self.assertNotIn("draft question", str(view))
        self.assertEqual(self.resume(view)["written"], 1)

    @unittest.skipUnless(os.environ.get("MINDFERRY_TEST_CODEX") and shutil.which("codex"), "需要隔离的 Codex 服务测试")
    def test_running_codex_import_recovery_then_offline_sidebar_completion(self):
        from mindferry import codex_app
        # Replace the fixture's minimal app-server schema using an empty, temporary CODEX_HOME.
        (self.c / "state_5.sqlite").unlink()
        (self.c / "memories_1.sqlite").unlink()
        with codex_app.Server(self.home) as server:
            server.call("project/list")
        with closing(sqlite3.connect(self.source / "v2/tasks-index.sqlite")) as db, db:
            db.execute("UPDATE tasks SET provider='glm',task_status='completed' WHERE task_id='second'")
        self.running.return_value = True
        view = self.local_preview()
        self.assertTrue(view["running"])
        original = codex_app.Server.call
        lost = []
        def drop_reply(server, method, **params):
            res = original(server, method, **params)
            if method == "thread/fork" and not lost:
                lost.append(res["thread"]["id"])
                raise ValueError("模拟返回前中断")
            return res
        with patch.object(codex_app.Server, "call", drop_reply):
            partial = self.resume(view, mode="live")
        self.assertEqual(partial["written"], 1, partial)
        again = self.resume(self.local_preview(), mode="live")
        self.assertFalse(again["sidebarReady"])
        self.assertFalse(self.sidebar()["local-projects"])
        self.assertEqual(again["written"], 0, again)
        ids = {r["tid"] for r in again["targets"] if r["state"] == "verified"}
        self.assertEqual(len(ids), 2, again)
        self.assertTrue(set(lost) <= ids)
        with closing(sqlite3.connect(self.c / "state_5.sqlite")) as db:
            pid, = db.execute("SELECT id FROM projects").fetchone()
            self.assertEqual(set(db.execute("SELECT id,project_id FROM threads")), {(tid, pid) for tid in ids})
        self.assertEqual(len(self.call("list")["groups"]), 1)
        self.running.return_value = False
        with patch.object(codex_app, "open_project") as launch:
            final = self.resume(self.local_preview(), mode="wait")
        launch.assert_called_once()
        self.assertTrue(final["sidebarReady"])
        self.assertEqual(final["written"], 0)
        self.assertEqual(set(self.sidebar()["thread-project-assignments"]), ids)
        with patch.object(os, "startfile", create=True) as start:
            self.call("openCodexThread", group=again["group"], tid=lost[0])
            start.assert_called_once_with("codex://threads/" + lost[0])
            with self.assertRaises(ValueError):
                self.call("openCodexThread", group=again["group"], tid="bad-id")
        self.running.return_value = True
        with closing(sqlite3.connect(self.source / "cli/db/db.sqlite")) as db, db:
            db.execute("UPDATE part SET data=? WHERE message_id='ok2'", (json.dumps(dict(type="text",text="edited")),))
        conflict = self.resume(self.local_preview(), mode="live")
        change, = conflict["review"]["conflicts"]
        args = dict(conflict["request"], resolutions={change["key"]: "fork"})
        before = self.call("nativePreview", **args)
        after = self.call("nativeConfirm", **args, token=before["token"])
        self.assertEqual(after["written"], 1, after)
        self.assertFalse(after["sidebarReady"])
        self.assertEqual(self.resume(self.local_preview(), mode="live")["written"], 0)
        with closing(sqlite3.connect(self.source / "cli/db/db.sqlite")) as db, db:
            for i in (0, 2):
                db.execute("INSERT INTO message(id,session_id,sequence,data) SELECT ?,session_id,?,data FROM message WHERE id=?",
                           ("tail"+str(i), 3+i, "second"+str(i)))
                db.execute("INSERT INTO part(message_id,session_id,sequence,data) VALUES(?,'second',0,?)",
                           ("tail"+str(i), json.dumps(dict(type="text",text="extra"+str(i)))))
        paused = self.resume(self.local_preview(), mode="live")
        self.assertEqual({r["state"] for r in paused["targets"]}, {"verified", "waiting"}, paused)
        self.assertEqual(paused["written"], 0)
        self.running.return_value = False
        with patch.object(codex_app, "open_project") as launch:
            resumed = self.resume(self.local_preview(), mode="wait")
        launch.assert_called_once()
        self.assertEqual(resumed["written"], 1, resumed)
        self.assertEqual(len(self.sidebar()["thread-project-assignments"]), 3)

    def test_same_name_old_wsl_registration_is_preserved_and_distinguished(self):
        self.confirm(self.preview(), "codex")
        old, = self.sidebar()["project-order"]
        view = self.local_preview()
        self.assertEqual(view["name"], "演示 · 本机")
        result = self.resume(view)
        self.assertEqual(result["written"], 1, result)
        local = self.sidebar()["local-projects"]
        self.assertEqual(local[old]["rootPaths"], [str(self.project)])
        self.assertEqual(len(local), 2)
        self.assertEqual({p["name"] for p in local.values()}, {"演示", "演示 · 本机"})
        self.assertEqual(self.resume(self.local_preview())["written"], 0)

    def test_multiple_visible_replies_are_available_and_keep_one_final_answer_per_turn(self):
        with closing(sqlite3.connect(self.source / "cli/db/db.sqlite")) as db, db:
            for index, role, text in [(3, 2, "补充说明"), (4, 0, "再问"), (5, 2, "第二轮回答")]:
                db.execute("INSERT INTO message(id,session_id,sequence,data) SELECT ?,session_id,?,data FROM message WHERE id=?",
                           ("part"+str(index), index, "ok"+str(role)))
                db.execute("INSERT INTO part(message_id,session_id,sequence,data) VALUES(?,'ok',0,?)",
                           ("part"+str(index), json.dumps(dict(type="text",text=text))))
        plan = self.local_preview()
        self.assertEqual(len(plan["items"]), 1, plan["warnings"])
        self.assertEqual(plan["items"][0]["turns"], 2)
        self.assertEqual(plan["items"][0]["joinedReplies"], 1)
        result = self.resume(plan)
        self.assertEqual(result["written"], 1, result)
        chat, = Bridge(result["destination"], home=self.home).read_source("codex").chats
        self.assertEqual(chat.messages, [("用户", "问题 ok"), ("助手","回答 ok\npassword=[已遮盖]\n\n补充说明"),
                                         ("用户", "再问"), ("助手", "第二轮回答")])
        self.assertEqual(self.resume(self.local_preview())["written"], 0)
        group, = self.call("list")["groups"]
        src, dst = group["members"]
        row, = self.call("inspect", group=group["id"], source=src["id"])["items"]
        self.assertEqual(len(row["messages"]), 5)
        preview = self.call("nativePreview", group=group["id"], version=group["version"],
                            targets=[dst["id"]], selections=[dict(source=src["id"], id=row["id"], revision=row["revision"])])
        self.assertEqual(preview["targets"][0]["state"], "verified")

    def test_wsl_stream_validates_windows_names_paths_and_contents(self):
        from mindferry import wsl_local
        import hashlib
        entries = [[".git", True, 0, 0, ""], [".git/HEAD", False, 3, 10**18, hashlib.sha256(b"abc").hexdigest()]]
        for invalid in ["..", "../outside", "CON.txt", "C:/windows", "/dev", "a\\b", "a//b", ".git/../file"]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                wsl_local.validate_manifest([[invalid, True, 0, 0, ""]])
        with self.assertRaises(ValueError):
            wsl_local.validate_manifest(entries + [[".Git", True, 0, 0, ""]])
        wsl_local.validate_manifest(entries)
        for data in [b"ab", b"abd", b"abcX"]:
            with tempfile.TemporaryDirectory() as tmp, self.assertRaises(ValueError):
                wsl_local.receive(BytesIO(data), Path(tmp), entries)
        wsl_local.receive(BytesIO(b"abc"), self.project, entries)
        self.assertEqual((self.project / ".git/HEAD").read_bytes(), b"abc")

    def test_wait_rechecks_source_after_confirmation_and_preserves_live_target(self):
        plan = self.local_preview()
        self.running.return_value = True
        self.assertTrue(self.resume(plan, mode="wait")["waiting"])
        with closing(sqlite3.connect(self.source / "cli/db/db.sqlite")) as db, db:
            db.execute("UPDATE part SET data=? WHERE message_id='ok2'", (json.dumps(dict(type="text",text="new")),))
        self.running.return_value = False
        with patch("mindferry.codex_app.open_project") as launch, self.assertRaisesRegex(ValueError, "会话"):
            self.resume(plan, mode="wait")
        launch.assert_not_called()
        self.assertFalse(Path(plan["destination"]).exists())

    def test_extended_windows_unc_and_regular_wsl_roots_identify_the_same_location(self):
        from mindferry.sources import canonical
        unc = r"\\wsl.localhost\Ubuntu\home\user\demo"
        self.assertEqual(canonical(unc), canonical(r"\\?\UNC\wsl.localhost\Ubuntu\home\user\demo"))
        self.assertNotEqual(canonical(unc), canonical(r"C:\Users\user\demo"))

    def test_copy_register_and_continue_on_local_codex_with_incremental_retry(self):
        (self.project / ".git").mkdir()
        (self.project / ".git/HEAD").write_bytes(b"ref: refs/heads/main")
        (self.project / "docs").mkdir()
        (self.project / "docs/介绍.md").write_bytes(b"first")
        plan = self.local_preview()
        dest = Path(plan["destination"])
        self.assertEqual(dest, self.home / "Projects" / "O'Brien & 中文")
        self.assertEqual(plan["files"]["count"], 2)
        self.assertEqual(plan["state"], "new")
        self.assertEqual([c["nativeId"] for c in plan["items"]], ["ok"])
        self.assertNotIn("NEVER_COPY", str(plan))
        self.assertFalse(dest.exists())
        self.assertFalse(self.sidebar()["project-order"])
        self.assertFalse(self.call("list")["groups"])
        result = self.resume(plan)
        self.assertEqual(result["written"], 1)
        self.assertTrue(result["copied"])
        self.assertTrue(Path(result["backup"]).is_dir())
        self.assertEqual((dest / "docs/介绍.md").read_bytes(), b"first")
        self.assertEqual((dest / ".git/HEAD").read_bytes(), b"ref: refs/heads/main")
        pid, = self.sidebar()["project-order"]
        self.assertEqual(self.sidebar()["local-projects"][pid]["rootPaths"], [str(dest)])
        tid, = self.sidebar()["thread-project-assignments"]
        self.assertEqual(self.sidebar()["thread-project-assignments"][tid]["projectId"], pid)
        bridge = Bridge(dest, home=self.home)
        chat, = bridge.read_source("codex").chats
        self.assertIn("回答 ok", str(chat.messages))
        self.assertNotIn("NEVER_COPY", str(chat.messages))
        self.assertFalse(self.bridge.read_source("codex").chats)
        (dest / "docs/介绍.md").write_bytes(b"local")
        again = self.local_preview()
        self.assertEqual(again["state"], "exists")
        self.assertFalse(again["copy"])
        self.assertEqual(self.resume(again)["written"], 0)
        with closing(sqlite3.connect(self.source / "cli/db/db.sqlite")) as db, db:
            for i in (0,2):
                db.execute("INSERT INTO message(id,session_id,sequence,data) SELECT ?,session_id,?,data FROM message WHERE id=?",
                           ("extra"+str(i), i+3, "ok"+str(i)))
                db.execute("INSERT INTO part(message_id,session_id,sequence,data) VALUES(?,'ok',0,?)",
                           ("extra"+str(i),json.dumps(dict(type="text",text="new"+str(i)))))
        more = self.resume(self.local_preview())
        self.assertEqual(more["written"], 1)
        self.assertEqual(more["targets"][0]["added"], 1)
        self.assertEqual(more["group"], result["group"])
        self.assertEqual(len(self.call("list")["groups"]), 1)
        self.assertEqual(self.sidebar()["project-order"], [pid])
        self.assertEqual(list(self.sidebar()["thread-project-assignments"]), [tid])
        self.assertIn("new2", str(bridge.read_source("codex").chats))
        self.assertEqual((dest / "docs/介绍.md").read_bytes(), b"local")
        self.assertEqual((self.project / "docs/介绍.md").read_bytes(), b"first")

    def test_existing_folder_without_codex_project_and_existing_project_are_both_reused(self):
        dest = self.home / "alternate" / "renamed"
        dest.mkdir(parents=True)
        (dest / "readme").write_bytes(b"local")
        (self.project / "new.txt").write_bytes(b"WSL")
        before = self.local_preview(str(dest))
        self.assertFalse(before["copy"])
        self.assertEqual(before["state"], "new")
        first = self.resume(before)
        self.assertEqual(first["written"], 1)
        self.assertFalse((dest / "new.txt").exists())
        self.assertEqual((dest / "readme").read_bytes(), b"local")
        self.assertEqual(self.preview()["local"]["destination"], str(dest))
        self.assertEqual(self.local_preview()["state"], "exists")

    def test_already_registered_project_gets_the_conversation(self):
        dest = self.home / "Projects" / "O'Brien & 中文"
        dest.mkdir(parents=True)
        transfer.apply(Bridge(dest, home=self.home), dict(target="codex", name="原名", entries=[], memory=""))
        original = self.sidebar()["project-order"]
        plan = self.local_preview()
        self.assertEqual(plan["state"], "exists")
        self.assertEqual(self.resume(plan)["written"], 1)
        self.assertEqual(self.sidebar()["project-order"], original)
        self.assertEqual(self.sidebar()["local-projects"][original[0]]["name"], "原名")

    def test_legacy_import_entry_resolves_same_wsl_source_without_opening_history(self):
        item, = self.sources()
        listing = transfer.dispatch(dict(action="projects", origin="zcode"), self.home)
        self.assertEqual(listing[0]["continueId"], item["id"])
        self.assertNotIn("NEVER_COPY", str(listing))

    def test_continue_reads_conversations_only_and_identifies_latest_by_time(self):
        from mindferry import transport
        with patch.object(transport, "exchange", wraps=transport.exchange) as transport_calls:
            view = self.local_preview()
            self.assertTrue(view["items"][0].get("stamp"))
            self.resume(view)
            reads = [c for c in transport_calls.call_args_list if c.args[1] == "read"]
            self.assertTrue(reads and all(c.kwargs.get("chats_only") for c in reads))

    def test_local_candidate_with_a_different_parent_requires_an_explicit_choice(self):
        from mindferry import wsl_local
        source, = self.sources()
        source["roots"] = ["/home/dev/work/research"]
        other = self.home / "GitHub/research"
        other.mkdir(parents=True)
        view = wsl_local.suggest(self.home, source)
        self.assertEqual(view["destination"], "")
        self.assertCountEqual(view["choices"], [str(other), str(self.home/"work/research")])

    def test_project_only_must_be_explicit_and_does_not_create_a_thread(self):
        plan = self.local_preview()
        with self.assertRaises(ValueError):
            self.resume(plan, selections=[])
        with self.assertRaises(ValueError):
            self.resume(plan, projectOnly=True)
        self.assertFalse(self.sidebar()["project-order"])
        result = self.resume(plan, projectOnly=True, selections=[])
        self.assertTrue(result["copied"])
        self.assertIsNone(result["group"])
        self.assertEqual(len(self.sidebar()["project-order"]), 1)
        self.assertFalse(self.sidebar()["thread-project-assignments"])

    def test_snapshot_with_edited_history_requires_a_branch_decision(self):
        first = self.resume(self.local_preview())
        self.assertEqual(first["written"], 1)
        with closing(sqlite3.connect(self.source / "cli/db/db.sqlite")) as db, db:
            db.execute("UPDATE part SET data=? WHERE message_id='ok2'", (json.dumps(dict(type="text",text="edited")),))
        reply = self.resume(self.local_preview())
        self.assertEqual(reply["written"], 0)
        self.assertEqual(len(self.sidebar()["thread-project-assignments"]), 1)
        conflict, = reply["review"]["conflicts"]
        args = dict(reply["request"], resolutions={conflict["key"]: "fork"})
        preview = self.call("nativePreview", **args)
        self.assertEqual(self.call("nativeConfirm", **args, token=preview["token"])["written"], 1)
        self.assertEqual(len(self.sidebar()["thread-project-assignments"]), 2)
        self.assertEqual(self.resume(self.local_preview())["written"], 0)

    def test_preexisting_group_is_reused_and_paused_direction_is_respected(self):
        first = self.resume(self.local_preview())
        group, = self.call("list")["groups"]
        self.assertEqual(group["id"], first["group"])
        group["members"][0]["role"] = "paused"
        self.call("save", group=group["id"], name=group["name"], version=group["version"], members=group["members"])
        with self.assertRaisesRegex(ValueError, "暂停"):
            self.local_preview()
        self.assertEqual(len(self.call("list")["groups"]), 1)

    def test_known_project_id_and_new_destination_are_checked_independently(self):
        dest = self.home / "Projects" / "O'Brien & 中文"
        dest.mkdir(parents=True)
        transfer.apply(Bridge(dest, home=self.home), dict(target="codex", name="原名", entries=[], memory=""))
        dest.rmdir()
        (self.project / "restore").write_bytes(b"project files")
        plan = self.local_preview()
        self.assertEqual(plan["state"], "exists")
        self.assertTrue(plan["copy"])
        self.assertEqual(self.resume(plan)["written"], 1)
        self.assertEqual((dest / "restore").read_bytes(), b"project files")
        self.assertEqual(len(self.sidebar()["project-order"]), 1)

    def test_stale_approval_never_copies_or_writes_project(self):
        plan = self.local_preview()
        dest = Path(plan["destination"])
        with self.assertRaises(ValueError):
            self.resume(plan, destination=str(self.home / "other"))
        with self.assertRaises(ValueError):
            self.resume(plan, selections=[dict(id="bad", revision="bad")])
        self.running.return_value = True
        with self.assertRaisesRegex(ValueError, "退出"):
            self.resume(plan)
        self.running.return_value = False
        (self.project / "new").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.resume(plan)
        self.assertFalse(dest.exists())
        plan = self.local_preview()
        dest.mkdir(parents=True)
        with self.assertRaises(ValueError):
            self.resume(plan)
        self.assertFalse(list(dest.iterdir()))
        plan = self.local_preview()
        with closing(sqlite3.connect(self.source / "cli/db/db.sqlite")) as db, db:
            db.execute("UPDATE part SET data=? WHERE message_id='ok2'", (json.dumps(dict(type="text",text="modified")),))
        with self.assertRaises(ValueError):
            self.resume(plan)
        self.assertFalse(self.sidebar()["project-order"])
        self.assertFalse(self.call("list")["groups"])

    def test_local_mapping_respects_home_subtree_and_ambiguous_candidates(self):
        from mindferry import wsl_local
        source = self.sources()[0]
        source["roots"] = ["/home/dev/srdcloud/example"]
        self.assertEqual(wsl_local.suggest(self.home, source)["destination"], str(self.home/"srdcloud/example"))
        for parent in ("first", "second"):
            dest = self.home / parent / "example"
            dest.mkdir(parents=True)
            transfer.apply(Bridge(dest, home=self.home), dict(target="codex", name="renamed", entries=[], memory=""))
        self.assertEqual(wsl_local.suggest(self.home, source)["destination"], "")
        (self.home/"srdcloud/example").mkdir(parents=True)
        self.assertEqual(wsl_local.suggest(self.home, source)["destination"], str(self.home/"srdcloud/example"))

    def test_local_path_guards_and_failed_copy_leave_no_partial_project(self):
        src, = self.sources()
        for bad in ("relative", str(self.home), str(self.project), str(self.project / "recursive"),
                    str(self.c / "projects"), str(self.home / "bad:name"), str(self.home / "NUL")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.call("wslContext", source=src["id"], destination=bad)
        (self.project / "a").write_bytes(b"data")
        plan = self.local_preview()
        with patch("mindferry.wsl_local.shutil.copyfileobj", side_effect=OSError("disk full")):
            with self.assertRaises((ValueError, OSError)):
                self.resume(plan)
        self.assertFalse(Path(plan["destination"]).exists())
        self.assertFalse(self.sidebar()["project-order"])
        self.assertFalse(self.call("list")["groups"])

    def test_dedupe_live_cache_and_show_local_only_root_without_opening_history(self):
        with closing(sqlite3.connect(self.source / "v2/tasks-index.sqlite")) as db, db:
            db.execute("INSERT INTO projects(project_id,host_id,name) VALUES('more','local','仅 WSL')")
            db.execute("INSERT INTO project_roots VALUES('more','/opt/repo',0,1)")
        (self.source / "cli/db/db.sqlite").unlink()
        items = self.sources()
        self.assertCountEqual([i["name"] for i in items], ["演示", "仅 WSL"])
        self.assertEqual(len({p["id"] for p in items}), 2)
        self.assertTrue(all(p["connected"] and p["agent"] == "zcode" for p in items))
        self.assertNotIn("target_json", str(items))
        self.assertNotIn("NEVER_COPY", str(items))
        self.assertEqual([i["id"] for i in items], [i["id"] for i in self.sources()])

    def test_offline_is_listed_and_cannot_register_or_fall_back(self):
        online, = self.sources()
        with patch.object(transfer.devices, "running_distros", return_value=set()):
            offline, = self.sources()
            self.assertFalse(offline["connected"])
            self.assertEqual(online["id"], offline["id"])
            with self.assertRaises(ValueError):
                self.call("wslPreview", source=online["id"])

    def test_single_import_also_lists_uncached_source_and_routes_to_real_project(self):
        with closing(sqlite3.connect(self.source / "v2/tasks-index.sqlite")) as db, db:
            db.execute("INSERT INTO projects(project_id,host_id,name) VALUES('extra','local','额外来源')")
            db.execute("INSERT INTO project_roots VALUES('extra','/opt/only',0,1)")
        projects = transfer.dispatch(dict(action="projects", origin="zcode"), self.home)
        self.assertCountEqual([p["name"] for p in projects], ["额外来源", "演示"])
        extra = next(p for p in projects if p["name"] == "额外来源")
        self.assertNotIn("source", extra)
        info = transfer.dispatch(dict(action="inspect", origin="zcode", path=extra["path"],
                                      remoteId=extra["remoteId"], content=True), self.home)
        self.assertFalse(info["warnings"])
        self.assertFalse(info["chats"])
        self.assertEqual(info["destination"], str(self.project))

    def test_project_only_registration_is_additive_and_idempotent(self):
        self.init_local()
        marker = self.project / "keep.txt"
        marker.write_text("unchanged")
        plan = self.preview()
        self.assertEqual(plan["destination"], str(self.project))
        self.assertEqual({r["agent"]: r["state"] for r in plan["targets"]},
                         dict(codex="new", dsh="new", workbuddy="new"))
        self.assertFalse(self.sidebar()["project-order"])
        result = self.confirm(plan, "codex", "dsh", "workbuddy")
        self.assertEqual([r["state"] for r in result["results"]], ["registered"] * 3)
        for r in result["results"]:
            self.assertTrue(Path(r["backup"]).is_dir())
        self.assertEqual(len(self.sidebar()["project-order"]), 1)
        data = json.loads(self.ws.read_bytes())
        wid, = data["global"]["workspaceIds"]
        workspace = data["tables"]["workspaces"][wid]
        self.assertEqual(workspace["sessionIds"], [])
        env = data["tables"]["environments"][workspace["defaultEnvironmentId"]]
        self.assertEqual(env["resources"], [dict(kind="dir", path=str(self.project))])
        with closing(sqlite3.connect(self.work)) as db:
            self.assertEqual(db.execute("SELECT path FROM workspaces").fetchall(), [(str(self.project),)])
            self.assertEqual(db.execute("SELECT count(*) FROM sessions").fetchone()[0], 0)
        self.assertEqual(marker.read_text(), "unchanged")
        self.assertEqual([r["state"] for r in self.preview()["targets"]], ["exists"] * 3)
        self.assertCountEqual([p["agent"] for p in self.call("list")["projects"] if not p.get("wsl")],
                              ["codex", "dsh", "workbuddy"])

    def test_only_selected_local_target_and_no_implicit_writes(self):
        self.init_local()
        plan = self.preview()
        for targets in ({}, {"other": "bad"}, {"dsh": "old"}):
            with self.assertRaises(ValueError):
                self.call("wslConfirm", source=plan["source"], targets=targets)
        self.assertFalse(json.loads(self.ws.read_bytes())["global"]["workspaceIds"])
        self.confirm(plan, "dsh")
        self.assertEqual([r["state"] for r in self.preview()["targets"]], ["new", "exists", "new"])
        self.assertFalse(self.sidebar()["project-order"])

    def test_source_disconnect_or_remapping_invalidates_approval(self):
        self.init_local()
        plan = self.preview()
        with patch.object(transfer.devices, "running_distros", return_value=set()):
            with self.assertRaises(ValueError):
                self.confirm(plan, "dsh")
        with patch.object(transfer.devices, "wsl_path", return_value=str(self.home)):
            with self.assertRaises(ValueError):
                self.confirm(plan, "dsh")
        self.assertFalse(json.loads(self.ws.read_bytes())["global"]["workspaceIds"])

    def test_cannot_overwrite_changed_workspace_registry(self):
        self.init_local()
        plan = self.preview()
        self.ws.write_text(self.ws.read_text() + " ")
        with self.assertRaises(ValueError):
            self.confirm(plan, "dsh", "workbuddy")
        self.assertEqual([r["state"] for r in self.preview()["targets"]], ["new"] * 3)

    def test_workspace_directory_separators_and_duplicate_history_roots(self):
        self.init_local()
        with closing(sqlite3.connect(self.work)) as db, db:
            db.execute("INSERT INTO workspaces VALUES(?,123)", (str(self.project),))
            db.execute("INSERT INTO sessions VALUES('s',?,'team','account',NULL,0)",
                       (self.project.as_posix(),))
        with closing(sqlite3.connect(self.source / "v2/tasks-index.sqlite")) as db, db:
            db.execute("INSERT INTO projects(project_id,host_id,name) VALUES('more','local','演示')")
            db.execute("INSERT INTO project_roots VALUES('more',?,0,1)", (self.remote_path,))
        rows = self.call("list")["projects"]
        self.assertEqual(len([p for p in rows if p["agent"] == "workbuddy"]), 1)
        sources = [p for p in rows if p.get("wsl")]
        self.assertEqual(len({p["id"] for p in sources}), 2)
        self.assertEqual(len({p["scope"] for p in sources}), 2)

    def test_project_registration_does_not_depend_on_other_client_initialization(self):
        self.init_local()
        self.ws.unlink()
        (self.c / "state_5.sqlite").unlink()
        plan = self.preview()
        self.assertEqual([r["state"] for r in plan["targets"]], ["blocked", "blocked", "new"])
        self.assertEqual(self.confirm(plan, "workbuddy")["results"][0]["state"], "registered")

    def test_running_target_does_not_block_independent_app(self):
        self.init_local()
        plan = self.preview()
        self.running.side_effect = lambda name: name == "dsh"
        result = self.confirm(plan, "workbuddy", "dsh")
        self.assertEqual([r["state"] for r in result["results"]], ["failed", "registered"])
        self.assertFalse(json.loads(self.ws.read_bytes())["global"]["workspaceIds"])
        self.assertEqual([r["state"] for r in self.preview()["targets"]], ["new", "new", "exists"])

    def test_wsl_group_reads_only_eligible_content_and_stops_when_offline(self):
        self.init_local()
        with closing(sqlite3.connect(self.source / "v2/tasks-index.sqlite")) as db, db:
            db.execute("UPDATE tasks SET provider='glm',task_status='completed' WHERE task_id='ok'")
        self.memory.with_name("tip.md").write_text("only WSL fact", encoding="utf-8")
        self.confirm(self.preview(), "dsh")
        projects = self.call("list")["projects"]
        item = next(p for p in projects if p.get("wsl"))
        local = next(p for p in projects if p["agent"] == "dsh")
        members = [dict(id=item["id"], role="send"), dict(id=local["id"], role="receive")]
        with self.assertRaises(ValueError):
            self.call("save", name="反向", members=[dict(members[0], role="both"), members[1]])
        group = self.call("save", name="研发", members=members)
        rows = self.call("inspect", group=group["id"], source=item["id"])["items"]
        self.assertCountEqual([r["kind"] for r in rows], ["chat", "memory"])
        self.assertIn("回答 ok", str(rows))
        self.assertIn("only WSL fact", str(rows))
        self.assertNotIn("NEVER_COPY", str(rows))
        self.assertNotIn("MEMORY.md", str(rows))
        args = dict(group=group["id"], version=group["version"], targets=[local["id"]],
                    selections=[dict(source=item["id"], id=r["id"], revision=r["revision"]) for r in rows])
        preview = self.call("preview", **args)
        self.assertEqual(self.call("confirm", **args, token=preview["token"])["verified"], 2)
        with patch.object(transfer.devices, "running_distros", return_value=set()):
            with self.assertRaises(ValueError):
                self.call("inspect", group=group["id"], source=item["id"])

    def test_wsl_manifest_and_native_sync_use_device_profile(self):
        self.init_local()
        with closing(sqlite3.connect(self.source / "v2/tasks-index.sqlite")) as db, db:
            db.execute("UPDATE tasks SET provider='glm',task_status='completed' WHERE task_id='ok'")
        skill = self.device / ".zcode/skills/design/SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("# On Linux")
        local = self.home / ".zcode/skills/other/SKILL.md"
        local.parent.mkdir(parents=True)
        local.write_text("# On Windows")
        self.confirm(self.preview(), "codex")
        projects = self.call("list")["projects"]
        src = next(p for p in projects if p.get("wsl"))
        dst = next(p for p in projects if p["agent"] == "codex")
        group = self.call("save", name="WSL", members=[
            dict(id=src["id"],role="send"), dict(id=dst["id"],role="receive")])
        scope = dict(group=group["id"], version=group["version"])
        specs = self.call("extensions", **scope, member=src["id"])
        self.assertEqual([s["name"] for s in specs["items"]], ["design"])
        self.assertNotIn("On Linux", str(specs))
        self.assertFalse(specs["items"][0]["installable"])
        row = self.call("inspect", **scope, source=src["id"])["items"][0]
        args = dict(**scope, targets=[dst["id"]], selections=[
            dict(id=row["id"], source=src["id"], revision=row["revision"])])
        before = self.call("nativePreview", **args)
        result = self.call("nativeConfirm", **args, token=before["token"])
        self.assertEqual(result["written"], 1)
        self.assertEqual(self.call("nativePreview", **args)["writes"], 0)
        self.assertIn("回答 ok", str(self.bridge.read_source("codex").chats))
