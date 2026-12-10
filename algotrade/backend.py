"""Start / stop the live collector as a background process (used by the dashboard).
Only one collector runs at a time (tracked with data/collector.pid)."""
from __future__ import annotations

import atexit
import os
import signal
import subprocess
import sys
from pathlib import Path

from .config import CODE, ROOT

DATA = ROOT / "data"
PID = DATA / "collector.pid"
LOG = DATA / "collector.log"


def _alive(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    try:  # reap our own finished child processes so they don't look alive
        if os.waitpid(pid, os.WNOHANG)[0] == pid:
            return False
    except (ChildProcessError, OSError):
        pass
    try:
        os.kill(pid, 0)
    except (OSError, ProcessLookupError):
        return False
    return True


def running_pid() -> int | None:
    try:
        pid = int(PID.read_text().strip())
    except (OSError, ValueError):
        return None
    if _alive(pid):
        return pid
    PID.unlink(missing_ok=True)
    return None


def start() -> int:
    pid = running_pid()
    if pid:
        return pid
    DATA.mkdir(parents=True, exist_ok=True)
    log = open(LOG, "a", buffering=1)
    p = subprocess.Popen([sys.executable, "-u", "-m", "algotrade.live"], cwd=str(CODE), stdout=log,
                         stderr=subprocess.STDOUT, start_new_session=True)
    PID.write_text(str(p.pid))
    atexit.register(stop)   # stop the collector when the dashboard server exits
    return p.pid


def stop() -> None:
    pid = running_pid()
    if pid:
        try:
            os.killpg(pid, signal.SIGTERM)
        except (OSError, ProcessLookupError):
            try:
                os.kill(pid, signal.SIGTERM)
            except (OSError, ProcessLookupError):
                pass
    PID.unlink(missing_ok=True)


def tail(n: int = 40) -> str:
    try:
        lines = LOG.read_text(errors="ignore").splitlines()
    except OSError:
        return ""
    return "\n".join(l for l in lines[-n:] if "NotOpenSSLWarning" not in l and "warnings.warn" not in l)
