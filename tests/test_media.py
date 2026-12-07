import json

import pytest
from conftest import git
from PIL import Image

from astro_media_helper.media import (
    MediaService,
    checked_image,
    image_info,
    inventory,
    preview_image,
)
from astro_media_helper.project import HelperError, Post
from astro_media_helper.references import ReferenceScanner
from astro_media_helper.storage import JsonStore, signature


def test_import_collision_bytes_transparency_and_crop(project, paths, draft, source):
    service = MediaService(project, paths)
    folder = project.convention_folder(draft)
    first = service.import_file(draft, folder, source, "screenshot")
    second = service.import_file(draft, folder, source, "screenshot")
    assert first.name == "screenshot.png" and second.name == "screenshot-2.png"
    assert first.read_bytes() == second.read_bytes() == source.read_bytes()
    assert image_info(first).width == 80
    cropped = service.crop(
        draft, folder, first, signature(first), (10, 10, 40, 35), "screenshot-crop"
    )
    with Image.open(cropped) as image:
        assert image.size == (30, 25)
        assert image.getpixel((0, 0)) == (25, 50, 75, 120)
    assert first.read_bytes() == source.read_bytes()


def test_exif_orientation_crop(project, paths, draft, tmp_path):
    source = tmp_path / "rotated.jpg"
    image = Image.new("RGB", (40, 20), "red")
    exif = Image.Exif()
    exif[274] = 6
    image.save(source, exif=exif)
    service = MediaService(project, paths)
    folder = project.convention_folder(draft)
    imported = service.import_file(draft, folder, source, "rotated")
    info = image_info(imported)
    assert (info.width, info.height) == (20, 40)
    with preview_image(imported) as preview:
        assert preview.size == (20, 40)
    cropped = service.crop(
        draft, folder, imported, signature(imported), (0, 10, 20, 30), "rotated-crop"
    )
    with Image.open(cropped) as result:
        assert result.size == (20, 20)
        assert result.getexif().get(274) is None


def test_delete_rechecks_saved_refs_and_trash_receipt(project, paths, draft, source):
    service = MediaService(project, paths)
    folder = project.convention_folder(draft)
    imported = service.import_file(draft, folder, source, "test")
    draft.path.write_text(draft.path.read_text() + f"![used]({project.public_url(imported)})\n")
    with pytest.raises(HelperError, match="changed"):
        service.trash(draft, folder, imported, signature(imported))
    current = Post.read(draft.path)
    with pytest.raises(HelperError, match="referenced in the saved post"):
        service.trash(current, folder, imported, signature(imported))
    draft.path.write_text(draft.path.read_text().split("![used]")[0])
    backup = service.trash(Post.read(draft.path), folder, imported, signature(imported))
    assert not imported.exists() and backup.read_bytes() == source.read_bytes()
    assert not backup.is_relative_to(project.root)
    assert json.loads((backup.parent / "receipt.json").read_text())["original"] == str(imported)


def test_unrelated_uncertainty_allows_new_files_but_blocks_existing_media_operations(
    project, paths, draft, source
):
    service = MediaService(project, paths)
    folder = project.convention_folder(draft)
    other = project.root / "src/content/pages/other.md"
    other.write_text("---\ntitle: Other\n---\n![shared](/images/posts/2026/example/test.png)\n")
    with pytest.raises(HelperError, match="shared"):
        service.import_file(draft, folder, source, "new")
    other.unlink()
    dynamic = other.with_suffix(".mdx")
    dynamic.write_text("---\ntitle: Dynamic\n---\n<PostImage src={unknown} />")
    imported = service.import_file(draft, folder, source, "new")
    assert imported.read_bytes() == source.read_bytes()
    again = service.import_file(draft, folder, source, "new")
    assert again.name == "new-2.png"
    with pytest.raises(HelperError, match="needs review"):
        service.trash(draft, folder, imported, signature(imported))
    with pytest.raises(HelperError, match="needs review"):
        service.crop(draft, folder, imported, signature(imported), (0, 0, 10, 10), "crop")


def test_baseline_reference_blocks_even_if_working_reference_removed(project, paths, draft, source):
    other = project.root / "src/content/pages/other.md"
    other.write_text("---\ntitle: Other\n---\n![shared](/images/posts/2026/example/test.png)\n")
    git(project.root, "add", str(other))
    git(
        project.root,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "-m",
        "Published reference",
    )
    other.write_text("---\ntitle: Other\n---\n")
    with pytest.raises(HelperError, match="baseline"):
        MediaService(project, paths).import_file(
            draft, project.convention_folder(draft), source, "test"
        )


def test_invalid_animated_and_mismatched_extensions(project, paths, draft, source, tmp_path):
    service = MediaService(project, paths)
    renamed = tmp_path / "actually.png.jpg"
    renamed.write_bytes(source.read_bytes())
    result = service.import_file(draft, project.convention_folder(draft), renamed, "actual")
    assert result.suffix == ".png"
    fake = tmp_path / "fake.png"
    fake.write_text("not an image")
    with pytest.raises(HelperError):
        checked_image(fake)
    animated = tmp_path / "animated.webp"
    Image.new("RGBA", (10, 10), "red").save(
        animated,
        save_all=True,
        append_images=[Image.new("RGBA", (10, 10), "blue")],
        duration=100,
        loop=0,
    )
    with pytest.raises(HelperError, match="Animated"):
        checked_image(animated)


def test_source_conflict_and_featured_inventory(project, paths, draft, source):
    service = MediaService(project, paths)
    folder = project.convention_folder(draft)
    imported = service.import_file(draft, folder, source, "featured")
    stamp = signature(imported)
    Image.new("RGB", (12, 12)).save(imported)
    with pytest.raises(HelperError, match="changed"):
        service.crop(draft, folder, imported, stamp, (0, 0, 4, 4), "crop")
    draft.path.write_text(
        draft.path.read_text().replace(
            "draft: true", "draft: true\nfeaturedImage: " + project.public_url(imported)
        )
    )
    current = Post.read(draft.path)
    entries = inventory(project, current, folder, ReferenceScanner(project).scan())
    assert entries[0].featured and entries[0].status == "Used in this post"


def test_notes_conflict_is_detected(paths):
    first = JsonStore(paths.data / "notes.json")
    second = JsonStore(first.path)
    first.data["caption"] = "first"
    first.save()
    second.data["caption"] = "second"
    with pytest.raises(ValueError, match="another instance"):
        second.save()


def test_removed_historical_reference_still_locks_media(project, paths, draft, source):
    other = project.root / "src/content/pages/other.md"
    other.write_text("---\ntitle: Other\n---\n![shared](/images/posts/2026/example/old.png)\n")
    git(project.root, "add", str(other))
    git(
        project.root,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "-m",
        "Published reference",
    )
    other.unlink()
    git(project.root, "add", str(other))
    git(
        project.root,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "-m",
        "Remove page",
    )
    with pytest.raises(HelperError, match="baseline"):
        MediaService(project, paths).import_file(
            draft, project.convention_folder(draft), source, "test"
        )


def test_app_trash_cannot_be_in_checkout(project):
    from astro_media_helper.storage import AppPaths

    unsafe = AppPaths(project.public / "local-app-data")
    with pytest.raises(ValueError, match="outside"):
        unsafe.project_data(project.root)
