"""Build and smoke-test a native adapter on the same architecture as Tauri."""
import json
import os
import subprocess
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
host = next(line.split(": ", 1)[1] for line in subprocess.check_output(
    ["rustc", "-vV"], text=True).splitlines() if line.startswith("host: "))
name = "mindferry-adapter-" + host
binary_dir = root / "src-tauri/binaries"
work = root / ".local/freeze"
work.mkdir(parents=True, exist_ok=True)
subprocess.run([sys.executable, "-m", "PyInstaller", "--onefile", "--noconfirm",
                "--clean", "--noupx", "--log-level", "WARN", "--name", name,
                "--add-data", str(root / "mindferry/*.py") + ":mindferry",
                "--paths", str(root), "--distpath", str(binary_dir),
                "--specpath", str(work), "--workpath", str(work / "build"),
                str(root / "tools/adapter.py")], cwd=root, check=True)
exe = binary_dir / (name + (".exe" if os.name == "nt" else ""))
# Point the test at an empty home, never the builder's conversation store.
test_home = work / "empty"
test_home.mkdir(exist_ok=True)
env = dict(os.environ, USERPROFILE=str(test_home), HOME=str(test_home))
result = subprocess.run([exe], input=b'{"origin":"codex","action":"projects"}',
                        env=env, capture_output=True, timeout=60, check=True)
if "error" not in json.loads(result.stdout):
    raise RuntimeError("The isolated adapter did not report the missing profile")
print("Built adapter for", host)
