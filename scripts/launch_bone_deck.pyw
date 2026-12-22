"""One-click silent launcher for Bone Deck (Project Atlas)."""

import ctypes
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

HOST = "127.0.0.1"
PORT = 8765
META_URL = f"http://{HOST}:{PORT}/api/meta"
WORKBENCH_URL = f"http://{HOST}:{PORT}/workbench-c2/"
REPO_ROOT = Path(__file__).resolve().parent.parent
PYTHONW = REPO_ROOT / ".venv" / "Scripts" / "pythonw.exe"
LOG_DIR = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "BoneDeck"
LOG_FILE = LOG_DIR / "server.log"


def is_running(timeout: float = 0.6) -> bool:
    try:
        with urllib.request.urlopen(META_URL, timeout=timeout) as resp:
            return resp.status == 200
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def show_error(message: str) -> None:
    ctypes.windll.user32.MessageBoxW(0, message, "Bone Deck 启动失败", 0x10)


def start_server() -> None:
    if not PYTHONW.is_file():
        show_error(f"未找到虚拟环境解释器：\n{PYTHONW}")
        sys.exit(1)

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_handle = LOG_FILE.open("ab")
    creationflags = (
        getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        | getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
    )
    try:
        subprocess.Popen(
            [
                str(PYTHONW),
                "-c",
                "from atlas.cli import app; app()",
                "serve",
                "--host",
                HOST,
                "--port",
                str(PORT),
                "--no-browser",
            ],
            cwd=str(REPO_ROOT),
            stdin=subprocess.DEVNULL,
            stdout=log_handle,
            stderr=log_handle,
            creationflags=creationflags,
            close_fds=True,
        )
    finally:
        log_handle.close()


def main() -> None:
    if is_running():
        webbrowser.open(WORKBENCH_URL)
        return

    start_server()
    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline:
        if is_running(timeout=0.5):
            webbrowser.open(WORKBENCH_URL)
            return
        time.sleep(0.25)

    show_error(f"Bone Deck 服务启动超时（端口 {PORT} 未响应）。\n请查看日志：{LOG_FILE}")
    sys.exit(1)


if __name__ == "__main__":
    main()
