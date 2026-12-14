"""Double-click to launch MindFerry on Windows."""
import os
from pathlib import Path
from tkinter import messagebox

from mindferry.bridge import Bridge
from mindferry.desktop import run


if __name__ == "__main__":
    try:
        run(Bridge(Path(__file__).resolve().parent, codex_home=os.getenv("CODEX_HOME"),
                   zcode_home=os.getenv("ZCODE_HOME")))
    except Exception as exc:
        messagebox.showerror("MindFerry 启动失败", str(exc))
