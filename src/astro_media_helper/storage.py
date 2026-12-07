"""Atomic, project-scoped application data; never stored in the Astro checkout."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path

from platformdirs import user_cache_path, user_data_path


class ConflictError(ValueError):
    pass


def signature(path: Path) -> tuple[int, int, int] | None:
    try:
        stat = path.stat()
        return stat.st_mtime_ns, stat.st_size, stat.st_ino
    except FileNotFoundError:
        return None


def atomic_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".writing-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


class JsonStore:
    def __init__(self, path: Path):
        self.path = path
        self.expected = signature(path)
        try:
            self.data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            if not isinstance(self.data, dict):
                raise ValueError(f"Expected a JSON object in {path}")
        except (OSError, ValueError) as error:
            raise ValueError(f"Cannot read application settings: {error}") from error

    def save(self) -> None:
        if signature(self.path) != self.expected:
            raise ConflictError(
                "Application notes changed in another instance. Refresh before saving."
            )
        atomic_json(self.path, self.data)
        self.expected = signature(self.path)


class AppPaths:
    def __init__(self, root: Path | None = None):
        self.data = root or user_data_path("AstroMediaHelper", appauthor=False)
        self.cache = (
            (root / "cache") if root else user_cache_path("AstroMediaHelper", appauthor=False)
        )

    def project_id(self, project: Path) -> str:
        return hashlib.sha256(os.fsencode(project.resolve())).hexdigest()[:24]

    def project_data(self, project: Path) -> Path:
        destination = self.data / "projects" / self.project_id(project)
        if destination.resolve().is_relative_to(project.resolve()):
            raise ValueError("Application data must be outside the website checkout.")
        return destination

    def project_cache(self, project: Path) -> Path:
        destination = self.cache / self.project_id(project)
        if destination.resolve().is_relative_to(project.resolve()):
            raise ValueError("Thumbnail cache must be outside the website checkout.")
        return destination
