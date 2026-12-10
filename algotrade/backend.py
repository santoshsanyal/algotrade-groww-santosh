"""Start / stop the live collector as a background process (used by the dashboard).
Only one collector runs at a time (tracked with data/collector.pid, checked against the real process so a
stale PID left by a reboot is never mistaken for the collector, and never signalled)."""
from __future__ import annotations

import atexit
import os
import signal
import subprocess
import sys

from .config import CODE, ROOT

DATA = ROOT / "data"
PID = DATA / "collector.pid"
LOG = DATA / "collector.log"
LOG_ROTATE_BYTES = 5_000_000
_atexit_registered = False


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
    except PermissionError:
        return True          # exists, but belongs to someone else
    except (OSError, ProcessLookupError):
        return False
    return True


def _command(pid: int) -> str | None:
    """The process's command line, or None if it can't be read (no ps / no /proc)."""
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return f.read().replace(b"\0", b" ").decode(errors="ignore")
    except OSError:
        pass
    try:
        r = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True, timeout=5)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return None


def is_collector(pid: int) -> bool:
    """True if pid is alive and is this tool's collector (python -m algotrade.live)."""
    if not _alive(pid):
        return False
    cmd = _command(pid)
    return True if cmd is None else "algotrade.live" in cmd


def running_pid() -> int | None:
    try:
        pid = int(PID.read_text().strip())
    except (OSError, ValueError):
        return None
    if is_collector(pid):
        return pid
    PID.unlink(missing_ok=True)
    return None


def rotate_log(limit: int = LOG_ROTATE_BYTES) -> None:
    try:
        if LOG.stat().st_size > limit:
            os.replace(LOG, LOG.parent / (LOG.name + ".1"))
    except OSError:
        pass


def start() -> int:
    global _atexit_registered
    pid = running_pid()
    if pid:
        return pid
    DATA.mkdir(parents=True, exist_ok=True)
    rotate_log()
    with open(LOG, "a", buffering=1) as log:
        p = subprocess.Popen([sys.executable, "-u", "-m", "algotrade.live"], cwd=str(CODE), stdout=log,
                             stderr=subprocess.STDOUT, start_new_session=True)
    PID.write_text(str(p.pid))
    if not _atexit_registered:
        atexit.register(stop)   # stop the collector when the dashboard server exits
        _atexit_registered = True
    return p.pid


def stop() -> None:
    pid = running_pid()      # only ever signals a verified collector process
    if pid:
        try:
            os.killpg(pid, signal.SIGTERM)
        except (OSError, ProcessLookupError):
            try:
                os.kill(pid, signal.SIGTERM)
            except (OSError, ProcessLookupError):
                pass
        for _ in range(30):  # wait up to 3 s so a restart doesn't overlap the old process
            if not _alive(pid):
                break
            import time

            time.sleep(0.1)
    PID.unlink(missing_ok=True)


def tail(n: int = 40) -> str:
    from .logview import tail_lines

    return "\n".join(l for l in tail_lines(LOG, n) if "NotOpenSSLWarning" not in l and "warnings.warn" not in l)
