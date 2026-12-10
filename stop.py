"""Stop the seat watcher; leave the Chrome window available."""

import os
import signal
import subprocess
import sys
from pathlib import Path

PID_FILE = Path(__file__).parent / "watch.pid"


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


if not PID_FILE.exists():
    print("Watcher is not running.")
    raise SystemExit(0)

pid = int(PID_FILE.read_text())
if not is_watcher(pid):
    PID_FILE.unlink(missing_ok=True)
    print("Watcher is not running (stale PID file removed).")
    raise SystemExit(0)
if sys.platform == "win32":
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False)
else:
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
PID_FILE.unlink(missing_ok=True)
print(f"Stopped watcher PID {pid}. Chrome stays open.")
