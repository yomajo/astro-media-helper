import json
import os
import subprocess

import pytest
from PIL import Image

from astro_media_helper.project import Project
from astro_media_helper.storage import AppPaths

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def git(root, *args):
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "site"
    root.mkdir()
    for name in (
        "src/content/posts",
        "src/content/pages",
        "src/content/galleries",
        "src/components",
        "src/data",
        "public",
    ):
        (root / name).mkdir(parents=True, exist_ok=True)
    (root / "src/content.config.ts").write_text("// fixture schema", encoding="utf-8")
    (root / "src/components/PostImage.astro").write_text("---\n---\n<figure />", encoding="utf-8")
    (root / "package.json").write_text(
        json.dumps({"scripts": {"media:prepare": "manual-only", "media:upload": "manual-only"}})
    )
    git(root, "init", "-b", "main")
    git(root, "add", ".")
    git(
        root,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "-m",
        "Synthetic baseline",
    )
    return Project(root)


@pytest.fixture
def paths(tmp_path):
    return AppPaths(tmp_path / "appdata")


@pytest.fixture
def draft(project):
    return project.create_post("2026", 'A "quoted" title: 山', "example", "2026-12-07")


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "source.png"
    Image.new("RGBA", (80, 60), (25, 50, 75, 120)).save(path)
    return path


@pytest.fixture
def gif_source(tmp_path):
    path = tmp_path / "animation.gif"
    frames = [Image.new("RGBA", (48, 32), color) for color in ("red", "green", "blue")]
    for frame in frames:
        frame.putpixel((0, 0), (0, 0, 0, 0))
    frames[0].save(
        path, save_all=True, append_images=frames[1:], duration=[80, 160, 240], loop=2, disposal=2
    )
    for frame in frames:
        frame.close()
    return path
