"""Stop the seat watcher; leave the Chrome window available."""

import os
import signal
from pathlib import Path

PID_FILE = Path(__file__).parent / "watch.pid"
if not PID_FILE.exists():
    print("Watcher is not running.")
    raise SystemExit(0)

pid = int(PID_FILE.read_text())
try:
    os.kill(pid, signal.SIGTERM)
except ProcessLookupError:
    pass
PID_FILE.unlink(missing_ok=True)
print(f"Stopped watcher PID {pid}. Chrome stays open.")
