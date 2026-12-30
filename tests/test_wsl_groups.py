"""Run the WSL worker against a separate temporary profile and real target stores."""
import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from mindferry import transfer
from tests import test_device_content as fixture


class WslGroups(unittest.TestCase):
    setUp = fixture.DeviceContent.setUp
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
