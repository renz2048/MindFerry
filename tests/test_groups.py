"""Exercise the same group API used by the WebView, against isolated stores."""
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from mindferry.transfer import dispatch


class Groups(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = self.home / "项目 A"
        self.root.mkdir()
        self.state = self.home / ".codex/state_5.sqlite"
        self.z = self.home / ".zcode/v2/tasks-index.sqlite"
        self.wb = self.home / ".workbuddy/workbuddy.db"
        self.workspace = self.home / ".dsh/storages/workspace.json"
        self.workspace.parent.mkdir(parents=True)
        self.workspace.write_text(json.dumps({
            "unit": {"name": "workspace", "version": 3},
            "global": {"workspaceIds": ["one", "two"], "archivedSessionIds": ["archived"]},
            "tables": {
                "workspaces": {k: {"title": "项目 A", "defaultEnvironmentId": "env",
                                   "sessionIds": [k, "archived"]} for k in ["one", "two"]},
                "environments": {"env": {"resources": [{"kind": "dir", "path": str(self.root)}]}}
            }
        }))
        self.sql(self.state, """
            CREATE TABLE projects(id,name,position);
            CREATE TABLE project_roots(project_id,path,position);
            CREATE TABLE threads(id,cwd,history_mode,archived,thread_source,agent_role,
                                 project_id,memory_mode,name,title,updated_at,rollout_path);
            INSERT INTO projects VALUES('c','项目 A',0);
            INSERT INTO project_roots VALUES('c',:path,0);
            INSERT INTO threads VALUES('t',:path,'paginated',0,'user',NULL,NULL,'enabled','讨论','',1,'');
            INSERT INTO threads VALUES('x',:path,'paginated',0,'user',NULL,'c','enabled','已排除','',1,'');
        """)
        self.sql(self.state.parent / ".codex-global-state.sqlite", """
            CREATE TABLE settings(scope,key,value);
            INSERT INTO settings VALUES('global','thread-project-assignments',
                '{"t":{"projectKind":"local","projectId":"desktop"}}');
            INSERT INTO settings VALUES('global','projectless-thread-ids','["x"]');
        """)
        mapping = {"local:" + str(self.state.parent): {"desktop": "c"}}
        with closing(sqlite3.connect(self.state.parent / ".codex-global-state.sqlite")) as db:
            db.execute("INSERT INTO settings VALUES('global',?,?)",
                       ("app-server-project-id-by-legacy-project-id-by-host", json.dumps(mapping)))
            db.commit()
        self.history = self.state.parent / "thread_history_1.sqlite"
        self.sql(self.history, """
            CREATE TABLE thread_turns(thread_id,turn_id,status,final_agent_item_id,rollout_ordinal);
            CREATE TABLE thread_items(thread_id,turn_id,item_id,item_type,item_json,rollout_ordinal);
            INSERT INTO thread_turns VALUES('t','a','completed','m2',1);
            INSERT INTO thread_items VALUES('t','a','m1','userMessage',
                '{"type":"userMessage","content":[{"type":"text","text":"问题"}]}',1);
            INSERT INTO thread_items VALUES('t','a','m2','agentMessage',
                '{"type":"agentMessage","text":"密码=SensitiveTestValue","phase":"final_answer"}',2);
            INSERT INTO thread_turns VALUES('t','b','running','m3',2);
            INSERT INTO thread_items VALUES('t','b','m3','agentMessage',
                '{"type":"agentMessage","text":"unfinished"}',1);
            INSERT INTO thread_turns VALUES('x','a','completed','m2',1);
            INSERT INTO thread_items SELECT 'x',turn_id,item_id,item_type,item_json,rollout_ordinal
                FROM thread_items WHERE thread_id='t';
        """)
        self.sql(self.z, """
            CREATE TABLE projects(project_id,name,position,host_id,deleted);
            CREATE TABLE project_roots(project_id,root_path,position,is_primary);
            CREATE TABLE tasks(task_id,host_id,project_id,workspace_path,deleted,archived,
                               cli_deleted,provider,title,task_status);
            INSERT INTO projects VALUES('z','项目 A',0,'local',0);
            INSERT INTO project_roots VALUES('z',:path,0,1);
            INSERT INTO tasks VALUES('placeholder','local','z',:path,0,0,0,NULL,'empty','completed');
        """)
        self.sql(self.wb, """
            CREATE TABLE sessions(id,cwd,user_id,project_id,deleted_at,is_background_automation);
            INSERT INTO sessions VALUES('w',:path,'u','team',NULL,0);
            INSERT INTO sessions VALUES('other',:path,'u',NULL,NULL,0);
            INSERT INTO sessions VALUES('account',:path,'v','team',NULL,0);
            INSERT INTO sessions VALUES('gone',:path,'u','deleted',1,0);
        """)

    def sql(self, path, script):
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db:
            for sql in script.split(";"):
                if sql.strip():
                    db.execute(sql, {"path": str(self.root)})
            db.commit()

    def call(self, op, **kw):
        return dispatch(dict(action="groups", op=op, **kw), home=self.home)

    def group(self):
        projects = self.call("list")["projects"]
        self.keys = {p["agent"]: p["id"] for p in projects}
        return self.call("save", name="研发", members=[
            dict(id=p, role="both" if a in ("codex", "zcode") else "receive")
            for a, p in self.keys.items()])

    def test_discovery_separates_native_ids_accounts_teams_without_loading_history(self):
        self.history.unlink()
        view = self.call("list")
        items = view["projects"]
        self.assertCountEqual([p["agent"] for p in items],
                              ["codex", "zcode", "dsh", "dsh", "workbuddy", "workbuddy", "workbuddy"])
        self.assertEqual(len({p["id"] for p in items}), 7)
        self.assertFalse((self.home / ".mindferry").exists())
        self.assertNotIn("SensitiveTestValue", str(view))
        self.assertEqual(next(p["count"] for p in items if p["agent"] == "zcode"), 0)
        self.assertEqual([p["count"] for p in items if p["agent"] == "dsh"], [1, 1])

    def test_malformed_profile_does_not_hide_other_clients(self):
        self.workspace.write_text("{")
        self.wb.unlink()
        view = self.call("list")
        self.assertEqual({p["agent"] for p in view["projects"]}, {"codex", "zcode"})
        self.assertTrue(view["warnings"])
        self.assertFalse(self.wb.exists())

    def test_group_is_persistent_and_revision_checked(self):
        g = self.group()
        self.assertEqual(self.call("list")["groups"][0]["name"], "研发")
        self.assertEqual(len(g["members"]), 4)
        args = dict(group=g["id"], version=g["version"], members=[
            dict(id=p["id"], role="paused") for p in g["members"]])
        changed = self.call("save", name="新版", **args)
        self.assertNotEqual(changed["version"], g["version"])
        with self.assertRaises(ValueError):
            self.call("save", name="旧窗口", **args)
        with self.assertRaises(ValueError):
            self.call("save", name="重复", members=args["members"] * 2)
        with self.assertRaises(ValueError):
            self.call("save", name="未知", members=[args["members"][0], dict(id="fake", role="both")])

    def test_explicit_assignment_incomplete_turn_and_projectless_exclusion(self):
        g = self.group()
        rows = self.call("inspect", group=g["id"], source=self.keys["codex"])["items"]
        self.assertEqual(len(rows), 1)
        self.assertIn("问题", rows[0]["body"])
        self.assertNotIn("SensitiveTestValue", str(rows))
        self.assertNotIn("unfinished", str(rows))
        with self.assertRaises(ValueError):
            self.call("inspect", group=g["id"], source=self.keys["workbuddy"])


    def plan(self, **overrides):
        g = self.group()
        src = self.keys["codex"]
        row = self.call("inspect", group=g["id"], source=src)["items"][0]
        args = dict(group=g["id"], version=g["version"], targets=[
            self.keys["dsh"], self.keys["workbuddy"], self.keys["zcode"]],
            selections=[dict(source=src, id=row["id"], revision=row["revision"])])
        args.update(overrides)
        return args

    def apply(self, args):
        return self.call("confirm", token=self.call("preview", **args)["token"], **args)

    def delete_request(self, args, cleanup=False):
        scope = dict(group=args["group"], version=args["version"])
        preview = self.call("deletePreview", **scope)
        return dict(**scope, cleanup=cleanup, confirmed=True,
                    token=preview["cleanupToken" if cleanup else "token"])

    def test_delete_defaults_to_keeping_handoffs_and_invalidates_previous_plans(self):
        args = self.plan()
        files = [Path(d["path"]) for d in self.apply(args)["deliveries"]]
        originals = [f.read_bytes() for f in files]
        plan = self.call("preview", **args)
        req = self.delete_request(args)
        self.assertEqual(len(self.call("list")["groups"]), 1)
        del req["cleanup"]
        result = self.call("delete", **req)
        self.assertEqual(result["removed"], 0)
        self.assertTrue(all(f.is_relative_to(result["folder"]) for f in files))
        self.assertEqual([f.read_bytes() for f in files], originals)
        self.assertEqual(self.call("list")["groups"], [])
        with closing(sqlite3.connect(self.home / ".mindferry/sync.sqlite")) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM deliveries").fetchone()[0], 0)
        with self.assertRaises(ValueError):
            self.call("confirm", token=plan["token"], **args)
        with self.assertRaises(ValueError):
            self.call("delete", **req)

    def test_cleanup_all_generations_only_owned_unchanged_materials(self):
        args = self.plan()
        paths = [Path(row["path"]) for row in self.apply(args)["deliveries"]]
        other = self.plan()
        kept = [Path(row["path"]) for row in self.apply(other)["deliveries"]]
        group = self.call("list")["groups"][0]
        remaining = [m for m in group["members"] if m["id"] != args["targets"][0]]
        changed = self.call("save", name="研发", group=args["group"], version=args["version"],
                            members=remaining)
        args["version"] = changed["version"]
        paths[1].write_text("user changes")
        paths[2].unlink()
        kept.extend([paths[1], self.state, self.history, self.wb, self.workspace, self.z])
        for f in (self.root / "project.txt", self.home / ".codex/memory.md", paths[0].with_name("mine.txt")):
            f.write_text("not a handoff")
            kept.append(f)
        originals = [p.read_bytes() for p in kept]
        request = self.delete_request(args, cleanup=True)
        result = self.call("delete", **request)
        self.assertEqual((result["removed"], result["protected"], result["missing"]), (1, 1, 1))
        self.assertFalse(paths[0].exists())
        self.assertEqual([p.read_bytes() for p in kept], originals)
        self.assertEqual([g["id"] for g in self.call("list")["groups"]], [other["group"]])
        self.assertEqual(self.apply(other)["written"], 0)

    def test_delete_requires_confirmation_group_version_and_exact_cleanup_choice(self):
        args = self.plan()
        paths = [Path(r["path"]) for r in self.apply(args)["deliveries"]]
        req = self.delete_request(args)
        for bad in [dict(confirmed=False), dict(confirmed=1), dict(token=""), dict(version=None),
                    dict(cleanup=True), dict(cleanup="false")]:
            with self.assertRaises(ValueError):
                self.call("delete", **{**req, **bad})
        g = self.call("list")["groups"][0]
        self.call("save", name="改名", group=g["id"], version=g["version"], members=g["members"])
        with self.assertRaises(ValueError):
            self.call("delete", **req)
        self.assertTrue(all(p.is_file() for p in paths))
        self.assertEqual(self.call("list")["groups"][0]["name"], "改名")

    def test_changes_after_delete_preview_require_new_confirmation(self):
        args = self.plan()
        paths = [Path(r["path"]) for r in self.apply(args)["deliveries"]]
        req = self.delete_request(args, cleanup=True)
        paths[0].write_text("edited")
        with self.assertRaises(ValueError):
            self.call("delete", **req)
        req = self.delete_request(args, cleanup=True)
        self.apply(dict(args, note="new content"))
        with self.assertRaises(ValueError):
            self.call("delete", **req)
        self.assertEqual(len(self.call("list")["groups"]), 1)
        self.assertTrue(all(p.is_file() for p in paths))

    def test_delete_group_without_records(self):
        args = self.plan()
        result = self.call("delete", **self.delete_request(args))
        self.assertEqual(result["removed"], 0)
        self.assertEqual(self.call("list")["groups"], [])

    def test_cleanup_protects_linked_files_and_rejects_out_of_group_locations(self):
        args = self.plan()
        paths = [Path(r["path"]) for r in self.apply(args)["deliveries"]]
        agent_file = self.root / "user-data.txt"
        agent_file.hardlink_to(paths[0])
        original = agent_file.read_bytes()
        # Even a malformed ledger entry must not direct cleanup to another directory.
        with closing(sqlite3.connect(self.home / ".mindferry/sync.sqlite")) as db:
            db.execute("UPDATE deliveries SET binding=? WHERE operation=?",
                       (str(paths[1].parent), paths[1].stem))
            db.commit()
        req = self.delete_request(args, cleanup=True)
        result = self.call("delete", **req)
        self.assertEqual((result["protected"], result["removed"]), (2, 1))
        self.assertEqual(agent_file.read_bytes(), original)
        self.assertTrue(paths[0].exists() and paths[1].exists())

    def test_cleanup_includes_unverified_files_and_goes_beyond_recent_results(self):
        args = self.plan()
        docs = [dict(args, note="批次 " + str(n), selections=[]) for n in range(17)]
        files = [Path(r["path"]) for doc in docs for r in self.apply(doc)["deliveries"]]
        self.assertEqual(len(files), 51)
        self.sql(self.home / ".mindferry/sync.sqlite", "UPDATE deliveries SET verified=0")
        preview = self.call("deletePreview", group=args["group"], version=args["version"])
        self.assertEqual(preview["eligible"], 51)
        result = self.call("delete", **self.delete_request(args, cleanup=True))
        self.assertEqual(result["removed"], 51)
        self.assertFalse(any(p.exists() for p in files))

    def test_cleanup_failure_reports_preserved_file_and_keeps_other_groups_safe(self):
        args = self.plan()
        paths = [Path(r["path"]) for r in self.apply(args)["deliveries"]]
        req = self.delete_request(args, cleanup=True)
        original = Path.unlink

        def deny_one(path, *a, **kw):
            if path == paths[0]:
                raise PermissionError("file in use")
            return original(path, *a, **kw)

        with patch.object(Path, "unlink", deny_one):
            result = self.call("delete", **req)
        self.assertEqual((result["removed"], result["failed"]), (2, 1))
        self.assertTrue(paths[0].exists())
        self.assertFalse(self.call("list")["groups"])

    def test_writes_only_approved_local_files_and_replays_without_writes(self):
        args = self.plan()
        args["targets"].pop()
        preview = self.call("preview", **args)
        self.assertEqual(preview["writes"], 2)
        self.assertFalse(list(self.home.rglob("*.txt")))
        result = self.apply(args)
        self.assertEqual(result["written"], 2)
        self.assertEqual(result["verified"], 2)
        paths = [Path(x["path"]) for x in result["deliveries"]]
        for path in paths:
            self.assertTrue(path.is_relative_to(self.home / ".mindferry"))
            text = path.read_text(encoding="utf-8")
            self.assertIn("问题", text)
            self.assertNotIn("SensitiveTestValue", text)
            self.assertNotIn("unfinished", text)
        self.assertEqual(self.apply(args)["written"], 0)
        self.assertEqual(self.call("preview", **args)["writes"], 0)
        self.assertNotIn("问题".encode(), (self.home / ".mindferry/sync.sqlite").read_bytes())

    def test_input_change_before_confirm_cancels_batch(self):
        args = self.plan()
        token = self.call("preview", **args)["token"]
        self.sql(self.history, """UPDATE thread_items SET item_json='{"type":"agentMessage","text":"new"}'
                                  WHERE item_id='m2'""")
        with self.assertRaises(ValueError):
            self.call("confirm", token=token, **args)
        self.assertFalse(list(self.home.rglob("*.txt")))

    def test_no_implicit_target_or_old_authorization(self):
        args = self.plan()
        token = self.call("preview", **args)["token"]
        for bad in [[], ["fake"], [self.keys["codex"]], args["targets"] * 2]:
            with self.assertRaises(ValueError):
                self.call("preview", **dict(args, targets=bad))
        with self.assertRaises(ValueError):
            self.call("confirm", token=token, **dict(args, targets=args["targets"][:1]))
        g = self.call("list")["groups"][0]
        g["members"][0]["role"] = "paused"
        self.call("save", group=g["id"], version=g["version"], members=g["members"], name="新版")
        with self.assertRaises(ValueError):
            self.call("confirm", token=token, **args)
        self.assertFalse(list(self.home.rglob("*.txt")))

    def test_manual_handoff_and_offline_member_rejoin(self):
        g = self.group()
        self.workspace.unlink()
        args = dict(group=g["id"], version=g["version"], targets=list(self.keys.values()),
                    selections=[], note="本次仅分享已审阅的结论")
        result = self.apply(args)
        self.assertEqual(result["written"], 3)
        self.assertEqual([r["status"] for r in result["deliveries"]].count("offline"), 1)
        self.assertTrue(all("本次仅分享" in f.read_text(encoding="utf-8")
                            for f in self.home.rglob("*.txt")))

    def test_target_edit_or_removal_blocks_overwrite_without_stalling_others(self):
        args = self.plan()
        first = self.apply(dict(args, targets=args["targets"][:2]))
        a, b = [Path(r["path"]) for r in first["deliveries"]]
        a.write_text("本地改过", encoding="utf8")
        b.unlink()
        result = self.apply(args)
        self.assertEqual(result["written"], 1)
        self.assertEqual(result["verified"], 1)
        self.assertEqual(a.read_text(encoding="utf8"), "本地改过")
        self.assertFalse(b.exists())

    def test_failure_is_per_target_and_retry_does_not_duplicate(self):
        args = self.plan()
        plan = self.call("preview", **args)
        path = Path(plan["deliveries"][0]["path"])
        original = Path.open

        def fail(p, *a, **kw):
            if p == path and not p.exists():
                raise OSError("full")
            return original(p, *a, **kw)

        with patch.object(Path, "open", fail):
            result = self.call("confirm", token=plan["token"], **args)
        self.assertEqual(result["verified"], 2)
        retry = self.apply(args)
        self.assertEqual(retry["written"], 1)
        self.assertEqual(retry["verified"], 3)
        self.assertEqual(len(list(self.home.rglob("*.txt"))), 3)

    def test_receipt_loss_repaired_by_readback_only(self):
        args = self.plan()
        self.apply(args)
        self.sql(self.home / ".mindferry/sync.sqlite", "UPDATE deliveries SET verified=0")
        preview = self.call("preview", **args)
        self.assertEqual([r["status"] for r in preview["deliveries"]], ["recover"] * 3)
        result = self.apply(args)
        self.assertEqual((result["written"], result["verified"]), (0, 3))

    def test_memory_is_independent_and_index_not_counted(self):
        g = self.group()
        from mindferry.sources import canonical, fingerprint
        folder = self.home / ".zcode/cli/memories/projects" / ("p-" + fingerprint(canonical(self.root))[:16]) / "memory"
        folder.mkdir(parents=True)
        (folder / "MEMORY.md").write_text("index")
        (folder / "fact.md").write_text("only a fact")
        src = self.keys["zcode"]
        items = self.call("inspect", group=g["id"], source=src)["items"]
        self.assertEqual([r["kind"] for r in items], ["memory"])
        args = dict(group=g["id"], version=g["version"], targets=[self.keys["codex"]],
                    selections=[dict(source=src, id=items[0]["id"], revision=items[0]["revision"])])
        result = self.apply(args)
        body = Path(result["deliveries"][0]["path"]).read_text(encoding="utf8")
        self.assertIn("only a fact", body)
        self.assertNotIn("【用户】", body)


    def test_packaged_adapter_supports_group_discovery(self):
        import os
        import subprocess
        import sys
        archive = self.home / "app.pyz"
        subprocess.run([sys.executable, "tools/package.py", str(archive)], check=True)
        proc = subprocess.run([sys.executable, "-I", "-X", "utf8", str(archive)],
                              input=b'{"action":"groups","op":"list"}',
                              env=dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home)),
                              capture_output=True, check=True)
        response = json.loads(proc.stdout)
        self.assertNotIn("error", response)
        self.assertEqual(len(response["result"]["projects"]), 7)

    def test_recent_records_recheck_files_and_exclude_removed_binding(self):
        args = self.plan()
        result = self.apply(args)
        Path(result["deliveries"][0]["path"]).unlink()
        rows = self.call("records", group=args["group"])["records"]
        self.assertCountEqual([r["status"] for r in rows], ["verified", "blocked", "verified"])
        group = self.call("list")["groups"][0]
        members = [m for m in group["members"] if m["id"] != args["targets"][0]]
        self.call("save", name="更新", group=group["id"], version=group["version"], members=members)
        self.assertEqual(len(self.call("records", group=args["group"])["records"]), 2)


    def read_member(self, agent, scope):
        projects = self.call("list")["projects"]
        p = next(p for p in projects if p["agent"] == agent and scope in p["scope"])
        c = next(p for p in projects if p["agent"] == "codex")
        group = self.call("save", name="跨端", members=[
            dict(id=p["id"], role="send"), dict(id=c["id"], role="receive")])
        return self.call("inspect", group=group["id"], source=p["id"])

    def dsh_file(self, compressed=False):
        path = self.home / ".dsh/sessions/bucket/one/session.v4.jsonl"
        path.parent.mkdir(parents=True)
        rows = [dict(type="session", version=4, id="one", cwd=str(self.root), delegationDepth=0)]
        def event(kind, **data):
            rows.append(dict(type=kind, seq=len(rows)-1, data=data, surfaceOp="append"))
        for turn, finish in [(1, "completed"), (2, "cancelled"), (3, "completed"), (4, "completed")]:
            event("turn/start", turn=turn)
            event("step/start", turn=turn, step=1)
            for kind in ["runtime-context", "user", "compact-checkpoint"]:
                event("user/message", source=dict(kind=kind), role="user",
                      content=[dict(type="text", text=kind + str(turn))])
            parts = [dict(type="reasoning", text="private"), dict(type="text", text="answer" + str(turn))]
            if turn == 3:
                parts.append(dict(type="tool-call"))
            event("assistant/message", turn=turn, step=1,
                  message=dict(role="assistant", source=dict(kind="model"), content=parts))
            if turn == 4:
                event("user/message", source=dict(kind="user"), role="user",
                      content=[dict(type="text", text="followup")])
            event("step/end", turn=turn, step=1)
            event("turn/end", turn=turn, reason=dict(kind=finish))
        raw = b"".join((json.dumps(r) + "\n").encode() for r in rows)
        if compressed:
            try:
                from compression import zstd
            except ImportError:
                import zstandard as zstd
            path = path.with_suffix(".jsonl.zstd")
            raw = zstd.compress(raw[:93]) + zstd.compress(raw[93:])
        path.write_bytes(raw)
        return path

    def test_dsh_requires_ledger_header_actual_user_and_completed_final_fragment(self):
        path = self.dsh_file()
        result = self.read_member("dsh", "one")
        self.assertEqual(len(result["items"]), 1)
        self.assertEqual(result["items"][0]["body"], "【用户】\nuser1\n\n【助手】\nanswer1")
        self.assertTrue(self.read_member("dsh", "two")["warnings"])
        path.write_text(path.read_text().replace('"delegationDepth": 0', '"delegationDepth": 1'))
        self.assertFalse(self.read_member("dsh", "one")["items"])

    def test_dsh_concatenated_zstd_frames(self):
        try:
            from compression import zstd
        except ImportError:
            try:
                import zstandard
            except ImportError:
                self.skipTest("zstd unavailable")
        self.dsh_file(True)
        self.assertIn("answer1", self.read_member("dsh", "one")["items"][0]["body"])

    def test_workbuddy_ignores_cancelled_compacted_and_unfinished_requests(self):
        folder = self.wb.parent / "projects/bucket"
        folder.mkdir(parents=True)
        events = []
        for rid in ("cancel", "ok", "open", "retry"):
            meta = dict(conversationRequestId=rid)
            events.append(dict(type="message", role="user",
                providerData=dict(meta, startsNewUserRequest=True, isCompacted=True),
                content=[dict(type="input_text", text="<user_query>compaction</user_query>")]))
            events.append(dict(type="message", role="user",
                providerData=dict(meta, startsNewUserRequest=True),
                content=[dict(type="input_text", text="<system-reminder>do not send</system-reminder>"),
                         dict(type="input_text", text=f"<user_query>ask-{rid}</user_query>")]))
            for text in ("progress", "answer-" + rid):
                events.append(dict(type="message", role="assistant", status="completed",
                                   providerData=meta, content=[dict(type="output_text", text=text)]))
            if rid != "open":
                events.append(dict(type="acp-terminal-state", requestId=rid, rootRequestId=rid,
                                   attempt=2 if rid == "retry" else 1,
                                   stopReason="cancelled" if rid == "cancel" else "end_turn"))
        path = folder / "other.jsonl"
        path.write_text("".join(json.dumps(dict(e, sessionId="other", cwd=str(self.root))) + "\n"
                                for e in events))
        result = self.read_member("workbuddy", "无协作")
        self.assertEqual(result["items"][0]["body"], "【用户】\nask-ok\n\n【助手】\nanswer-ok")
        self.assertFalse(self.read_member("workbuddy", "团队")["items"])
        path.write_text(path.read_text().replace('"sessionId": "other"', '"sessionId": "wrong"'))
        self.assertFalse(self.read_member("workbuddy", "无协作")["items"])


    def test_read_saved_material_requires_current_membership_and_verified_content(self):
        args = self.plan()
        row = self.apply(args)["deliveries"][0]
        view = dict(group=args["group"], operation=row["operation"])
        self.assertIn("问题", self.call("read", **view)["body"])
        with self.assertRaises(ValueError):
            self.call("read", group=self.group()["id"], operation=row["operation"])
        Path(row["path"]).write_text("different")
        with self.assertRaises(ValueError):
            self.call("read", **view)

    def test_removed_then_readded_member_cannot_reuse_old_receipt(self):
        args = self.plan()
        target = args["targets"][0]
        delivery = self.apply(dict(args, targets=[target]))["deliveries"][0]
        g = self.call("list")["groups"][0]
        remaining = [m for m in g["members"] if m["id"] != target]
        g2 = self.call("save", name=g["name"], group=g["id"], version=g["version"], members=remaining)
        g3 = self.call("save", name=g["name"], group=g["id"], version=g2["version"], members=g["members"])
        with self.assertRaises(ValueError):
            self.call("read", group=g["id"], operation=delivery["operation"])
        fresh = self.apply(dict(args, version=g3["version"], targets=[target]))
        self.assertEqual(fresh["written"], 1)
        self.assertNotEqual(fresh["deliveries"][0]["path"], delivery["path"])

    def test_multi_source_is_scoped_to_nonself_targets_and_rejects_disguised_duplicates(self):
        args = self.plan()
        from mindferry.sources import canonical, fingerprint
        folder = self.home / ".zcode/cli/memories/projects" / ("p-" + fingerprint(canonical(self.root))[:16]) / "memory"
        folder.mkdir(parents=True)
        (folder / "tip.md").write_text("local tip")
        src = self.keys["zcode"]
        tip = self.call("inspect", group=args["group"], source=src)["items"][0]
        args["selections"].append(dict(source=src, id=tip["id"], revision=tip["revision"]))
        args["targets"].append(self.keys["codex"])
        result = self.apply(args)
        self.assertEqual(result["written"], 6)
        self.assertEqual(self.apply(args)["written"], 0)
        with self.assertRaises(ValueError):
            self.call("preview", **dict(args, selections=args["selections"] * 2))

    def test_unknown_or_partial_zcode_conversation_is_not_accepted(self):
        self.sql(self.z, """INSERT INTO tasks VALUES('z1','local','z',:path,0,0,0,'agent','主题','completed')""")
        self.sql(self.z.parent.parent / "cli/db/db.sqlite", """
            CREATE TABLE session(id,directory,parent_id,task_type,time_deleted,time_archived,revert);
            INSERT INTO session VALUES('z1',:path,NULL,'interactive',NULL,NULL,NULL);
            CREATE TABLE message(id,session_id,sequence,data);
            CREATE TABLE part(message_id,session_id,sequence,data);
            INSERT INTO message VALUES('one','z1',1,'{"role":"user","semantics":{"origin":"real_user","uiVisibility":"visible","transcriptVisibility":"visible"}}');
            INSERT INTO message VALUES('two','z1',2,'{"role":"assistant","finish":"stop","semantics":{"origin":"agent_runtime","uiVisibility":"visible","transcriptVisibility":"visible"}}');
            INSERT INTO part VALUES('one','z1',1,'{"type":"text","text":"ask"}');
            INSERT INTO part VALUES('two','z1',1,'{"type":"text","text":"answer"}');
            INSERT INTO part VALUES('two','z1',2,'{"type":"text","text":"hidden","ignored":true}');
        """)
        result = self.read_member("zcode", "本机")
        self.assertEqual(result["items"][0]["body"], "【用户】\nask\n\n【助手】\nanswer")
        self.sql(self.z, "UPDATE tasks SET task_status='running'")
        self.assertFalse(self.read_member("zcode", "本机")["items"])
