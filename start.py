"""Start the seat watcher independently of the current terminal session."""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parent
PID_FILE = ROOT / "watch.pid"
LOG_FILE = ROOT / "watch.log"

if PID_FILE.exists():
    try:
        pid = int(PID_FILE.read_text())
        os.kill(pid, 0)
    except (ValueError, ProcessLookupError):
        PID_FILE.unlink(missing_ok=True)
    except PermissionError:
        print(f"Process PID {pid} exists. Check {LOG_FILE} before starting another watcher.")
        raise SystemExit(0)
    else:
        print(f"Already running: PID {pid}. Log: {LOG_FILE}")
        raise SystemExit(0)

with LOG_FILE.open("a") as log:
    process = subprocess.Popen(
        [sys.executable, str(ROOT / "watch.py")],
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        stdout=log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
PID_FILE.write_text(str(process.pid))
print(f"Started: PID {process.pid}. Log: {LOG_FILE}")
