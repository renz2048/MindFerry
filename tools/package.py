"""Ship just the local adapters alongside the WebView executable."""
from pathlib import Path
import sys
import zipfile

root = Path(__file__).resolve().parents[1]
with zipfile.ZipFile(sys.argv[1], "w", zipfile.ZIP_DEFLATED) as target:
    for name in ("__init__", "bridge", "sources", "native", "sidebar", "devices", "remote", "transfer",
                 "transport", "device_worker", "groups", "catalog", "antigravity", "transcripts", "wsl_sync",
                 "wsl_local", "wsl_continue", "wsl_reader", "codex_app", "mindhub", "hub_import", "hub_memory",
                 "sync_engine", "native_sync", "conversation_store", "extensions", "extension_scan",
                 "antigravity_extensions"):
        path = root / "mindferry" / (name + ".py")
        target.write(path, path.relative_to(root))
    target.writestr("__main__.py", "from mindferry.transfer import main\nmain()\n")
