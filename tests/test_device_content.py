"""Real SQLite fixtures, with only the device transport redirected to a temporary home."""
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from mindferry import device_worker, transport, transfer as tr
from tests import test_remote


class DeviceContent(unittest.TestCase):
    sidebar = test_remote.RemoteTests.sidebar
    add = test_remote.RemoteTests.add
    projects = test_remote.RemoteTests.projects

    def setUp(self):
        test_remote.RemoteTests.setUp(self)
        test_remote.RemoteTests.setup_index(self)
        self.device = self.home / "device"
        self.source = self.device / ".zcode"
        self.remote_path = "/repo/O'Brien & 中文"
        self.workspace = "remote:wsl:Ubuntu:dev:" + self.remote_path
        self.host = "remote:server:unit"
        self.add(self.host, "wsl", dict(distro="Ubuntu", user="dev"), path=self.remote_path)
        for filename, schema in self.files.items():
            dest = self.device / filename.relative_to(self.home)
            dest.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(dest)) as db:
                db.executescript(schema)
        with closing(sqlite3.connect(self.source / "v2/tasks-index.sqlite")) as db, db:
            db.execute("ALTER TABLE tasks ADD COLUMN workspace_identity")
            db.execute("INSERT INTO projects(project_id,host_id,name) VALUES('proj',?,'演示')", (self.host,))
            db.execute("INSERT INTO project_roots VALUES ('proj',?,0,1)", (self.remote_path,))
            for tid, pid, host, key in [
                ("ok", "proj", self.host, self.workspace),
                ("skip", "other", "local", self.remote_path),
                ("archived", "proj", self.host, self.workspace),
                ("child", "proj", self.host, self.workspace),
                ("second", "proj", self.host, self.workspace)
            ]:
                db.execute("""INSERT INTO tasks(task_id,workspace_path,project_id,host_id,workspace_key,
                          workspace_identity,title,archived) VALUES(?,?,?,?,?,?,?,?)""",
                           (tid, self.remote_path, pid, host, key, key, tid, int(tid == "archived")))
        with closing(sqlite3.connect(self.source / "cli/db/db.sqlite")) as db, db:
            db.execute("ALTER TABLE session ADD COLUMN workspace_id")
            for tid in ("ok", "skip", "archived", "child", "second"):
                db.execute("""INSERT INTO session(id,directory,workspace_id,time_updated,parent_id,task_type)
                       VALUES(?,?,?,5000,?,'interactive')""",
                           (tid,self.remote_path,self.workspace,"ok" if tid == "child" else None))
                for i, (role, kind, body) in enumerate([
                    ("user", "text", "问题 " + tid), ("assistant", "tool", "ignore-me"),
                    ("assistant", "text", "回答 " + tid + "\npassword=NEVER_COPY")]):
                    mid = tid + str(i)
                    data = dict(role=role, finish="stop", semantics=dict(uiVisibility="visible",
                        transcriptVisibility="visible", origin="real_user" if role == "user" else "agent_runtime"))
                    db.execute("INSERT INTO message(id,session_id,sequence,data) VALUES(?,?,?,?)",
                               (mid,tid,i,json.dumps(data)))
                    db.execute("INSERT INTO part(message_id,session_id,sequence,data) VALUES(?,?,0,?)",
                               (mid,tid,json.dumps(dict(type=kind,text=body))))
        for key, text in ((self.workspace, "设备专属记忆"), (self.remote_path, "本地同路径记忆")):
            tag = hashlib.sha256(key.encode()).hexdigest()[:16]
            folder = self.source / "cli/memories/projects" / ("project-" + tag) / "memory"
            folder.mkdir(parents=True)
            (folder / "MEMORY.md").write_text(text, encoding="utf-8")
            if key == self.workspace:
                self.memory = folder / "MEMORY.md"
        for name, value in (("running_distros", {"ubuntu"}), ("wsl_path", str(self.project)),
                            ("server_connected", True)):
            patch.object(tr.devices, name, return_value=value).start()
        self.calls = []
        self.original_run = subprocess.run
        patch.object(subprocess, "run", side_effect=self.execute).start()

    def execute(self, args, **kw):
        self.calls.append(args)
        if args[0] not in ("wsl.exe", "docker", "ssh"):
            return self.original_run(args, **kw)
        env = dict(os.environ, USERPROFILE=str(self.device), HOME=str(self.device))
        env.pop("CODEX_HOME", None)
        return self.original_run([sys.executable, "-I", "-B", "-X", "utf8", "-"],
                                 env=env, cwd=self.device, **kw)

    def send(self, action, chats=None, memories=None, **params):
        item, = self.projects()
        return tr.dispatch(dict(origin="zcode", action=action, path=item["path"], remoteId=item["remoteId"],
                                content=True, chats=chats or [], memories=memories or [], **params), self.home)

    def preview(self, chats, memories):
        info = self.send("inspect")
        self.assertEqual({x["id"] for x in info["chats"]}, {"ok", "second"})
        self.assertEqual([m["text"] for m in info["memories"]], ["设备专属记忆"])
        self.assertNotIn("NEVER_COPY", str(info))
        self.assertNotIn("ignore-me", str(info))
        return self.send("preview", chats, memories, revision=info["revision"])

    def test_wsl_selection_is_native_and_deduplicated(self):
        selection = (["ok"], ["MEMORY.md"])
        before = self.preview(*selection)
        self.assertEqual(before["count"], 1)
        self.assertFalse(self.sidebar()["project-order"])
        self.assertEqual(self.send("confirm", *selection, token=before["token"])["count"], 1)
        source = self.bridge.read_source("codex")
        self.assertEqual(len(source.chats), 1)
        self.assertIn("设备专属记忆", str(source.memories))
        self.assertIn("回答 ok", str(source.chats[0].messages))
        self.assertNotIn("second", str(source.chats))
        self.assertEqual(self.preview(*selection)["skipped"], 1)
        self.assertEqual(self.calls[0][:5], ["wsl.exe", "-d", "Ubuntu", "-u", "dev"])

    def test_memory_change_after_preview_rejected(self):
        preview = self.preview([], ["MEMORY.md"])
        self.memory.write_text("变更", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.send("confirm", [], ["MEMORY.md"], token=preview["token"])
        self.assertFalse(self.sidebar()["local-projects"])

    def test_repeated_rewind_requires_a_complete_kept_set_and_target(self):
        state = dict(branchGeneration=3, kind="conversation_rewind", scope="conversation",
                     branchCutAfterMessageID="ok2", targetMessageID="ok1", keptMessageIDs=["ok0"])
        for kept in (["ok0"], ["ok0", "missing"], ["ok0", "ok2"]):
            state["keptMessageIDs"] = kept
            with closing(sqlite3.connect(self.source / "cli/db/db.sqlite")) as db, db:
                db.execute("UPDATE session SET revert=? WHERE id='ok'", (json.dumps(state),))
            data = self.send("inspect")
            chosen = [c["messages"] for c in data["chats"] if c["id"] == "ok"]
            if len(kept) == 1:
                self.assertEqual(chosen, [[["用户", "问题 ok"]]])
            else:
                self.assertFalse(chosen)
                self.assertTrue(data["warnings"])

    def test_container_memory_only_on_bind_mount(self):
        with closing(sqlite3.connect(self.index)) as db, db:
            db.execute("UPDATE hosts SET kind='docker',target_json=? WHERE host_id=?",
                       (json.dumps(dict(kind="docker",container="app")), self.host))
        mounts = [dict(Type="bind", Source=str(self.project), Destination=self.remote_path)]
        with patch.object(tr.devices, "inspect_container", return_value=("a"*64, mounts)):
            preview = self.preview([], ["MEMORY.md"])
            self.send("confirm", [], ["MEMORY.md"], token=preview["token"])
        source = self.bridge.read_source("codex")
        self.assertIn("设备专属记忆", str(source.memories))
        self.assertNotIn("回答 ok", str(source.chats))
        self.assertEqual(self.calls[0][:4], ["docker", "exec", "-i", "a"*64])

    def test_transport_failure_does_not_fall_back_to_local_history(self):
        with patch.object(subprocess, "run", side_effect=FileNotFoundError):
            data = self.send("inspect")
        self.assertTrue(data["warnings"])
        self.assertFalse(data["chats"])
        with self.assertRaises(ValueError):
            self.send("preview", ["missing"], revision=data["revision"])

    def configure_ssh(self):
        folder = self.device / "ssh-demo"
        folder.mkdir()
        with closing(sqlite3.connect(self.index)) as db, db:
            db.execute("UPDATE hosts SET kind='ssh',target_json=? WHERE host_id=?",
                       (json.dumps(dict(kind="ssh",host="example.invalid", username="dev",port=2222)), self.host))
        exchange = transport.exchange

        def isolated_host(item, action, **params):
            if action == "read":
                return exchange(item, action, **params)
            # Map the server's POSIX path to a real directory even on Windows.
            if action == "write":
                self.assertEqual(params["plan"]["path"], self.remote_path)
                params["plan"] = dict(params["plan"], path=str(folder))
            with patch.object(Path, "home", return_value=self.device), \
                    patch.dict(os.environ, CODEX_HOME=str(self.device / ".codex")):
                return device_worker.run(dict(action=action, path=str(folder), **params))

        patch.object(transport, "exchange", side_effect=isolated_host).start()

    def test_ssh_writes_remote_store_and_local_membership_only(self):
        self.configure_ssh()
        selected = (["ok"], ["MEMORY.md"])
        plan = self.preview(*selected)
        self.assertFalse(self.sidebar()["project-order"])
        dbfile = self.device / ".codex/state_5.sqlite"
        with tr.database(dbfile) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM threads").fetchone()[0], 0)
        result = self.send("confirm", *selected, token=plan["token"])
        self.assertEqual(result["count"], 1)
        self.assertTrue(Path(result["remoteBackup"]).is_dir())
        with tr.database(dbfile) as db:
            tid, cwd, file = db.execute("SELECT id,cwd,rollout_path FROM threads").fetchone()
            self.assertEqual(cwd, str(self.device / "ssh-demo"))
            self.assertIn("回答 ok", Path(file).read_text(encoding="utf-8"))
        with tr.database(self.device / ".codex/memories_1.sqlite") as db:
            self.assertIn("设备专属记忆",db.execute("SELECT raw_memory FROM stage1_outputs").fetchone()[0])
        state = self.sidebar()
        project = state["remote-projects"][0]
        self.assertEqual(state["thread-project-assignments"][tid]["projectId"], project["id"])
        self.assertEqual(state["thread-project-membership-host-ids"][tid], project["hostId"])
        self.assertEqual(state["local-projects"], {})
        self.assertFalse(self.bridge.read_source("codex").chats)
        self.assertEqual(self.preview(*selected)["skipped"], 1)
        self.assertTrue(all(self.remote_path not in str(args) for args in self.calls))
        self.assertIn("dev@example.invalid", self.calls[0])
        self.assertIn("2222", self.calls[0])

    def test_ssh_project_only_never_contacts_server(self):
        self.configure_ssh()
        item, = self.projects()
        args = dict(remoteId=item["remoteId"], path=item["path"], origin="zcode")
        data = tr.dispatch(dict(args, action="inspect"), self.home)
        preview = tr.dispatch(dict(args, action="preview", revision=data["revision"]), self.home)
        reply = tr.dispatch(dict(args, action="confirm", token=preview["token"]), self.home)
        self.assertTrue(reply["added"])
        self.assertEqual(self.calls, [])

    def test_ssh_retry_after_sidebar_failure_does_not_rewrite_server(self):
        self.configure_ssh()
        selection = (["ok"], [])
        preview = self.preview(*selection)
        with patch.object(tr.sidebar, "write", side_effect=sqlite3.OperationalError):
            with self.assertRaisesRegex(ValueError, "远端已导入"):
                self.send("confirm", *selection, token=preview["token"])
        self.assertFalse(self.sidebar()["project-order"])
        retry = self.preview(*selection)
        self.assertEqual(retry["count"], 0)
        transport.exchange.reset_mock()
        self.send("confirm", *selection, token=retry["token"])
        self.assertEqual([c.args[1] for c in transport.exchange.call_args_list], ["read", "status"])
        self.assertEqual(len(self.sidebar()["thread-project-assignments"]), 1)
