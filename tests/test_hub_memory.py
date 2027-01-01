"""Independent Codex memories travel without a project or the source conversation."""
from contextlib import closing
import json
import shutil
import sqlite3
import unittest

from tests import test_mindhub as fixture


class IndependentMemory(unittest.TestCase):
    setUp = fixture.MindHub.setUp
    seed = fixture.MindHub.seed
    memo = fixture.MindHub.memo
    api = fixture.MindHub.api
    browse = fixture.MindHub.browse

    def loose(self, tid="unbound", text="独立事实\npassword=NO_EXPORT", **values):
        with closing(sqlite3.connect(self.c / "state_5.sqlite")) as db, db:
            db.execute("""INSERT INTO threads(id,project_id,thread_source,agent_role,archived,
                memory_mode,cwd,history_mode,title) VALUES(?,?,?,?,?,?,?,'legacy','无项目的私密标题')""",
                (tid, values.get("project"), "user", values.get("role"), values.get("archived", 0),
                 values.get("mode", "enabled"), str(self.project)))
        with closing(sqlite3.connect(self.c / ".codex-global-state.sqlite")) as db, db:
            row = db.execute("SELECT value FROM settings WHERE key='projectless-thread-ids'").fetchone()
            ids = json.loads(row[0]) if row else []
            db.execute("INSERT OR REPLACE INTO settings VALUES('global','projectless-thread-ids',?)",
                       (json.dumps(ids + [tid]),))
            if values.get("host"):
                db.execute("INSERT OR REPLACE INTO settings VALUES('global','thread-project-membership-host-ids',?)",
                           (json.dumps({tid: values["host"]}),))
        with closing(sqlite3.connect(self.c / "memories_1.sqlite")) as db, db:
            db.execute("""INSERT INTO stage1_outputs(thread_id,raw_memory,rollout_summary,selected_for_phase2)
                          VALUES(?,?,?,?)""", (tid, text, text, values.get("selected", 1)))

    def turn_on(self):
        self.api("hubConfigure", directory=str(self.hub), enabled=True, independent=True)
        return self.api("hubSave")

    def target(self):
        base = self.other / ".codex/memories_v2/extensions/ad_hoc"
        base.mkdir(parents=True, exist_ok=True)
        (base / "instructions.md").write_text("fixture")
        return base / "notes"

    def read(self, other=True):
        entry, = self.browse(other)["independent"]
        params = dict(directory=str(self.hub), snapshot=entry["id"])
        read = self.api("hubRead", other, **params)
        return dict(**params, revision=read["revision"], selection=[x["key"] for x in read["rows"]]), read

    def import_notes(self, params, other=True):
        view = self.api("hubPreview", other, **params)
        return self.api("hubImport", other, token=view["token"], **params)

    def test_upgrade_existing_project_opt_in_needs_separate_permission(self):
        self.loose()
        self.api("hubConfigure", enabled=True, directory=str(self.hub))
        config = self.home / ".mindferry/mindhub.json"
        data = json.loads(config.read_text(encoding="utf-8"))
        data.pop("independent", None)
        config.write_text(json.dumps(data), encoding="utf-8")
        self.assertFalse(self.api("hubSettings")["independent"])
        self.assertEqual(self.api("hubSave")["independent"], 0)
        self.assertFalse(self.browse()["independent"])
        self.assertEqual(len(list(self.hub.glob("*.json"))), 1)
        with self.assertRaises(ValueError):
            self.api("hubConfigure", enabled=True, directory=str(self.hub), independent="yes")
        saved = self.turn_on()
        self.assertEqual(saved["independent"], 1)
        self.assertEqual(saved["unmatchedMemories"], 0)
        self.assertTrue(saved["independentUpdated"])
        record, = self.browse()["independent"]
        file = self.hub / (record["id"] + ".json")
        original = file.read_bytes()
        self.api("hubConfigure", enabled=True, directory=str(self.hub), independent=False)
        self.loose("later", "新记忆")
        self.assertEqual(self.api("hubSave")["independent"], 0)
        self.assertEqual(file.read_bytes(), original)

    def test_separate_from_projects_filters_private_threads_and_deduplicates_stores(self):
        self.loose()
        self.loose("archived", "归档禁用", archived=1)
        self.loose("disabled", "不允许", mode="disabled")
        self.loose("remote", "远程内容", host="ssh-host")
        self.loose("hidden", "未选中", selected=0)
        self.loose("child", "子线程", role="worker")
        self.loose("moved", "项目中", project="something")
        shutil.copyfile(self.c / "memories_1.sqlite", self.c / "memories_v2_1.sqlite")
        result = self.turn_on()
        self.assertEqual((result["projects"], result["memories"], result["independent"]), (1, 1, 1))
        self.assertFalse(self.api("hubSave")["independentUpdated"])
        listing = self.browse()
        self.assertNotIn("独立事实", str(listing))
        entry, = listing["independent"]
        snap = (self.hub / (entry["id"] + ".json")).read_text(encoding="utf8")
        self.assertEqual(snap.count("独立事实"), 1)
        for hidden in ("归档禁用","不允许","远程内容","未选中","子线程","项目中","无项目的私密标题",
                       "使用中文","请继续","NO_EXPORT","NO_GLOBAL","unbound",str(self.home)):
            self.assertNotIn(hidden, snap)
        pr, = listing["projects"]
        self.assertNotIn("独立事实", (self.hub / (pr["id"]+".json")).read_text(encoding="utf8"))

    def test_add_selected_memory_without_creating_thread_or_project_and_verify_retry(self):
        self.loose()
        self.loose("second", "另一条独立记忆")
        self.turn_on()
        params, data = self.read()
        notes = self.target()
        notes.mkdir()
        (notes / "mine.md").write_text("local")
        self.running.return_value = True
        params["selection"] = [r["key"] for r in data["rows"] if "独立事实" in r["text"]]
        view = self.api("hubPreview", True, **params)
        self.assertEqual(len(view["rows"]), 1)
        self.assertEqual(list(notes.glob("*.md")), [notes / "mine.md"])
        result = self.api("hubImport", True, token=view["token"], **params)
        self.assertEqual(result["created"], 1)
        target, = notes.glob("mindhub-*.md")
        self.assertIn("独立事实", target.read_text(encoding="utf8"))
        self.assertNotIn("另一条独立记忆", target.read_text(encoding="utf8"))
        self.assertEqual((notes / "mine.md").read_text(), "local")
        self.assertEqual(self.import_notes(params)["created"], 0)
        self.assertFalse(self.dest.exists())
        for name, tables in (("state_5.sqlite", ("threads", "projects")), ("memories_1.sqlite", ("stage1_outputs",))):
            with closing(sqlite3.connect(self.other / ".codex" / name)) as db:
                for table in tables:
                    self.assertEqual(db.execute("SELECT count(*) FROM "+table).fetchone()[0], 0)
        with self.assertRaises(ValueError):
            self.api("hubPreview", True, **dict(params, destination=str(self.dest)))
        self.assertEqual(self.import_notes(self.read(False)[0], False)["created"], 0)

    def test_existing_target_changes_and_stale_source_are_blocked(self):
        self.loose()
        self.turn_on()
        notes = self.target()
        params, _ = self.read()
        view = self.api("hubPreview", True, **params)
        with self.assertRaises(ValueError):
            self.api("hubImport", True, token="bad", **params)
        with self.assertRaises(ValueError):
            self.api("hubPreview", True, **dict(params, selection=[]))
        self.loose("second", "稍后新增")
        self.api("hubSave")
        with self.assertRaises(ValueError):
            self.api("hubImport", True, token=view["token"], **params)
        self.assertFalse(notes.exists())
        params, _ = self.read()
        view = self.api("hubPreview", True, **params)
        self.import_notes(params)
        with self.assertRaises(ValueError):
            self.api("hubImport", True, token=view["token"], **params)
        note = next(notes.glob("*.md"))
        note.write_text("local changes")
        with self.assertRaises(ValueError):
            self.import_notes(params)
        self.assertEqual(note.read_text(), "local changes")

    def test_malformed_snapshot_and_unsupported_target_never_write(self):
        self.loose()
        self.turn_on()
        params, _ = self.read()
        with self.assertRaisesRegex(ValueError, "记忆"):
            self.api("hubPreview", True, **params)
        notes = self.target()
        file = self.hub / (params["snapshot"] + ".json")
        file.write_bytes(file.read_bytes().replace("独立事实".encode(), b"bad"))
        self.assertFalse(self.browse()["independent"])
        self.assertTrue(self.browse()["warnings"])
        with self.assertRaises(ValueError):
            self.api("hubPreview", True, **params)
        self.assertFalse(notes.exists())

    def test_directory_links_are_rejected(self):
        self.loose()
        self.turn_on()
        params, _ = self.read()
        notes = self.target()
        try:
            notes.symlink_to(self.hub, target_is_directory=True)
        except OSError:
            # A non-directory is another unsafe destination on hosts without link privileges.
            notes.write_bytes(b"local")
        with self.assertRaises(ValueError):
            self.import_notes(params)
        self.assertFalse(list(self.hub.glob("*.md")))

    def test_large_note_content_and_summary_fallback_can_be_read_back(self):
        self.loose(text="内容" * 75000)
        self.loose("summary", "")
        with closing(sqlite3.connect(self.c / "memories_1.sqlite")) as db, db:
            db.execute("UPDATE stage1_outputs SET rollout_summary='备用摘要' WHERE thread_id='summary'")
        self.turn_on()
        params, _ = self.read()
        notes = self.target()
        self.assertEqual(self.import_notes(params)["created"], 2)
        written = [p.read_text(encoding="utf8") for p in notes.glob("*.md")]
        self.assertTrue(any("内容"*75000 in text for text in written))
        self.assertTrue(any("备用摘要" in text for text in written))
        self.assertEqual(self.import_notes(params)["created"], 0)

    def test_unassigned_memories_are_not_added_when_master_switch_is_off(self):
        self.loose()
        self.api("hubConfigure", directory=str(self.hub), enabled=False, independent=True)
        self.assertFalse(self.api("hubSave")["enabled"])
        self.assertFalse(self.hub.exists())

    def test_other_device_imported_notes_are_not_reexported_as_native_source(self):
        self.loose()
        self.turn_on()
        self.target()
        self.import_notes(self.read()[0])
        self.api("hubConfigure", True, directory=str(self.hub), enabled=True, independent=True)
        self.assertEqual(self.api("hubSave", True)["independent"], 0)
        self.assertEqual(len(self.browse()["independent"]), 1)
