import pytest
from conftest import git

from astro_media_helper.project import HelperError, Post, PublicationGuard, frontmatter, safe_path


def test_scaffold_and_duplicate_guard(project, draft):
    assert draft.draft
    assert draft.data["date"] == "2026-12-07"
    assert draft.data["title"] == 'A "quoted" title: 山'
    assert "featuredImage" not in draft.data
    assert project.convention_folder(draft).is_dir()
    assert PublicationGuard(project).check(draft).allowed
    with pytest.raises(HelperError, match="already exists"):
        project.create_post("2026", "Collision", "example", "2026-12-07", extension=".mdx")


@pytest.mark.parametrize(
    "flag",
    [
        "",
        "draft: false\n",
        'draft: "true"\n',
        "draft: yes\n",
        "draft: on\n",
        "draft: 1\n",
        "draft: true\ndraft: false\n",
    ],
)
def test_only_literal_true_is_writable(project, draft, flag):
    draft.path.write_text("---\ntitle: Test\n" + flag + "---\n")
    assert not PublicationGuard(project).check(Post.read(draft.path)).allowed


@pytest.mark.parametrize(
    "stem", ["../escape", "con", "aux", "com1", "Bad", "two--hyphens", "a/b", "a\\b", "a.b"]
)
def test_invalid_names(project, stem):
    with pytest.raises(HelperError):
        project.create_post("2026", "Test", stem, "2026-12-07")


def test_published_history_stays_locked(project, draft):
    draft.path.write_text(draft.path.read_text().replace("draft: true", "draft: false"))
    git(project.root, "add", str(draft.path))
    git(
        project.root,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "-m",
        "Publish",
    )
    draft.path.write_text(draft.path.read_text().replace("draft: false", "draft: true"))
    git(project.root, "checkout", "-b", "new-draft-branch")
    evidence = PublicationGuard(project).check(Post.read(draft.path))
    assert not evidence.allowed
    assert "publishable" in evidence.reason


def test_missing_baseline_locks(project, draft):
    git(project.root, "branch", "-m", "work")
    assert not PublicationGuard(project).check(draft).allowed


def test_case_collision_and_symlink(project, tmp_path):
    year = project.posts / "2026"
    year.mkdir()
    (year / "EXAMPLE.mdx").write_text("existing")
    with pytest.raises(HelperError, match="already exists"):
        project.create_post("2026", "Test", "example", "2026-12-07")
    link = project.public / "images"
    link.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(HelperError, match="Symlinks"):
        safe_path(project.root, link / "outside.png")


def test_creation_rolls_back_empty_scaffold(project, monkeypatch):
    from pathlib import Path

    original = Path.open

    def failing_open(path, *args, **kwargs):
        if args and args[0] == "x":
            raise PermissionError("simulated write failure")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", failing_open)
    with pytest.raises(HelperError, match="rolled back"):
        project.create_post("2027", "Test", "rollback", "2026-12-07")
    assert not (project.posts / "2027").exists()
    assert not (project.public / "images").exists()


def test_duplicate_yaml_is_invalid():
    with pytest.raises(HelperError, match="Duplicate"):
        frontmatter("---\ndraft: true\ndraft: false\n---\n")
