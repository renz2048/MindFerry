"""Round-trip native group operations against initialized, isolated desktop stores."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

from mindferry import catalog, native, sources, transfer
from tests import test_transfer as fixture


class NativeFeatureTests(unittest.TestCase):
    setUp = fixture.NativeTests.setUp

    def api(self, op, **req):
        return transfer.dispatch(dict(action="groups", op=op, **req), self.home)

    def init(self):
        for agent in ("codex", "zcode"):
            with closing(sqlite3.connect(self.bridge.roots[agent] / transfer.INDEX[agent])) as db, db:
                (native.codex_project if agent == "codex" else native.zcode_project)(
                    db, self.project, "测试", 10)
        ws = self.home / ".dsh/storages/workspace.json"
        ws.parent.mkdir(parents=True)
        ws.write_text(json.dumps({"unit": {"name": "workspace", "version": 3},
            "global": {"workspaceIds": ["w"], "archivedSessionIds": []},
            "tables": {"workspaces": {"w": {"title": "Demo", "defaultEnvironmentId": "env", "sessionIds": []}},
                       "environments": {"env": {"resources": [{"kind": "dir", "path": str(self.project)}]}}}}))
        self.wb = self.home / ".workbuddy/workbuddy.db"
        self.wb.parent.mkdir()
        with closing(sqlite3.connect(self.wb)) as db, db:
            db.execute("""CREATE TABLE sessions(id TEXT PRIMARY KEY,cwd,user_id,project_id,deleted_at,
                is_background_automation,title,status,created_at,updated_at,last_activity_at,mode,
                source_mode,transport,custom_title,space_id)""")
            db.execute("INSERT INTO sessions(id,cwd,user_id) VALUES('seed',?,'demo')", (str(self.project),))
        (self.wb.parent / "projects/demo").mkdir(parents=True)
        (self.wb.parent / "projects/demo/seed.jsonl").write_text("")
        self.hist = self.c / "thread_history_1.sqlite"
        with closing(sqlite3.connect(self.hist)) as db:
            db.executescript("""CREATE TABLE thread_turns(thread_id,turn_id,status,final_agent_item_id,rollout_ordinal);
                CREATE TABLE thread_items(thread_id,turn_id,item_id,item_type,item_json,rollout_ordinal);""")
        with closing(sqlite3.connect(self.c / "state_5.sqlite")) as db, db:
            db.execute("""INSERT INTO threads(id,cwd,history_mode,thread_source,project_id,title,updated_at)
                SELECT 'src',?,'paginated','user',id,'原名',1 FROM projects""", (str(self.project),))
        self.add_turn(1, "问题\n【助手】\n仍是问题")
        self.members = {m["agent"]: m["id"] for m in self.api("list")["projects"]}
        self.group = self.api("save", name="测试", members=[
            dict(id=mid, role="both") for mid in self.members.values()])
        self.scope = dict(group=self.group["id"], version=self.group["version"])

    def add_turn(self, n, text):
        with closing(sqlite3.connect(self.hist)) as db, db:
            db.execute("INSERT INTO thread_turns VALUES('src',?,'completed','a',?)", (n, n))
            for i, msg in enumerate([dict(type="userMessage", content=[dict(type="text", text=text)]),
                                     dict(type="agentMessage", text="回答" + str(n), phase="final_answer")]):
                db.execute("INSERT INTO thread_items VALUES('src',?,?,?,?,?)",
                           (n, "a" if i else "q", msg["type"], json.dumps(msg), i))

    def args(self, src="codex", targets=("zcode",)):
        mid = self.members[src]
        row = next(x for x in self.api("inspect", **self.scope, source=mid)["items"] if x["kind"] == "chat")
        return dict(**self.scope, targets=[self.members[t] for t in targets],
                    selections=[dict(source=mid, id=row["id"], revision=row["revision"])])

    def sync(self, args):
        pre = self.api("nativePreview", **args)
        return self.api("nativeConfirm", **args, token=pre["token"])

    def test_native_projection_and_incremental_branch_history(self):
        self.init()
        args = self.args()
        pre = self.api("nativePreview", **args)
        self.assertEqual(pre["writes"], 1)
        self.assertEqual(pre["targets"][0]["added"], 1)
        r = self.sync(args)
        self.assertEqual(r["written"], 1, r)
        self.assertEqual(self.api("nativePreview", **args)["writes"], 0)
        self.add_turn(2, "继续")
        p = self.api("nativePreview", **self.args())
        self.assertEqual(p["targets"][0]["added"], 1)
        self.assertEqual(p["targets"][0]["state"], "append")
        self.assertEqual(self.sync(self.args())["written"], 1)
        chats = self.bridge.read_source("zcode").chats
        self.assertEqual(len(chats), 1)
        self.assertEqual(chats[0].messages, [("用户", "问题\n【助手】\n仍是问题"), ("助手", "回答1"),
                                            ("用户", "继续"), ("助手", "回答2")])
        self.assertEqual(chats[0].title, "原名")
        self.assertNotIn("仍是问题".encode(), (self.home / ".mindferry/sync.sqlite").read_bytes())

    def test_cross_agent_batch_and_partial_failure_resume(self):
        self.init()
        args = self.args(targets=("zcode", "dsh", "workbuddy"))
        self.running.side_effect = lambda agent: agent == "zcode"
        result = self.sync(args)
        self.assertEqual([r["state"] for r in result["targets"]], ["failed", "verified", "verified"], result)
        self.running.side_effect = None
        self.assertEqual(self.sync(args)["written"], 1)
        self.add_turn(2, "second")
        args = self.args(targets=("zcode", "dsh", "workbuddy"))
        self.assertEqual(self.sync(args)["written"], 3)
        self.assertEqual(self.api("nativePreview", **args)["writes"], 0)
        for agent in ["dsh", "workbuddy"]:
            items = self.api("inspect", **self.scope, source=self.members[agent])["items"]
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["body"].count("second"), 1)
        self.assertEqual(self.sync(self.args("zcode", ("codex",)))["written"], 0)

    def test_legacy_codex_receives_and_appends(self):
        self.init()
        from tests.test_transfer import NativeTests
        plan = NativeTests.plan(self, "codex", memory=False)
        plan["entries"][0]["title"] = "test"
        transfer.apply(self.bridge, plan)
        args = self.args("zcode", ("codex",))
        self.assertEqual(self.sync(args)["written"], 1)
        tid = plan["entries"][0]["id"]
        self.extend_z(tid)
        self.assertEqual(self.sync(self.args("zcode", ("codex",)))["written"], 1)
        with sources.database(self.c / "state_5.sqlite") as db:
            row, = db.execute("SELECT * FROM threads WHERE history_mode='legacy'")
            self.assertEqual(sources.legacy(self.c, row, sources.canonical(self.project))[-1], ("助手","本地回复"))

    def extend_z(self, tid):
        with closing(sqlite3.connect(self.z / "v2/tasks-index.sqlite")) as db, db:
            db.execute("ATTACH DATABASE ? AS cli", (str(self.z / "cli/db/db.sqlite"),))
            seq = db.execute("SELECT max(sequence)+1 FROM cli.message WHERE session_id=?", (tid,)).fetchone()[0]
            parent = turn = None
            for role, text in [("用户", "另一个方案"), ("助手", "本地回复")]:
                parent, turn = native.zcode_message(db, tid, seq, native.now(), role, text, str(self.project),
                    dict(providerId="demo",modelId="demo"), parent, turn)
                seq += 1

    def test_parallel_additions_require_choice_preserve_original_and_fork(self):
        self.init()
        self.sync(self.args())
        tid = self.bridge.read_source("zcode").chats[0].id
        self.extend_z(tid)
        self.add_turn(2, "并行修改")
        args = self.args()
        preview = self.api("nativePreview", **args)
        self.assertEqual(preview["writes"], 0)
        conflict, = preview["conflicts"]
        self.assertEqual(conflict["common"], 1)
        self.assertEqual((conflict["sourceExtra"], conflict["targetExtra"]), (1, 1))
        self.assertEqual(self.sync(dict(args, resolutions={conflict["key"]: "skip"}))["written"], 0)
        fork = dict(args, resolutions={conflict["key"]: "fork"})
        self.assertEqual(self.sync(fork)["written"], 1)
        chats = self.bridge.read_source("zcode").chats
        self.assertEqual(len(chats), 2)
        self.assertEqual({c.messages[-2][1] for c in chats}, {"另一个方案", "并行修改"})
        self.assertEqual(self.api("nativePreview", **args)["writes"], 0)

    def test_stale_and_self_target_are_rejected(self):
        self.init()
        with self.assertRaises(ValueError):
            self.api("nativePreview", **self.args(targets=("codex",)))
        args = self.args()
        p = self.api("nativePreview", **args)
        self.add_turn(2, "changed")
        with self.assertRaises(ValueError):
            self.api("nativeConfirm", **args, token=p["token"])
        self.assertEqual(len(self.bridge.read_source("zcode").chats), 0)


    def test_edited_source_is_forked_once_without_replacing_old_copy(self):
        self.init()
        self.sync(self.args())
        with closing(sqlite3.connect(self.hist)) as db, db:
            db.execute("UPDATE thread_items SET item_json=? WHERE item_id='a'",
                       (json.dumps(dict(type="agentMessage", text="更正")),))
        args = self.args()
        plan = self.api("nativePreview", **args)
        key = plan["conflicts"][0]["key"]
        self.assertEqual(self.sync(dict(args, resolutions={key:"fork"}))["written"], 1)
        self.assertEqual(self.api("nativePreview", **args)["conflicts"], [])
        self.assertEqual(len(self.bridge.read_source("zcode").chats), 2)

    def test_lost_receipt_recovers_exact_target_without_recreating(self):
        self.init()
        args = self.args()
        with patch("mindferry.native_sync.link", side_effect=sqlite3.OperationalError("power lost")):
            self.assertEqual(self.sync(args)["targets"][0]["state"], "failed")
        self.assertEqual(self.api("nativePreview", **args)["targets"][0]["state"], "recover")
        self.assertEqual(self.sync(args)["written"], 0)
        self.assertEqual(len(self.bridge.read_source("zcode").chats), 1)

    def test_failed_before_write_can_replan_newer_content(self):
        self.init()
        self.running.return_value = True
        self.assertEqual(self.sync(self.args())["written"], 0)
        self.running.return_value = False
        self.add_turn(2, "extra")
        self.assertEqual(self.sync(self.args())["written"], 1)

    def test_no_automatic_relay_of_private_copy_to_new_member(self):
        self.init()
        self.sync(self.args())
        plan = self.api("nativePreview", **self.args("zcode", ("dsh",)))
        self.assertEqual(plan["writes"], 0)
        self.assertEqual(plan["targets"][0]["state"], "blocked")

    def test_changed_target_requires_new_preview_and_does_not_expose_sensitive_body(self):
        self.init()
        self.sync(self.args())
        self.add_turn(2, "新问题")
        args = self.args()
        pre = self.api("nativePreview", **args)
        tid = self.bridge.read_source("zcode").chats[0].id
        self.extend_z(tid)
        with closing(sqlite3.connect(self.z / "cli/db/db.sqlite")) as db, db:
            db.execute("UPDATE part SET data=? WHERE session_id=? AND data LIKE '%本地回复%'",
                       (json.dumps({"type":"text","text":"password=NEVER_SHOW"}), tid))
        with self.assertRaises(ValueError):
            self.api("nativeConfirm", **args, token=pre["token"])
        result = self.api("nativePreview", **args)
        self.assertTrue(result["conflicts"])
        self.assertNotIn("NEVER_SHOW", str(result))

    def test_team_target_rejected_and_unknown_mixed_content_not_written(self):
        self.init()
        with closing(sqlite3.connect(self.wb)) as db, db:
            db.execute("UPDATE sessions SET project_id='team'")
        pre = self.api("nativePreview", **self.args(targets=("workbuddy",)))
        self.assertEqual(pre["writes"], 0)
        with self.assertRaises(ValueError):
            self.api("nativePreview", **dict(self.args(), note="should not be lost"))


    def test_dsh_identifier_and_checksum_match_v4_frames(self):
        from mindferry.conversation_store import dsh_key
        self.init()
        result = self.sync(self.args(targets=("dsh",)))
        self.assertEqual(result["written"], 1, result)
        file, = (self.home/".dsh/sessions").glob("*/*/*.zstd")
        self.assertEqual(file.parent.parent.name, dsh_key(self.project))
        self.assertTrue(file.read_bytes()[4] & 4)
        self.assertTrue(file.parent.name.startswith("session-"))

    def test_new_target_rejects_wrong_group_or_unselected_identity(self):
        self.init()
        args = self.args()
        pre = self.api("nativePreview", **args)
        with self.assertRaises(ValueError):
            self.api("nativeConfirm", **dict(args, targets=[self.members["dsh"]]), token=pre["token"])
        with self.assertRaises(ValueError):
            self.api("nativePreview", **dict(args, targets=args["targets"] * 2))
        self.assertFalse(self.bridge.read_source("zcode").chats)

    def test_native_branch_choices_are_bound_to_the_divergent_versions(self):
        self.init()
        self.sync(self.args())
        tid = self.bridge.read_source("zcode").chats[0].id
        self.extend_z(tid)
        self.add_turn(2, "source append")
        args = self.args()
        first = self.api("nativePreview", **args)["conflicts"][0]
        self.extend_z(tid)
        with self.assertRaises(ValueError):
            self.api("nativePreview", **args, resolutions={first["key"]:"fork"})


    def test_two_parallel_sources_share_one_baseline_and_keep_distinct_target_branches(self):
        self.init()
        self.sync(self.args(targets=("zcode","dsh")))
        self.extend_z(self.bridge.read_source("zcode").chats[0].id)
        self.add_turn(2, "Codex 并行")
        args = self.args(targets=("dsh",))
        args["selections"] += self.args("zcode", ("dsh",))["selections"]
        pre = self.api("nativePreview", **args)
        conflict, = pre["conflicts"]
        self.assertEqual(conflict["common"],1)
        self.assertEqual(self.api("nativePreview", **dict(args,selections=args["selections"][::-1]))["token"],
                         pre["token"])
        self.assertEqual(pre["writes"], 1)
        with self.assertRaises(ValueError):
            self.api("nativeConfirm", **args, token=pre["token"])
        reply = self.sync(dict(args,resolutions={conflict["key"]:"fork"}))
        self.assertEqual(reply["written"],2,reply)
        received = self.api("inspect", **self.scope, source=self.members["dsh"])["items"]
        self.assertEqual(len(received),2)
        self.assertEqual({d["messages"][-2][1] for d in received},{"Codex 并行","另一个方案"})
        self.assertEqual(self.api("nativePreview", **args)["writes"],0)
        with closing(sqlite3.connect(self.home / ".mindferry/sync.sqlite")) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM sync_events").fetchone()[0],3)
