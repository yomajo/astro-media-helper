import pytest
from PIL import Image, ImageSequence

from astro_media_helper import media
from astro_media_helper.media import (
    MediaService,
    ThumbnailCache,
    image_info,
    inventory,
    preview_image,
)
from astro_media_helper.project import HelperError
from astro_media_helper.references import ReferenceScanner, scan_text
from astro_media_helper.snippets import make_snippets
from astro_media_helper.storage import signature


def test_gif_import_preserves_frames_timing_loop_and_transparency(
    project, paths, draft, gif_source
):
    service = MediaService(project, paths)
    folder = project.convention_folder(draft)
    first = service.import_file(draft, folder, gif_source, "animation")
    second = service.import_file(draft, folder, gif_source, "animation")
    assert first.read_bytes() == second.read_bytes() == gif_source.read_bytes()
    assert first.suffix == ".gif" and second.name == "animation-2.gif"
    info = image_info(first)
    assert info.format == "GIF" and info.frames == 3 and info.animated
    assert (info.width, info.height) == (48, 32)
    with Image.open(first) as image:
        assert image.info["loop"] == 2
        assert image.convert("RGBA").getpixel((0, 0))[3] == 0
        assert [frame.info["duration"] for frame in ImageSequence.Iterator(image)] == [80, 160, 240]
    with preview_image(first, 20) as preview:
        assert preview.width <= 20 and preview.height <= 20
    assert ThumbnailCache(paths.project_cache(project.root)).thumbnail(first).exists()
    entries = inventory(project, draft, folder, ReferenceScanner(project).scan())
    assert all(entry.info.frames == 3 for entry in entries)
    with pytest.raises(HelperError, match="discard animation"):
        service.crop(draft, folder, first, signature(first), (0, 0, 10, 10), "crop")
    assert not (folder / "crop.png").exists()
    backup = service.trash(draft, folder, first, signature(first))
    assert backup.read_bytes() == gif_source.read_bytes()


def test_gif_clipboard_bytes_and_content_detection(project, paths, draft, gif_source, tmp_path):
    service = MediaService(project, paths)
    folder = project.convention_folder(draft)
    renamed = tmp_path / "actually.png"
    renamed.write_bytes(gif_source.read_bytes())
    imported = service.import_file(draft, folder, renamed, "actual")
    assert imported.suffix == ".gif"
    pasted = service.paste_image_data(draft, folder, gif_source.read_bytes(), "clipboard")
    assert pasted.suffix == ".gif" and pasted.read_bytes() == gif_source.read_bytes()
    snippets = make_snippets(
        project.public_url(imported),
        draft.path,
        project.root / "src/components/PostImage.astro",
        "",
        "Animation",
    )
    refs = scan_text("---\ndraft: true\n---\n" + snippets.markdown, draft.path, project)
    assert project.public_url(imported) in refs.urls


def test_gif_resource_limits(gif_source, monkeypatch):
    monkeypatch.setattr(media, "MAX_GIF_FRAMES", 2)
    with pytest.raises(HelperError, match="resource limit"):
        image_info(gif_source)


def test_static_gif_can_be_cropped(project, paths, draft, tmp_path):
    path = tmp_path / "still.gif"
    Image.new("RGB", (40, 20), "red").save(path)
    service = MediaService(project, paths)
    folder = project.convention_folder(draft)
    imported = service.import_file(draft, folder, path, "still")
    assert not image_info(imported).animated
    result = service.crop(draft, folder, imported, signature(imported), (0, 0, 10, 10), "crop")
    assert image_info(result).width == 10
