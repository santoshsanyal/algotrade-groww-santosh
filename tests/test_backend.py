import sys
import time

from algotrade import backend


def test_start_stop_single_instance(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "DATA", tmp_path)
    monkeypatch.setattr(backend, "PID", tmp_path / "collector.pid")
    monkeypatch.setattr(backend, "LOG", tmp_path / "collector.log")
    # run a harmless long sleep instead of the real collector
    real_popen = backend.subprocess.Popen
    monkeypatch.setattr(backend.subprocess, "Popen",
                        lambda args, **kw: real_popen([sys.executable, "-c", "import time; time.sleep(30)",
                                                       "algotrade.live"], **kw))
    pid = backend.start()
    assert backend.running_pid() == pid
    assert backend.start() == pid           # no second copy
    backend.stop()
    time.sleep(0.3)
    assert backend.running_pid() is None


def test_stale_pid_of_another_program_is_never_signalled(tmp_path, monkeypatch):
    """After a reboot the old PID may belong to some other program: it must not be treated as the collector."""
    import subprocess
    monkeypatch.setattr(backend, "DATA", tmp_path)
    monkeypatch.setattr(backend, "PID", tmp_path / "collector.pid")
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        (tmp_path / "collector.pid").write_text(str(other.pid))
        assert backend.running_pid() is None
        backend.stop()
        time.sleep(0.2)
        assert other.poll() is None          # still running: not killed
    finally:
        other.kill()
        other.wait()


def test_log_tail_reads_only_the_end(tmp_path):
    from algotrade.logview import load, tail_lines
    p = tmp_path / "big.log"
    with open(p, "w") as f:
        for i in range(200_000):
            f.write(f"2026-12-10 10:00:00,000 INFO line {i}\n")
    assert tail_lines(p, 3)[-1].endswith("line 199999")
    df = load({"Collector": p}, max_lines=50)
    assert len(df) == 50 and df["message"].iloc[0] == "line 199999"
