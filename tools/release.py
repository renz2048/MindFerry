"""Stage, sign and index MindFerry release assets for Tauri's native updater."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tomllib
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "release-assets"
BUNDLES = ROOT / "src-tauri/target/release/bundle"
FORMATS = {
    "windows": {"nsis": "exe"},
    "linux": {"deb": "deb", "rpm": "rpm", "appimage": "AppImage"},
    "darwin": {"dmg": "dmg", "app": "app.tar.gz"},
}
ARCHES = {"windows": ("x86_64",), "linux": ("x86_64", "aarch64"), "darwin": ("x86_64", "aarch64")}


def version():
    configs = [json.loads((ROOT / path).read_text(encoding="utf-8"))
               for path in ("package.json", "src-tauri/tauri.conf.json", "package-lock.json")]
    cargo = tomllib.loads((ROOT / "src-tauri/Cargo.toml").read_text(encoding="utf-8"))
    versions = {cfg["version"] for cfg in configs} | {cargo["package"]["version"]}
    if len(versions) != 1 or not re.fullmatch(r"\d+\.\d+\.\d+", configs[0]["version"]):
        raise ValueError(f"Release versions must match: {versions}")
    return configs[0]["version"]


def filename(os_name, arch, suffix):
    return f"MindFerry-{version()}-{os_name}-{arch}.{suffix}"


def expect_one(folder, pattern):
    files = list(folder.glob(pattern))
    if len(files) != 1:
        raise ValueError(f"Expected exactly one {pattern} in {folder}, found {files}")
    return files[0]


def stage(os_name, arch):
    actual = {"amd64": "x86_64", "arm64": "aarch64"}.get(platform.machine().lower(), platform.machine().lower())
    if actual != arch or platform.system().lower() != os_name or arch not in ARCHES[os_name]:
        raise ValueError(f"Runner architecture mismatch: {platform.system()} {actual}")
    ASSETS.mkdir(exist_ok=True)
    for kind, ext in FORMATS[os_name].items():
        dest = ASSETS / filename(os_name, arch, ext)
        if kind == "app":
            app = expect_one(BUNDLES / "macos", "*.app")
            if not (app / "Contents/MacOS/mindferry-adapter").is_file():
                raise ValueError("Missing macOS adapter")
            subprocess.run(["tar", "-czf", str(dest), "-C", str(app.parent), app.name],
                           check=True, env=dict(os.environ, COPYFILE_DISABLE="1"))
        else:
            shutil.copy2(expect_one(BUNDLES / kind, "*." + ext), dest)
        print(dest.name)


def packages(folder):
    for os_name, arches in ARCHES.items():
        for arch in arches:
            for kind, ext in FORMATS[os_name].items():
                file = folder / filename(os_name, arch, ext)
                if not file.is_file() or not file.stat().st_size:
                    raise ValueError(f"Missing package: {file.name}")
                yield os_name, arch, kind, file


def sign(file):
    cli = ROOT / "node_modules/@tauri-apps/cli/tauri.js"
    env = os.environ.copy()
    if "TAURI_SIGNING_PRIVATE_KEY" in env:
        env["TAURI_SIGNING_PRIVATE_KEY"] = env["TAURI_SIGNING_PRIVATE_KEY"].strip()
    env.setdefault("TAURI_SIGNING_PRIVATE_KEY_PASSWORD", "")
    subprocess.run(["node", str(cli), "signer", "sign", "--app-version", version(), str(file)],
                   env=env, check=True, stdout=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    return Path(str(file) + ".sig").read_text(encoding="ascii").strip()


def manifest(folder, repository, signer=sign):
    ver = version()
    config = json.loads((ROOT / "src-tauri/tauri.conf.json").read_text(encoding="utf-8"))
    updater = config["plugins"]["updater"]
    expected = f"https://github.com/{repository}/releases/latest/download/latest.json"
    if updater["endpoints"] != [expected]:
        raise ValueError("Updater endpoint must point at the publishing repository")
    key = base64.b64decode(base64.b64decode(updater["pubkey"]).splitlines()[1])
    files = list(packages(folder))
    platforms = {}
    for os_name, arch, kind, file in files:
        if kind == "dmg":
            continue
        signature = signer(file)
        raw = base64.b64decode(signature).splitlines()
        if len(raw) != 4 or base64.b64decode(raw[1])[2:10] != key[2:10]:
            raise ValueError(f"Signature does not match embedded public key: {file.name}")
        if f"version:{ver}".encode() not in raw[2].split(b"\t"):
            raise ValueError(f"Signature not bound to {ver}: {file.name}")
        target = f"{os_name}-{arch}"
        record = dict(signature=signature,
                      url=f"https://github.com/{repository}/releases/download/v{ver}/{file.name}")
        platforms[f"{target}-{kind}"] = record
        if kind in {"app", "nsis", "appimage"}:
            platforms[target] = record
    info = dict(version=ver, pub_date=datetime.now(timezone.utc).isoformat(), platforms=platforms)
    (folder / "latest.json").write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
    with (folder / "SHA256SUMS").open("w", encoding="ascii", newline="\n") as out:
        for file in sorted(folder.iterdir()):
            if file.is_file() and file.name != "SHA256SUMS":
                with file.open("rb") as data:
                    print(hashlib.file_digest(data, "sha256").hexdigest(), file.name, sep="  ", file=out)
    return info


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    actions = parser.add_subparsers(required=True, dest="task")
    actions.add_parser("version")
    collect = actions.add_parser("stage")
    collect.add_argument("os", choices=FORMATS)
    collect.add_argument("arch", choices=("x86_64", "aarch64"))
    publish = actions.add_parser("manifest")
    publish.add_argument("repository")
    args = parser.parse_args()
    if args.task == "version":
        print(version())
    elif args.task == "stage":
        stage(args.os, args.arch)
    else:
        manifest(ASSETS, args.repository)
