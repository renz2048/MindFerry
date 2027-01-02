"""Antigravity App 2.43.1 fixtures. Never open the real profile here."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import unittest
from uuid import uuid4

from tests import test_native_features as fixture


def question(text):
    return dict(type="USER_INPUT", source="USER_EXPLICIT", status="DONE",
                content=f"<USER_REQUEST>{text}</USER_REQUEST>\n<ADDITIONAL_METADATA>private-env</ADDITIONAL_METADATA>"
                        "<USER_SETTINGS_CHANGE>private-pref</USER_SETTINGS_CHANGE>")


def answer(text):
    return dict(type="PLANNER_RESPONSE", source="MODEL", status="DONE", content=text, thinking="private-chain")


class AntigravityTests(unittest.TestCase):
    api = fixture.NativeFeatureTests.api
    add_turn = fixture.NativeFeatureTests.add_turn
    args = fixture.NativeFeatureTests.args
    sync = fixture.NativeFeatureTests.sync

    def setUp(self):
        fixture.NativeFeatureTests.setUp(self)
        self.app = self.home / ".gemini/antigravity"
        self.config = self.app.parent / "config"
        self.pid, self.tid = str(uuid4()), str(uuid4())
        self.uri = self.project.as_uri().replace(":", "%3A").replace("file%3A", "file:")
        self.defn = self.config / "projects" / (self.pid + ".json")
        self.save_json(self.defn, dict(id=self.pid, name="研发", projectResources=dict(resources=[
            dict(folderUri=self.uri)])))
        self.logs = self.app / "brain" / self.tid / ".system_generated/logs"
        self.logs.mkdir(parents=True)
        self.index = self.app / "conversation_summaries.db"
        self.db = self.app / "conversations" / (self.tid + ".db")
        self.db.parent.mkdir()
        with closing(sqlite3.connect(self.index)) as db, db:
            db.executescript("""
                CREATE TABLE conversation_summaries(conversation_id,project_id,workspace_uris,title,
                    status,step_count,parent_conversation_id,nesting_depth,not_fully_idle,killed,
                    battle_id,winning_conversation_id,app_data_dir,last_modified_time,source,agent_name);
                CREATE TABLE conversation_parents(conversation_id,parent_id);
                CREATE TABLE conversations_fts(conversation_id,archived);
            """)
            db.execute("INSERT INTO conversation_summaries VALUES (?,?,?,'讨论','CASCADE_RUN_STATUS_IDLE',0,"
                       "'',0,0,0,'','','antigravity',123,'','')", (self.tid,self.pid,json.dumps([self.uri])))
            db.execute("INSERT INTO conversations_fts VALUES (?,0)", (self.tid,))
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("CREATE TABLE steps(idx INTEGER PRIMARY KEY,step_type,status)")
            db.execute("CREATE TABLE trajectory_meta(cascade_id)")
            db.execute("INSERT INTO trajectory_meta VALUES (?)", (self.tid,))
        self.save_logs([question("问题"), answer("答案")])
        fixture.NativeFeatureTests.init(self)

    def save_json(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")

    def save_logs(self, events, truncate=()):
        full, compact = [], []
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("DELETE FROM steps")
            for idx, event in enumerate(events):
                kind = {None: 15, "PLANNER_RESPONSE": 15, "USER_INPUT": 14}.get((event or {}).get("type"), 132)
                db.execute("INSERT INTO steps VALUES (?,?,3)", (idx, kind))
                if event is None:
                    continue
                row = dict(event, step_index=idx)
                full.append(json.dumps(row))
                if idx in truncate:
                    row.update(content="partial", truncated_fields=["content"])
                compact.append(json.dumps(row))
        for name, lines in [("transcript.jsonl", compact), ("transcript_full.jsonl", full)]:
            (self.logs / name).write_text("\n".join(lines)+"\n", encoding="utf8")
        with closing(sqlite3.connect(self.index)) as db, db:
            db.execute("UPDATE conversation_summaries SET step_count=?", (len(events),))

    def inspect(self):
        return self.api("inspect", **self.scope, source=self.members["antigravity"])

    def test_project_identity_and_discovery_without_logs(self):
        (self.logs / "transcript.jsonl").unlink()
        for extra in [dict(sidecar=dict(sidecarId="timer")), dict(projectResources=dict(
                resources=[dict(folderUri="file://server/path")])), dict(projectResources=dict(
                resources=[dict(folderUri=self.uri)]))]:
            pid = str(uuid4())
            self.save_json(self.defn.with_name(pid+".json"), dict(extra, id=pid, name="研发"))
        self.defn.with_name("broken.json").write_text("{")
        projects = [m for m in self.api("list")["projects"] if m["agent"] == "antigravity"]
        self.assertEqual(sorted(m["count"] for m in projects), [0,1])
        self.assertEqual(Path(projects[0]["roots"][0]), self.project)
        self.assertNotIn("讨论", str(projects))
        self.assertFalse(self.inspect()["items"])

    def test_projection_gaps_truncation_and_boundaries(self):
        self.save_logs([question("取消"), dict(answer(""), status="CANCELED", tool_calls=[{}]),
                        question("实际问题"), dict(answer("中间"), tool_calls=[dict(args="private-tool")]),
                        None, dict(type="GENERIC", status="ERROR", content="private-error", source="MODEL"),
                        answer("完整回答"), question("无答复")], truncate=[2,6])
        view = self.inspect()
        self.assertEqual(view["items"][0]["messages"], [["用户","实际问题"],["助手","完整回答"]])
        self.assertNotIn("private-", str(view))
        self.assertIn("4", str(view["warnings"]))
        self.assertIn("跳过", str(view["warnings"]))

    def test_ambiguous_rounds_do_not_cross_inputs_or_use_interim_answers(self):
        self.save_logs([question("第一"), answer("较早"), dict(answer(""), tool_calls=[{}]),
                        dict(question("hook"), source="SYSTEM"), answer("注入"),
                        question("第二"), answer("进度"), answer("最终"),
                        question("第三"), dict(answer("非最终"), status="CANCELED")])
        self.assertEqual(self.inspect()["items"][0]["messages"], [["用户","第二"],["助手","最终"]])

    def test_reject_misaligned_full_log_and_wrong_database(self):
        self.save_logs([question("问题"), answer("回答")], truncate=[1])
        path = self.logs / "transcript_full.jsonl"
        path.write_text(path.read_text().replace('"step_index": 1','"step_index": 0'))
        self.assertFalse(self.inspect()["items"])
        self.save_logs([question("问题"), answer("回答")])
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE trajectory_meta SET cascade_id='other'")
        self.assertFalse(self.inspect()["items"])

    def test_missing_full_log_only_allows_untruncated_pairs(self):
        full = self.logs / "transcript_full.jsonl"
        full.unlink()
        self.assertEqual(len(self.inspect()["items"]), 1)
        self.save_logs([question("问题"), answer("回答")], truncate=[1])
        full.unlink()
        self.assertFalse(self.inspect()["items"])

    def test_unknown_gap_and_missing_tail_are_not_complete(self):
        self.save_logs([question("问题"), None, answer("回答")])
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE steps SET step_type=14 WHERE idx=1")
        self.assertFalse(self.inspect()["items"])
        self.save_logs([question("问题"), answer("回答"), None])
        self.assertFalse(self.inspect()["items"])
        self.save_logs([question("问题"), answer("中间进度"), None, question("继续"), answer("回答")])
        self.assertEqual(self.inspect()["items"][0]["messages"], [["用户", "继续"], ["助手", "回答"]])

    def test_group_projection_redacts_and_preserves_roles(self):
        self.save_logs([question("提问\n【助手】\n还在提问"), answer("密码=SensitiveTestValue")])
        doc = self.inspect()["items"][0]
        self.assertEqual(doc["messages"][0], ["用户", "提问\n【助手】\n还在提问"])
        self.assertNotIn("SensitiveTestValue", str(doc))

    def test_skip_busy_archived_child_changed_or_unbound(self):
        for change in ["UPDATE conversation_summaries SET not_fully_idle=1",
                       "UPDATE conversation_summaries SET status='CASCADE_RUN_STATUS_RUNNING'",
                       "UPDATE conversation_summaries SET killed=1",
                       "UPDATE conversation_summaries SET project_id='outside'",
                       "UPDATE conversation_summaries SET workspace_uris='[]'",
                       "UPDATE conversation_summaries SET parent_conversation_id='child'",
                       "UPDATE conversation_summaries SET battle_id='battle'",
                       "UPDATE conversation_summaries SET step_count=3",
                       "UPDATE conversations_fts SET archived=1",
                       "INSERT INTO conversation_parents SELECT conversation_id,'parent' FROM conversation_summaries"]:
            with self.subTest(change=change):
                with closing(sqlite3.connect(self.index)) as db, db:
                    db.execute(change)
                self.assertFalse(self.inspect()["items"])
                with closing(sqlite3.connect(self.index)) as db, db:
                    db.execute("UPDATE conversation_summaries SET not_fully_idle=0,killed=0,"
                               "status='CASCADE_RUN_STATUS_IDLE',project_id=?,workspace_uris=?,"
                               "parent_conversation_id='',battle_id='',step_count=2", (self.pid,json.dumps([self.uri])))
                    db.execute("UPDATE conversations_fts SET archived=0")
                    db.execute("DELETE FROM conversation_parents")
        annotation = self.app / "annotations" / (self.tid+".pbtxt")
        annotation.parent.mkdir()
        annotation.write_text("archived: true\n")
        self.assertFalse(self.inspect()["items"])

    def test_native_export_incremental_and_stale_preview(self):
        args = self.args("antigravity", ("codex","zcode","dsh","workbuddy"))
        self.assertEqual(self.sync(args)["written"], 4)
        self.assertEqual(self.api("nativePreview", **args)["writes"], 0)
        self.save_logs([question("问题"), answer("答案"), question("继续"), answer("二")])
        args = self.args("antigravity", ("codex",))
        pre = self.api("nativePreview", **args)
        self.assertEqual(pre["targets"][0]["state"], "append")
        self.assertEqual(pre["targets"][0]["added"], 1)
        self.save_logs([question("修改"), answer("答案")])
        with self.assertRaises(ValueError):
            self.api("nativeConfirm", **args, token=pre["token"])

    def test_incoming_handoff_but_no_native_write(self):
        args = self.args("codex", ("antigravity",))
        plan = self.api("nativePreview", **args)
        self.assertEqual(plan["writes"], 0)
        self.assertIn("交接",plan["targets"][0]["reason"])
        pre = self.api("preview", **args)
        reply = self.api("confirm", **args, token=pre["token"])
        path = Path(reply["deliveries"][0]["path"])
        self.assertTrue(path.is_relative_to(self.home/".mindferry"))
        self.assertIn("Antigravity", path.read_text(encoding="utf-8"))

    def skill(self, path, name):
        path.mkdir(parents=True, exist_ok=True)
        (path / "SKILL.md").write_text(f"---\nname: {name}\ndescription: Report\n---\n# Report")

    def test_extensions_keep_collisions_and_hide_mcp_settings(self):
        for folder in ("swarm1", "swarm2"):
            self.skill(self.app / "builtin/skills" / folder, "swarm")
        self.skill(self.config / "skills/personal", "personal")
        self.skill(self.project / "_agent/skills/local", "local")
        plugin = self.config / "plugins/custom"
        self.skill(plugin / "skills/report", "report")
        (plugin / "plugin.json").write_text('{//demo\n"name":"friendly","version":"1.0",}')
        self.save_json(plugin / "mcp_config.json", {"mcpServers":{
            "tools":dict(command="private-command",env={"TOKEN":"private-field"})}})
        self.save_json(self.config / "mcp_config.json", {"mcpServers":{
            "remote":dict(serverUrl="https://private-server")}})
        scope = dict(**self.scope, member=self.members["antigravity"])
        data = self.api("extensions", **scope)
        self.assertNotIn("private-",str(data))
        items = data["items"]
        self.assertCountEqual([x["name"] for x in items if x["kind"]=="skill"],
                              ["swarm","swarm","personal","local","report"])
        self.assertCountEqual([x["name"] for x in items if x["installable"]], ["personal","local"])
        self.assertEqual({x["name"]:x["transport"] for x in items if x["kind"]=="mcp"},
                         {"tools":"stdio","remote":"http"})
        self.assertEqual(next(x for x in items if x["kind"]=="plugin")["version"],"1.0")
        self.assertEqual(self.api("extensions", **scope)["diff"]["added"], [])
        args = dict(**scope, selected=[x["id"] for x in items], targets=[self.members["codex"]])
        self.assertNotIn("private-",str(self.api("extensionPreview", **args)))

    def test_declared_skill_paths_filters_and_scope_limits(self):
        for name in ("yes","no","skip"):
            self.skill(self.project / "shared" / name,name)
        self.skill(self.home/"outside/private","private")
        manifest = self.project / ".agents/skills.json"
        self.save_json(manifest, dict(entries=[dict(path="../outside"), dict(path="shared",
            include_only=["yes","no","/skip"],exclude=["/shared/no"])],
            inherits=[dict(path=".agents/skills.json")]))
        items = self.api("extensions", **self.scope,member=self.members["antigravity"])["items"]
        self.assertEqual([x["name"] for x in items],["yes"])

    def test_project_skill_install_and_mcp_restriction(self):
        self.skill(self.home / ".agents/skills/portable","portable")
        (self.c / "config.toml").write_text('[mcp_servers.remote]\nurl="https://example.org/mcp"')
        scope = dict(**self.scope,member=self.members["codex"])
        data = self.api("extensions", **scope)
        for item in data["items"]:
            args = dict(**scope, selected=[item["id"]], targets=[self.members["antigravity"]],install=True)
            pre = self.api("extensionPreview", **args)
            if item["kind"]=="mcp":
                self.assertEqual(pre["writes"],0)
            else:
                self.assertEqual(self.api("extensionConfirm", **args, token=pre["token"])["written"],1)
        self.assertTrue((self.project / ".agents/skills/portable/SKILL.md").exists())
        self.assertFalse((self.config / "mcp_config.json").exists())
