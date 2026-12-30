"""Extension exchange tests do not load a user's plugin code or start any service."""
import json
import unittest
from pathlib import Path
from tests import test_groups as fixture


class ExtensionTests(unittest.TestCase):
    setUp = fixture.Groups.setUp
    group = fixture.Groups.group
    call = fixture.Groups.call
    sql = fixture.Groups.sql

    def seed(self):
        group = self.group()
        self.scope = dict(group=group["id"], version=group["version"], member=self.keys["codex"])
        self.skill = self.home / ".agents/skills/report/SKILL.md"
        self.skill.parent.mkdir(parents=True)
        self.skill.write_text("---\nname: report\ndescription: test\n---\n# Report")
        self.pkg = self.home / ".codex/plugins/cache/community/sample/1.0"
        (self.pkg / ".codex-plugin").mkdir(parents=True)
        (self.pkg / ".codex-plugin/plugin.json").write_text('{"name":"sample","version":"1.0"}')
        (self.pkg / ".mcp.json").write_text(json.dumps({"mcpServers":{"demo":{
            "command":"private-path","env":{"TOKEN":"private-value"},"args":["private-arguments"]}}}))
        (self.pkg / "skills/report").mkdir(parents=True)
        (self.pkg / "skills/report/SKILL.md").write_text("# private-content")
        (self.home / ".codex/config.toml").write_text(
            '[mcp_servers.remote]\nurl="https://private-url"\nbearer_token_env_var="private-env"\n')
        return self.call("extensions", **self.scope)

    def test_inventory_and_non_sensitive_manifest_handoff(self):
        data = self.seed()
        self.assertCountEqual([x["kind"] for x in data["items"]], ["skill","skill","plugin","mcp","mcp"])
        self.assertNotIn("private-", str(data))
        self.assertEqual(len({x["id"] for x in data["items"]}), 5)
        self.assertEqual(self.call("extensions", **self.scope)["diff"]["added"], [])
        args = dict(self.scope, selected=[x["id"] for x in data["items"]], targets=[self.keys["zcode"]])
        p = self.call("extensionPreview", **args)
        self.assertEqual(p["writes"], 1)
        self.assertNotIn("private-", str(p))
        result = self.call("extensionConfirm", **args, token=p["token"])
        out = Path(result["deliveries"][0]["path"]).read_text(encoding="utf8")
        self.assertNotIn("private-", out)
        self.assertIn("sample", out)
        self.assertIn("demo", out)
        self.assertIn("1.0", out)
        self.assertEqual(self.call("extensionPreview", **args)["writes"], 0)
        self.assertFalse((self.home / ".zcode/cli/config.json").exists())
        self.skill.write_text("# updated")
        self.assertEqual(len(self.call("extensions", **self.scope)["diff"]["changed"]), 1)

    def test_standalone_skill_install_requires_preview_and_never_overwrites(self):
        data = self.seed()
        skill = next(x for x in data["items"] if x["kind"] == "skill" and not x["package"])
        args = dict(self.scope, selected=[skill["id"]], targets=[self.keys["zcode"]], install=True)
        pre = self.call("extensionPreview", **args)
        dest = self.root / ".zcode/skills/report/SKILL.md"
        self.assertFalse(dest.exists())
        self.assertIn("Report", str(pre["items"]))
        self.skill.write_text("# source changed")
        with self.assertRaises(ValueError):
            self.call("extensionConfirm", **args, token=pre["token"])
        self.assertFalse(dest.exists())
        self.skill.write_text("---\nname: report\ndescription: test\n---\n# Report")
        result = self.call("extensionConfirm", **args, token=pre["token"])
        self.assertEqual(result["written"], 1)
        self.assertEqual(dest.read_bytes(), self.skill.read_bytes())
        self.assertEqual(self.call("extensionPreview", **args)["writes"], 0)
        dest.write_text("manual edits")
        self.assertEqual(self.call("extensionPreview", **args)["deliveries"][0]["status"], "blocked")
        self.assertEqual(dest.read_text(), "manual edits")

    def test_scripts_packages_and_secret_values_are_not_installable(self):
        data = self.seed()
        (self.skill.parent / "setup.py").write_text("raise RuntimeError")
        items = self.call("extensions", **self.scope)["items"]
        self.assertFalse(any(i["installable"] for i in items))
        with self.assertRaises(ValueError):
            self.call("extensionPreview", **self.scope, install=True,
                      selected=[data["items"][0]["id"]], targets=[self.keys["zcode"]])
        self.assertNotIn("private-", str(self.call("extensions", **self.scope)))


    def test_dsh_patch_and_workbuddy_team_mcp_export_names_only(self):
        g = self.group()
        from mindferry.extension_scan import inventory
        dsh = next(m for m in g["members"] if m["agent"]=="dsh")
        profile = self.home / ".dsh/profiles/desktop"
        profile.mkdir(parents=True)
        (profile/"cordis.patch.yml").write_text(
            "- insert:\n    - id: test\n      name: '@deepseek-ai/dsh-mcp-client'\n"
            "      config:\n        serverName: tools\n        transport: stdio\n        command: private-test\n")
        rows, _ = inventory(self.home,dsh)
        self.assertEqual([(x["kind"],x["name"]) for x in rows],[("mcp","tools")])
        self.assertNotIn("private-",str(rows))
        work = next(m for m in g["members"] if m["agent"]=="workbuddy")
        path = self.home / ".workbuddy/project-resources/team"
        path.mkdir(parents=True)
        (path/"mcp.json").write_text('{"mcpServers":{"team-server":{"url":"https://private-id"}}}')
        rows, _ = inventory(self.home,work)
        self.assertEqual([x["name"] for x in rows], ["team-server"])
        self.assertNotIn("private-",str(rows))


    def test_project_http_mcp_is_disabled_without_replacing_existing_services(self):
        self.seed()
        conf = self.home / ".codex/config.toml"
        conf.write_text('[mcp_servers.docs]\nurl="https://docs.example.org/mcp"\n'
                        '[mcp_servers.unsafe]\nurl="https://private.example.org/mcp?token=abc"\n')
        items = self.call("extensions", **self.scope)["items"]
        spec = next(i for i in items if i["name"] == "docs")
        self.assertTrue(spec["installable"])
        self.assertFalse(next(i for i in items if i["name"] == "unsafe")["installable"])
        self.assertNotIn("docs.example.org", str(items))
        dest = self.root / ".zcode/config.json"
        dest.parent.mkdir()
        dest.write_text('{"settings":{"keep":1},"mcp":{"servers":{"prior":{"enabled":false}}}}')
        old = dest.read_bytes()
        args = dict(self.scope, selected=[spec["id"]], targets=[self.keys["zcode"]], install=True)
        pre = self.call("extensionPreview", **args)
        self.assertIn("docs.example.org", pre["items"][0]["body"])
        self.assertEqual(dest.read_bytes(), old)
        reply = self.call("extensionConfirm", **args, token=pre["token"])
        self.assertEqual(reply["written"], 1)
        self.assertEqual(Path(reply["deliveries"][0]["backup"]).read_bytes(), old)
        cfg = json.loads(dest.read_bytes())
        self.assertEqual(cfg["settings"], {"keep":1})
        self.assertEqual(cfg["mcp"]["servers"]["docs"], dict(type="http",url="https://docs.example.org/mcp",enabled=False))
        self.assertIn("prior", cfg["mcp"]["servers"])
        self.assertEqual(self.call("extensionPreview", **args)["writes"], 0)

    def test_mcp_never_silently_displaces_compatibility_file(self):
        self.seed()
        (self.home/".codex/config.toml").write_text('[mcp_servers.docs]\nurl="https://docs.example.org/mcp"\n')
        compat = self.root / ".agents/mcp.json"
        compat.parent.mkdir(parents=True)
        compat.write_text('{"mcpServers":{"keep":{"command":"run"}}}')
        spec = next(i for i in self.call("extensions", **self.scope)["items"] if i["name"] == "docs")
        plan = self.call("extensionPreview", **self.scope, install=True, selected=[spec["id"]],
                         targets=[self.keys["zcode"]])
        self.assertEqual(plan["deliveries"][0]["status"], "blocked")
        self.assertFalse((self.root/".zcode/config.json").exists())


    def test_zcode_to_codex_preserves_toml_and_blocks_credential_config(self):
        self.seed()
        config = self.home / ".zcode/cli/config.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps({"mcp":{"servers":{
            "docs":{"type":"http","url":"https://docs.example.org/mcp"},
            "secret":{"type":"http","url":"https://restricted.org","headers":{"token":"private-token"}}
        }}}))
        t = self.root / ".codex/config.toml"
        t.parent.mkdir()
        t.write_text('# keep\n[other]\nvalue=12\n')
        scope = dict(self.scope, member=self.keys["zcode"])
        items = self.call("extensions", **scope)["items"]
        self.assertNotIn("private-token",str(items))
        self.assertFalse(next(i for i in items if i["name"]=="secret")["installable"])
        args = dict(scope, targets=[self.keys["codex"]], install=True,
                    selected=[next(i["id"] for i in items if i["name"]=="docs")])
        pre = self.call("extensionPreview", **args)
        self.assertEqual(self.call("extensionConfirm", **args, token=pre["token"])["written"],1)
        import tomllib
        cfg = tomllib.loads(t.read_text())
        self.assertEqual(cfg["other"]["value"],12)
        self.assertFalse(cfg["mcp_servers"]["docs"]["enabled"])
        self.assertIn("# keep", t.read_text())
