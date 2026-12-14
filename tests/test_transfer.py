"""Offline round trips. All writes, including backups, stay inside TemporaryDirectory."""
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from mindferry import transfer as tr
from mindferry.bridge import Bridge


class NativeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.project = self.home / "测试项目 A"
        self.project.mkdir()
        self.bridge = Bridge(self.project, home=self.home)
        self.c = self.home / ".codex"
        self.z = self.home / ".zcode"
        self.files = {
            self.c / ".codex-global-state.sqlite": """
                CREATE TABLE settings(scope TEXT,key TEXT,value TEXT,PRIMARY KEY(scope,key)) WITHOUT ROWID;
                INSERT INTO settings VALUES ('global','local-projects','{}'),
                  ('global','thread-project-assignments','{}'),('global','project-order','[]'),
                  ('electron-owner-atoms:signed-out','unified-sidebar-project-order-v1','["keep"]');
            """,
            self.c / "state_5.sqlite": """
                CREATE TABLE projects(id PRIMARY KEY,name,position,created_at_ms,updated_at_ms);
                CREATE TABLE project_roots(project_id,path,position);
                CREATE TABLE threads(id PRIMARY KEY,rollout_path,created_at,updated_at,created_at_ms,
                    updated_at_ms,source,thread_source,model_provider,cwd,originator,title,name,preview,
                    first_user_message,has_user_event,sandbox_policy,approval_mode,project_id,history_mode,
                    cli_version,agent_role,archived DEFAULT 0,memory_mode DEFAULT 'enabled');
            """,
            self.c / "memories_1.sqlite": """
                CREATE TABLE stage1_outputs(thread_id PRIMARY KEY,raw_memory,rollout_summary,
                  selected_for_phase2,source_updated_at,rollout_slug,generated_at,selected_for_phase2_source_updated_at);
            """,
            self.z / "v2/tasks-index.sqlite": """
                CREATE TABLE hosts(host_id,kind);
                INSERT INTO hosts VALUES ('local','local');
                CREATE TABLE projects(project_id PRIMARY KEY,host_id,name,position,created_at,
                    updated_at,deleted DEFAULT 0);
                CREATE TABLE project_roots(project_id,root_path,position,is_primary);
                CREATE TABLE tasks(workspace_key,workspace_path,task_id PRIMARY KEY,title,task_status,
                    provider,mode,model,created_at,updated_at,title_overridden,meta_json,searchable_text,
                    host_id,root_path,project_id,cli_title,cli_title_source,cli_created_at,cli_updated_at,
                    cli_last_outcome,cli_deleted,archived DEFAULT 0,deleted DEFAULT 0);
            """,
            self.z / "cli/db/db.sqlite": """
                CREATE TABLE session(id PRIMARY KEY,project_id,slug,directory,path,title,version,time_created,
                    time_updated,task_type,title_source,time_title_updated,trace_id,last_outcome,
                    parent_id,time_deleted,time_archived,revert);
                CREATE TABLE session_entry(id,session_id,type,time_created,time_updated,data);
                CREATE TABLE message(id,session_id,sequence,time_created,time_updated,data);
                CREATE TABLE part(id,message_id,session_id,sequence,time_created,time_updated,data);
                INSERT INTO session(id,version) VALUES ('demo','0.18.4');
                INSERT INTO session_entry(session_id,type,data) VALUES ('demo','runtime/model_selection',
                    '{"modelSelection":{"providerId":"demo","modelId":"demo"}}');
            """}
        for file, schema in self.files.items():
            file.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(file)) as db:
                db.executescript(schema)
        self.running = patch.object(tr, "running", return_value=False).start()
        self.addCleanup(patch.stopall)
        self.data = dict(chats=[dict(id="source", title="一条会话", messages=[
            ["用户", "问题一"], ["助手", "答案一"], ["用户", "问题二"], ["助手", "答案二"]])],
                         memories=[dict(id="fact", title="提示", text="使用中文")])

    def plan(self, origin="zcode", chats=True, memory=True):
        return tr.make_plan(self.bridge, origin, "测试项目 A", self.data,
                            ["source"] if chats else [], ["fact"] if memory else [])

    def sidebar(self):
        with tr.database(self.c / ".codex-global-state.sqlite") as db:
            return {k: json.loads(v) for k, v in db.execute("SELECT key,value FROM settings")}

    def test_codex_sidebar_groups_thread_under_registered_local_project(self):
        result = tr.apply(self.bridge, self.plan())
        state = self.sidebar()
        with tr.database(self.c / "state_5.sqlite") as db:
            tid, server = db.execute("SELECT id,project_id FROM threads").fetchone()
        self.assertIn(tid, state["thread-project-assignments"])
        membership = state["thread-project-assignments"][tid]
        self.assertEqual(membership["projectKind"], "local")
        local = membership["projectId"]
        self.assertEqual(state["local-projects"][local]["rootPaths"], [str(self.project)])
        self.assertEqual(state["thread-project-membership-host-ids"][tid], "local")
        self.assertEqual(state["project-order"], [local])
        self.assertEqual(state["unified-sidebar-project-order-v1"], ["keep", "codex:project:" + local])
        self.assertEqual(state["app-server-project-id-by-legacy-project-id-by-host"]
                         ["local:" + str(self.c)][local], server)
        self.assertTrue((Path(result["backup"]) / ".codex-global-state.sqlite").is_file())

    def test_duplicate_repairs_legacy_import_without_copying_the_conversation(self):
        plan = self.plan()
        tr.apply(self.bridge, plan)
        tid = plan["entries"][0]["id"]
        with closing(sqlite3.connect(self.c / ".codex-global-state.sqlite")) as db, db:
            db.execute("DELETE FROM settings")
            db.execute("INSERT INTO settings VALUES ('global','projectless-thread-ids',?)",
                       (json.dumps(["other",tid]),))
            db.execute("INSERT INTO settings VALUES ('global','local-projects',?)",
                       (json.dumps({"desktop":dict(id="desktop",name="保留自定义名",
                                                   rootPaths=[str(self.project)])}),))
        before = {p:p.read_bytes() for p in self.c.rglob("*.jsonl")}
        result = tr.apply(self.bridge, plan)
        self.assertEqual(result["count"], 0)
        self.assertIsNotNone(result["backup"])
        state = self.sidebar()
        self.assertEqual(state["projectless-thread-ids"], ["other"])
        self.assertEqual(state["thread-project-assignments"][tid]["projectId"], "desktop")
        self.assertEqual(state["local-projects"]["desktop"]["name"], "保留自定义名")
        self.assertEqual(before, {p:p.read_bytes() for p in self.c.rglob("*.jsonl")})
        self.assertIsNone(tr.apply(self.bridge, plan)["backup"])

    def test_codex_project_only_visible_in_sidebar(self):
        tr.apply(self.bridge, self.plan(chats=False,memory=False))
        state = self.sidebar()
        self.assertEqual(len(state["local-projects"]), 1)
        self.assertEqual(state["thread-project-assignments"], {})

    def test_existing_manual_sidebar_membership_is_preserved(self):
        plan = self.plan()
        tr.apply(self.bridge, plan)
        tid = plan["entries"][0]["id"]
        with closing(sqlite3.connect(self.c / ".codex-global-state.sqlite")) as db, db:
            db.execute("UPDATE settings SET value=? WHERE key='thread-project-assignments'",
                       (json.dumps({tid: {"projectKind":"local","projectId":"manual"}}),))
        before = self.sidebar()
        with self.assertRaises(ValueError):
            tr.apply(self.bridge, plan)
        self.assertEqual(before, self.sidebar())

    def test_preview_and_confirm_can_repair_without_reimport(self):
        tr.apply(self.bridge, self.plan("codex", memory=False))
        def send(action, **fields):
            return tr.dispatch(dict(action=action, origin="zcode", path=str(self.project), **fields),
                               self.home)
        detail = send("inspect")
        selection = dict(chats=[detail["chats"][0]["id"]], memories=[])
        first = send("preview", revision=detail["revision"], **selection)
        self.assertEqual(send("confirm", token=first["token"], **selection)["count"], 1)
        with closing(sqlite3.connect(self.c / ".codex-global-state.sqlite")) as db, db:
            db.execute("UPDATE settings SET value='{}' WHERE key='thread-project-assignments'")
        detail = send("inspect")
        repair = send("preview", revision=detail["revision"], **selection)
        self.assertTrue(repair["repair"])
        self.assertEqual(repair["count"], 0)
        self.assertEqual(self.sidebar()["thread-project-assignments"], {})
        self.assertEqual(send("confirm", token=repair["token"], **selection)["count"], 0)
        self.assertEqual(len(self.sidebar()["thread-project-assignments"]), 1)
        self.assertEqual(len(self.bridge.read_source("codex").chats), 1)

    def test_native_roundtrip(self):
        for origin, target in tr.OTHER.items():
            plan = self.plan(origin)
            result = tr.apply(self.bridge, plan)
            self.assertTrue(result["added"])
            self.assertEqual(result["count"], 1)
            backup = Path(result["backup"])
            self.assertTrue((backup / "import.json").exists())
            with closing(sqlite3.connect(backup / Path(tr.INDEX[target]).name)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM projects").fetchone()[0], 0)
            self.assertEqual(tr.projects(self.bridge, target)[0]["path"], str(self.project))
            src = self.bridge.read_source(target)
            self.assertEqual(len(src.chats), 1)
            self.assertEqual(src.chats[0].messages[-1], ("助手", "答案二"))
            self.assertEqual(len(src.chats[0].messages), 6)
            self.assertIn("使用中文", str(src.memories))
            self.assertIsNone(tr.apply(self.bridge, plan)["backup"])
        self.assertEqual(list(self.project.iterdir()), [])

    def test_project_only_and_memory_only(self):
        for origin, target in tr.OTHER.items():
            result = tr.apply(self.bridge, self.plan(origin, False, False))
            self.assertTrue(result["added"])
            self.assertEqual(result["count"], 0)
            self.assertFalse(self.bridge.read_source(target).chats)
            self.assertFalse(tr.apply(self.bridge, self.plan(origin, False, True))["added"])
            self.assertEqual(len(tr.projects(self.bridge, target)), 1)
            self.assertEqual(len(self.bridge.read_source(target).memories), 1)

    def test_original_preserved_on_source_update(self):
        tr.apply(self.bridge, self.plan(memory=False))
        self.data["chats"][0]["messages"][1][1] = "新答案"
        tr.apply(self.bridge, self.plan(memory=False))
        src = self.bridge.read_source("codex")
        self.assertEqual({c.messages[1][1] for c in src.chats}, {"答案一", "新答案"})
        self.assertEqual(len(tr.projects(self.bridge, "codex")), 1)
        self.assertEqual(src.memories, {})

    def test_no_write_if_running_or_reopened(self):
        for checks in ([True], [False, True]):
            self.running.side_effect = checks
            with self.assertRaises(ValueError):
                tr.apply(self.bridge, self.plan())
            self.assertEqual(tr.projects(self.bridge, "codex"), [])
            self.assertFalse(list(self.c.rglob("*.jsonl")))

    def test_roll_back_both_adapters(self):
        for origin, target in tr.OTHER.items():
            before = self.sidebar()
            with patch.object(tr, "add_memory", side_effect=RuntimeError("模拟失败")):
                with self.assertRaises(RuntimeError):
                    tr.apply(self.bridge, self.plan(origin))
            self.assertFalse(tr.projects(self.bridge, target))
            self.assertEqual(self.sidebar(), before)
            self.assertFalse(list(self.c.rglob("*.jsonl")))
            with tr.database(self.z / "cli/db/db.sqlite") as db:
                self.assertEqual(db.execute("SELECT count(*) FROM part").fetchone()[0], 0)

    def test_confirm_rechecks_preview(self):
        tr.apply(self.bridge, self.plan())
        path = str(self.project)
        def send(action, **fields):
            return tr.dispatch(dict(action=action, origin="codex", path=path, **fields), self.home)
        detail = send("inspect")
        selection = dict(chats=[detail["chats"][0]["id"]], memories=[])
        with self.assertRaises(ValueError):
            send("preview", revision="old", **selection)
        summary = send("preview", revision=detail["revision"], **selection)
        self.assertFalse(tr.projects(self.bridge, "zcode"))
        with self.assertRaises(ValueError):
            send("confirm", token="changed", **selection)
        self.assertFalse(tr.projects(self.bridge, "zcode"))
        result = send("confirm", token=summary["token"], **selection)
        self.assertEqual(result["count"], 1)
        with self.assertRaises(ValueError):
            send("confirm", token=summary["token"], **selection)

    def test_missing_or_unselected_content(self):
        with self.assertRaises(ValueError):
            tr.make_plan(self.bridge, "codex", "Test", self.data, ["missing"], [])
        with self.assertRaises(ValueError):
            tr.dispatch(dict(origin="codex", path=str(self.home), action="inspect"), self.home)
        self.assertNotIn("使用中文", str(self.plan(memory=False)))
