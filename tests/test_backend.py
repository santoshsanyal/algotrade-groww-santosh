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
                        lambda args, **kw: real_popen([sys.executable, "-c", "import time; time.sleep(30)"], **kw))
    pid = backend.start()
    assert backend.running_pid() == pid
    assert backend.start() == pid           # no second copy
    backend.stop()
    time.sleep(0.3)
    assert backend.running_pid() is None
