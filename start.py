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


def is_watcher(pid: int) -> bool:
    """True only if PID is a live python process. After a reboot Windows can
    reuse the PID in a stale watch.pid for an unrelated process."""
    if sys.platform == "win32":
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, check=False,
        ).stdout.strip()
        if not out.startswith('"'):
            return False
        image = out.split('","')[0].strip('"').lower()
        return image.startswith("python")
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
    if pid and is_watcher(pid):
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
