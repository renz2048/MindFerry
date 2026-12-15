"""Remote source routing with isolated copies of the desktop indexes."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from tests import test_transfer
from mindferry import transfer as tr


class RemoteTests(TestCase):
    setUp = test_transfer.NativeTests.setUp
    sidebar = test_transfer.NativeTests.sidebar

    def setup_index(self):
        self.index = self.z / "v2/tasks-index.sqlite"
        with closing(sqlite3.connect(self.index)) as db:
            db.executescript("""
                ALTER TABLE hosts ADD COLUMN target_json;
                ALTER TABLE hosts ADD COLUMN last_connection_status;
                CREATE TABLE remote_project_entries(
                    entry_id TEXT PRIMARY KEY,host_id,remote_project_id,cached_name,
                    cached_roots_json,legacy_workspace_json,cached_deleted DEFAULT 0);
            """)

    def add(self, device, kind, target, status="connected", path="/work/demo", deleted=0):
        with closing(sqlite3.connect(self.index)) as db, db:
            db.execute("INSERT INTO hosts VALUES(?,?,?,?)",
                       (device, kind, json.dumps(dict(kind=kind, **target)), status))
            db.execute("INSERT INTO remote_project_entries VALUES(?,?,?,?,?,?,?)",
                       (device, device, "proj", "演示", json.dumps([dict(rootPath=path, position=0,
                                                                    isPrimary=True)]), None, deleted))

    def projects(self):
        return tr.dispatch(dict(action="projects", origin="zcode"), self.home)

    def send(self, item, action, **kwargs):
        return tr.dispatch(dict(origin="zcode", action=action, path=item["path"],
                                remoteId=item["remoteId"], chats=[], memories=[], **kwargs), self.home)

    def sync(self, item):
        data = self.send(item, "inspect")
        preview = self.send(item, "preview", revision=data["revision"])
        return self.send(item, "confirm", token=preview["token"])

    def test_offline_cached_entries_visible_but_never_imported(self):
        self.setup_index()
        self.add("offline", "ssh", dict(host="server", passwordCredentialKey="private"), "failed")
        self.add("deleted", "ssh", dict(host="deleted"), deleted=1)
        items = self.projects()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["name"], "演示")
        self.assertFalse(items[0]["connected"])
        self.assertNotIn("private", str(items))
        with self.assertRaises(ValueError):
            self.send(items[0], "confirm", token="forged")
        self.assertEqual(self.sidebar()["project-order"], [])

    @patch("mindferry.devices.server_connected", return_value=True)
    def test_two_ssh_hosts_with_same_path_register_separate_remote_projects(self, connected):
        self.setup_index()
        self.add("a", "ssh", dict(host="alpha", username="me", port=2222))
        self.add("b", "ssh", dict(host="beta", sshConfigAlias="dev"))
        items = self.projects()
        self.assertEqual(len(items), 2)
        for item in items:
            self.assertTrue(self.sync(item)["added"])
            self.assertTrue(self.send(item, "inspect")["exists"])
        data = self.sidebar()
        self.assertFalse(data["local-projects"])
        self.assertEqual(len(data["remote-projects"]), 2)
        hosts = data["codex-managed-remote-connections"]
        self.assertEqual({p["hostId"] for p in data["remote-projects"]}, {h["hostId"] for h in hosts})
        self.assertEqual({h["hostname"] for h in hosts}, {"me@alpha", None})
        self.assertEqual({p["remotePath"] for p in data["remote-projects"]}, {"/work/demo"})
        self.assertEqual(len(data["project-order"]), 2)
        self.assertFalse(tr.projects(self.bridge, "codex"))

    @patch("mindferry.devices.server_connected", return_value=True)
    def test_disconnect_between_preview_and_confirm(self, connected):
        self.setup_index()
        self.add("a", "ssh", dict(host="alpha"))
        items = self.projects()
        self.assertTrue(items)
        item = items[0]
        data = self.send(item, "inspect")
        plan = self.send(item, "preview", revision=data["revision"])
        with closing(sqlite3.connect(self.index)) as db, db:
            db.execute("UPDATE hosts SET last_connection_status='disconnected'")
        with self.assertRaises(ValueError):
            self.send(item, "confirm", token=plan["token"])
        self.assertFalse(self.sidebar()["project-order"])

    @patch("mindferry.devices.inspect_container", return_value=("container-id", []))
    def test_no_mount_stays_visible_without_copy(self, inspect):
        self.setup_index()
        self.add("docker", "docker", dict(container="web"))
        item, = self.projects()
        self.assertFalse(item["connected"])
        self.assertIn("挂载", item["reason"])
        with self.assertRaises(ValueError):
            self.send(item, "confirm", token="invalid")
        self.assertFalse((self.home / ".mindferry/docker-projects").exists())

    @patch("mindferry.devices.inspect_container")
    def test_bind_uses_longest_mount_and_preserves_existing_files(self, inspect):
        self.setup_index()
        self.add("docker", "docker", dict(container="web"), path="/work/mount/demo")
        folder = self.project / "demo"
        folder.mkdir()
        (folder / "a.txt").write_text("existing file")
        inspect.return_value = ("container-id", [
            dict(Type="bind", Source=str(self.home), Destination="/work"),
            dict(Type="bind", Source=str(self.project), Destination="/work/mount")])
        item, = self.projects()
        self.assertTrue(self.sync(item)["added"])
        self.assertFalse(self.sync(item)["added"])
        project, = self.sidebar()["local-projects"].values()
        self.assertEqual(project["name"], "ZCode-docker-演示")
        self.assertEqual(project["rootPaths"], [str(folder)])
        self.assertEqual((folder / "a.txt").read_text(), "existing file")
        inspect.return_value = ("container-id", [
            dict(Type="bind", Source=str(self.project), Destination="/work"),
            dict(Type="volume", Destination="/work/mount")])
        self.assertFalse(self.projects()[0]["connected"])

    @patch("mindferry.devices.running_distros", return_value={"ubuntu"})
    @patch("mindferry.devices.wsl_path")
    def test_wsl_registered_locally_when_status_is_null(self, resolve, distros):
        self.setup_index()
        self.add("wsl-a", "wsl", dict(distro="Ubuntu"), status=None)
        resolve.return_value = str(self.project)
        item, = self.projects()
        self.assertTrue(self.sync(item)["added"])
        project, = self.sidebar()["local-projects"].values()
        self.assertEqual(project["name"], "ZCode-wsl-演示")
        self.assertEqual(project["rootPaths"], [str(self.project)])
        self.assertFalse(self.bridge.read_source("codex").chats)
        distros.return_value = set()
        self.assertFalse(self.projects()[0]["connected"])

    @patch("mindferry.devices.server_connected", return_value=True)
    def test_service_url_uses_existing_ssh_host_without_copying_url(self, connected):
        self.setup_index()
        self.add("server", "server", dict(url="https://example.invalid:9000/?private=example"))
        with closing(sqlite3.connect(self.c / ".codex-global-state.sqlite")) as db, db:
            db.execute("INSERT INTO settings VALUES('global','codex-managed-remote-connections',?)",
                       (json.dumps([dict(hostId="original", hostname="me@example.invalid",sshPort=2345)]),))
        item, = self.projects()
        self.assertNotIn("private", str(item))
        self.sync(item)
        self.assertEqual(self.sidebar()["remote-projects"][0]["hostId"], "original")
        self.assertNotIn("private", str(self.sidebar()))

    def test_invalid_remote_paths_rejected_without_local_fallback(self):
        self.setup_index()
        self.add("bad", "ssh", dict(host="alpha"), path="/work/../etc")
        item, = self.projects()
        self.assertFalse(item["connected"])
        with self.assertRaises(ValueError):
            tr.dispatch(dict(origin="zcode", action="inspect", path=item["path"]), self.home)

    def test_historical_success_is_not_a_live_connection(self):
        self.setup_index()
        self.add("server", "ssh", dict(host="offline.invalid", username="user"))
        self.assertFalse(self.projects()[0]["connected"])

    def test_live_host_match_includes_port(self):
        from mindferry import devices
        with patch.object(devices, "active_connections", return_value={("192.0.2.1", 22)}):
            self.assertTrue(devices.server_connected(dict(host="192.0.2.1")))
            self.assertFalse(devices.server_connected(dict(host="192.0.2.1", port=2222)))
            self.assertFalse(devices.server_connected(dict(host="192.0.2.2")))

    @patch("mindferry.devices.command")
    def test_remote_docker_engine_cannot_map_a_foreign_path(self, command):
        from mindferry import devices
        command.return_value = b"ssh://remote.example"
        with patch.dict("os.environ", {"DOCKER_HOST": "ssh://remote.example"}):
            with self.assertRaisesRegex(ValueError, "本机"):
                devices.inspect_container("remote")
