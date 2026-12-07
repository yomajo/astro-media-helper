"""Start the GUI independently of its terminal, with an ordinary application lifetime."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from .storage import AppPaths


def launch_detached(arguments: list[str], paths: AppPaths | None = None) -> tuple[int, Path]:
    paths = paths or AppPaths()
    paths.data.mkdir(parents=True, exist_ok=True)
    log_path = paths.data / "application.log"
    # Bound diagnostics across launches without throwing away recent output.
    if log_path.exists() and log_path.stat().st_size > 2 * 1024 * 1024:
        log_path.replace(paths.data / "application.previous.log")
    executable = Path(sys.executable)
    options = (
        {"start_new_session": True}
        if os.name != "nt"
        else {
            "creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
        }
    )
    if os.name == "nt" and executable.with_name("pythonw.exe").exists():
        executable = executable.with_name("pythonw.exe")
    with log_path.open("ab") as log:
        process = subprocess.Popen(
            [str(executable), "-m", "astro_media_helper", *arguments],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            close_fds=True,
            **options,
        )
    return process.pid, log_path
