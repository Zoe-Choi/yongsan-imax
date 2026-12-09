"""Start the seat watcher independently of the current terminal session."""

import os
import subprocess
import sys
from pathlib import Path

if sys.version_info < (3, 15):
    raise SystemExit(f"Python 3.15+ required (running {sys.version.split()[0]})")

ROOT = Path(__file__).parent
PID_FILE = ROOT / "watch.pid"
LOG_FILE = ROOT / "watch.log"
IS_WINDOWS = sys.platform == "win32"


def is_running(pid: int) -> bool:
    if IS_WINDOWS:
        # os.kill(pid, 0) would terminate the process on Windows.
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True, check=False
        ).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


if PID_FILE.exists():
    try:
        pid = int(PID_FILE.read_text())
    except ValueError:
        pid = None
    if pid and is_running(pid):
        print(f"Already running: PID {pid}. Log: {LOG_FILE}")
        raise SystemExit(0)
    PID_FILE.unlink(missing_ok=True)

detach = (
    {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
    if IS_WINDOWS
    else {"start_new_session": True}
)
with LOG_FILE.open("a", encoding="utf-8") as log:
    process = subprocess.Popen(
        [sys.executable, "-u", str(ROOT / "watch.py")],
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        stdout=log,
        stderr=subprocess.STDOUT,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        **detach,
    )
PID_FILE.write_text(str(process.pid))
print(f"Started: PID {process.pid}. Log: {LOG_FILE}")
