import os
import subprocess
import sys

from astro_media_helper.launcher import launch_detached


def test_detached_child_logs_and_exits(paths, monkeypatch):
    processes = []
    original = subprocess.Popen

    def capture(*args, **kwargs):
        if os.name != "nt":
            assert kwargs["start_new_session"] is True
        assert kwargs["stdin"] == subprocess.DEVNULL
        process = original(*args, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(subprocess, "Popen", capture)
    pid, log = launch_detached(["--help"], paths)
    assert pid == processes[0].pid
    assert processes[0].wait(timeout=15) == 0
    assert "--detach" in log.read_text()


def test_gui_close_terminates_process(tmp_path):
    environment = dict(os.environ, XDG_DATA_HOME=str(tmp_path), QT_QPA_PLATFORM="offscreen")
    code = """
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QTimer
from pathlib import Path
import sys
import astro_media_helper.app as application
from astro_media_helper.storage import AppPaths
app = QApplication([])
Window = application.MainWindow
application.MainWindow = lambda **kwargs: Window(AppPaths(Path(sys.argv[1])), restore=False)
QTimer.singleShot(100, app.closeAllWindows)
raise SystemExit(application.main([]))
"""
    result = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path)],
        env=environment,
        capture_output=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr.decode()
