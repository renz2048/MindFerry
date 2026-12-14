import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

from tools import release
from mindferry import transfer


class ReleaseTests(unittest.TestCase):
    def test_targets(self):
        def sign_fixture(file):
            config = json.loads((release.ROOT / "src-tauri/tauri.conf.json").read_text())
            key = base64.b64decode(config["plugins"]["updater"]["pubkey"]).splitlines()[1]
            return base64.b64encode(b"test\n" + key + b"\nfixture\tversion:" +
                                    release.version().encode() + b"\nfixture\n").decode()

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(ValueError):
                release.manifest(root, "renz2048/MindFerry", sign_fixture)
            for system, arches in release.ARCHES.items():
                for arch in arches:
                    for ext in release.FORMATS[system].values():
                        (root / release.filename(system, arch, ext)).write_bytes(b"fixture")
            data = release.manifest(root, "renz2048/MindFerry", sign_fixture)
            self.assertEqual(len(list(root.glob("MindFerry-*"))), 11)
            platforms = data["platforms"]
            for arch in ["aarch64", "x86_64"]:
                for kind in ["rpm", "deb", "appimage"]:
                    url = platforms[f"linux-{arch}-{kind}"]["url"]
                    self.assertTrue(url.lower().endswith(f"linux-{arch}.{kind}"))
                self.assertTrue(platforms[f"darwin-{arch}"]["url"].endswith(".app.tar.gz"))
            self.assertTrue(platforms["windows-x86_64"]["url"].endswith(".exe"))

    def test_posix_client_detection(self):
        for system in ("darwin", "linux"):
            with patch.object(transfer.sys, "platform", system), patch.object(
                    transfer.subprocess, "run", return_value=SimpleNamespace(
                        stdout="/Applications/Codex.app/Contents/MacOS/Codex\n/usr/bin/other\n")):
                self.assertTrue(transfer.running("codex"))
                self.assertFalse(transfer.running("zcode"))
