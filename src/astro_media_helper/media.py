"""Bounded image operations and revalidated draft-only source mutations."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import uuid
import warnings
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

from .project import (
    HelperError,
    Post,
    Project,
    PublicationGuard,
    collision_path,
    safe_path,
    validate_stem,
)
from .references import ReferenceIndex, ReferenceScanner, normalize_url
from .storage import AppPaths, atomic_json, signature

MAX_PIXELS = 64_000_000
Image.MAX_IMAGE_PIXELS = MAX_PIXELS
EXTENSIONS = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp", "AVIF": ".avif", "GIF": ".gif"}
SUPPORTED_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".avif", ".gif"}
GIF_NOTICE = "GIFs preserve their original animation. The static media preparation/upload commands skip GIFs; publish these files separately at their snippet URLs."
MAX_GIF_BYTES = 64 * 1024 * 1024
MAX_GIF_FRAMES = 2000
MAX_GIF_FRAME_PIXELS = 1_000_000_000


def checked_image(path: Path) -> Image.Image:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            image = Image.open(path)
        if image.format not in EXTENSIONS:
            image.close()
            raise HelperError(
                "Unsupported format. Use JPEG, PNG, WebP, GIF or decoder-supported AVIF."
            )
        if image.width * image.height > MAX_PIXELS:
            image.close()
            raise HelperError("Images over 64 megapixels are not supported.")
        if image.format == "GIF" and path.stat().st_size > MAX_GIF_BYTES:
            image.close()
            raise HelperError("GIF exceeds the 64 MiB resource limit.")
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            frames = getattr(image, "n_frames", 1)
        if image.format == "GIF" and (
            path.stat().st_size > MAX_GIF_BYTES
            or frames > MAX_GIF_FRAMES
            or frames * image.width * image.height > MAX_GIF_FRAME_PIXELS
        ):
            image.close()
            raise HelperError(
                "GIF exceeds the resource limit: 64 MiB, 2,000 frames, or one billion total frame pixels."
            )
        if frames != 1 and image.format != "GIF":
            image.close()
            raise HelperError("Animated images are outside the static media pipeline.")
        return image
    except (
        UnidentifiedImageError,
        OSError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ) as error:
        raise HelperError(
            f"Cannot decode image (AVIF requires an available decoder): {error}"
        ) from error


@dataclass
class ImageInfo:
    format: str
    width: int
    height: int
    size: int
    frames: int = 1

    @property
    def animated(self) -> bool:
        return self.frames > 1


def image_info(path: Path) -> ImageInfo:
    with checked_image(path) as image:
        width, height = image.size
        if image.getexif().get(274) in {5, 6, 7, 8}:
            width, height = height, width
        return ImageInfo(
            image.format or "", width, height, path.stat().st_size, getattr(image, "n_frames", 1)
        )


def preview_image(path: Path, edge: int = 1600) -> Image.Image:
    with checked_image(path) as image:
        # draft() gives JPEG decoders permission to downsample before allocating full pixels.
        image.draft("RGB", (edge, edge))
        image.thumbnail((edge, edge), Image.Resampling.LANCZOS)
        oriented = ImageOps.exif_transpose(image)
        return oriented.convert("RGBA")


class ThumbnailCache:
    def __init__(self, path: Path, max_bytes: int = 128 * 1024 * 1024):
        self.path, self.max_bytes = path, max_bytes

    def thumbnail(self, source: Path) -> Path:
        key = hashlib.sha256(f"{source}:{signature(source)}:192-v1".encode()).hexdigest()
        destination = self.path / (key + ".png")
        if not destination.exists():
            self.path.mkdir(parents=True, exist_ok=True)
            with preview_image(source, 192) as image:
                fd, temp = tempfile.mkstemp(suffix=".png", dir=self.path)
                os.close(fd)
                try:
                    image.save(temp, "PNG")
                    os.replace(temp, destination)
                finally:
                    Path(temp).unlink(missing_ok=True)
            self.evict()
        else:
            destination.touch()
        return destination

    def evict(self):
        files = sorted(self.path.glob("*.png"), key=lambda p: p.stat().st_mtime)
        total = sum(p.stat().st_size for p in files)
        for path in files:
            if total <= self.max_bytes:
                break
            total -= path.stat().st_size
            path.unlink(missing_ok=True)


@dataclass
class MediaEntry:
    path: Path
    url: str
    info: ImageInfo | None
    status: str
    elsewhere: list[str]
    catalog: dict
    stamp: tuple | None
    error: str = ""
    featured: bool = False


def media_folders(project: Project, post: Post, references: ReferenceIndex) -> list[Path]:
    folders = {project.convention_folder(post)}
    current = references.documents.get(post.path)
    if current:
        for occurrence in current.occurrences:
            if occurrence.url.startswith("/images/posts/"):
                folders.add(public_file(project, occurrence.url).parent)
    return sorted(folders, key=str)


def public_file(project: Project, normalized: str) -> Path:
    """Use actual filesystem spelling when a case-folded reference matches uniquely."""
    path = project.public
    for part in normalized.lstrip("/").split("/"):
        candidate = path / part
        if not candidate.exists() and path.is_dir():
            matches = [p for p in path.iterdir() if p.name.casefold() == part.casefold()]
            if len(matches) == 1:
                candidate = matches[0]
        path = candidate
    return path


def inventory(
    project: Project, post: Post, folder: Path, index: ReferenceIndex
) -> list[MediaEntry]:
    try:
        catalog = json.loads((project.root / "src/data/media.json").read_text(encoding="utf-8"))
        if not isinstance(catalog, dict):
            catalog = {}
    except (OSError, ValueError):
        catalog = {}
    folded_catalog = {
        key.casefold(): value for key, value in catalog.items() if isinstance(value, dict)
    }
    current = index.documents.get(post.path)
    used = current.urls if current else set()
    paths = {p for p in folder.iterdir() if p.is_file()} if folder.is_dir() else set()
    # Include missing references, but never expand to a recursive library scan.
    for url in used:
        if url.startswith("/images/"):
            path = public_file(project, url)
            if not path.exists():
                paths.add(path)
    result = []
    for path in sorted(paths, key=lambda p: p.name.casefold()):
        if path.suffix.lower() not in SUPPORTED_SUFFIXES | {
            ".gif",
            ".svg",
            ".bmp",
            ".tif",
            ".tiff",
        }:
            continue
        url = project.public_url(path)
        normalized = normalize_url(url, post.path, project) or url.casefold()
        elsewhere = index.elsewhere(normalized, post.path)
        try:
            info, error = image_info(path), ""
        except (OSError, ValueError) as failure:
            info, error = None, str(failure)
        if not path.exists():
            status = "Missing file"
        elif normalized in used:
            status = "Used in this post"
        elif elsewhere:
            status = "Referenced elsewhere"
        elif index.uncertain:
            status = "Uncertain / needs review"
        else:
            status = "Not referenced in saved post"
        featured = (
            normalize_url(str(post.data.get("featuredImage", "")), post.path, project) == normalized
        )
        result.append(
            MediaEntry(
                path,
                url,
                info,
                status,
                elsewhere,
                folded_catalog.get(normalized, {}),
                signature(path),
                error,
                featured,
            )
        )
    return result


class MediaService:
    def __init__(self, project: Project, paths: AppPaths):
        self.project, self.paths = project, paths
        self.scanner = ReferenceScanner(project)

    def authorize(
        self,
        post: Post,
        folder: Path,
        *,
        source: Path | None = None,
        expected: tuple | None = None,
        deleting: bool = False,
    ) -> ReferenceIndex:
        project = self.project
        safe_path(project.root, post.path)
        if signature(post.path) != post.stamp:
            raise HelperError(
                "The saved post changed since selection. Refresh before changing media."
            )
        guard = PublicationGuard(project)
        heads = {ref: project.git("rev-parse", ref) for ref in guard.refs()}
        evidence = guard.check(post)
        if not evidence.allowed:
            raise HelperError(evidence.reason)
        folder = safe_path(project.root, folder)
        managed_root = project.public / "images/posts"
        if not folder.is_relative_to(managed_root) or folder == managed_root:
            raise HelperError("Choose a managed original folder inside public/images/posts/.")
        index = self.scanner.scan(baselines=True)
        # A new uniquely named file cannot alter existing shared media. Permit this
        # narrow append operation in the unpublished draft's own conventional folder.
        # Uncertainty still blocks cropping, trash, and imports into inferred folders.
        own_refs = index.documents.get(post.path)
        safe_append = (
            source is None
            and not deleting
            and folder == project.convention_folder(post)
            and own_refs is not None
            and not own_refs.uncertain
            and not index.errors
        )
        if index.uncertain and not safe_append:
            details = index.errors or [
                message
                for refs in [*index.documents.values(), *index.baseline]
                for message in refs.uncertain
            ]
            raise HelperError(
                "Ownership needs review; media is locked. "
                + "; ".join(dict.fromkeys(details))[:500]
            )
        known_folders = media_folders(project, post, index)
        if folder not in known_folders:
            raise HelperError("This folder does not belong to the selected draft.")
        prefix = (project.public_url(folder).rstrip("/") + "/").casefold()
        for path, refs in index.documents.items():
            if path != post.path and any(url.startswith(prefix) for url in refs.urls):
                raise HelperError(
                    "Another saved content file references this media folder; ownership is shared."
                )
        if any(url.startswith(prefix) for refs in index.baseline for url in refs.urls):
            raise HelperError(
                "A main/origin/main baseline references this media folder; media is locked."
            )
        if source is not None:
            safe_path(project.root, source)
            if source.parent != folder or not source.is_file():
                raise HelperError("Only originals in the selected draft folder can be changed.")
            if signature(source) != expected:
                raise HelperError("The source image changed since selection. Refresh first.")
            url = normalize_url(project.public_url(source), post.path, project)
            own_refs = index.documents.get(post.path)
            if deleting and own_refs and url in own_refs.urls:
                raise HelperError(
                    "This image is referenced in the saved post. Remove its reference in your editor and Refresh first."
                )
        content = set(project.content_files())
        legacy = project.root / "src/data/wordpress.json"
        if legacy.exists():
            content.add(legacy)
        if (
            content != set(index.stamps)
            or not index.unchanged()
            or signature(post.path) != post.stamp
        ):
            raise HelperError("Content changed during the safety scan. Refresh and retry.")
        if heads != {ref: project.git("rev-parse", ref) for ref in guard.refs()}:
            raise HelperError("Publication baselines changed during the scan. Refresh first.")
        return index

    def _save(
        self,
        post: Post,
        folder: Path,
        stem: str,
        suffix: str,
        writer,
        *,
        source=None,
        expected=None,
    ) -> Path:
        validate_stem(stem)
        self.authorize(post, folder, source=source, expected=expected)
        existed = folder.exists()
        folder.mkdir(parents=True, exist_ok=True)
        destination = collision_path(folder, stem, suffix)
        data_dir = self.paths.project_data(self.project.root)
        data_dir.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".import-", dir=data_dir)
        try:
            os.close(fd)
            writer(Path(temporary))
            # Decoding or copying may take time. Repeat ownership and conflict checks before committing.
            self.authorize(post, folder, source=source, expected=expected)
            with destination.open("xb") as output, Path(temporary).open("rb") as prepared:
                try:
                    shutil.copyfileobj(prepared, output)
                    output.flush()
                    os.fsync(output.fileno())
                except BaseException:
                    output.close()
                    destination.unlink(missing_ok=True)
                    raise
            return destination
        except OSError as error:
            raise HelperError(f"Could not save image: {error}") from error
        finally:
            Path(temporary).unlink(missing_ok=True)
            if not existed:
                try:
                    folder.rmdir()
                except OSError:
                    pass

    def import_file(self, post: Post, folder: Path, source: Path, stem: str) -> Path:
        expected = signature(source)
        with checked_image(source) as image:
            extension = EXTENSIONS[image.format]
            # Validate every frame sequentially, keeping only the current frame decoded.
            work = 0
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                for frame in range(getattr(image, "n_frames", 1)):
                    image.seek(frame)
                    pixels = image.width * image.height
                    work += pixels
                    if pixels > MAX_PIXELS or (
                        image.format == "GIF" and work > MAX_GIF_FRAME_PIXELS
                    ):
                        raise HelperError("Image frames exceed the decoded pixel resource limit.")
                    image.load()

        def copy(destination):
            if signature(source) != expected:
                raise HelperError("The import source changed. Please select it again.")
            shutil.copyfile(source, destination)
            if signature(source) != expected:
                raise HelperError("The import source changed while it was being copied.")

        return self._save(post, folder, stem, extension, copy)

    def paste_image_data(self, post: Post, folder: Path, data: bytes, stem: str) -> Path:
        data_dir = self.paths.project_data(self.project.root)
        data_dir.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=data_dir, suffix=".png")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            return self.import_file(post, folder, Path(temporary), stem)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def crop(
        self,
        post: Post,
        folder: Path,
        source: Path,
        expected: tuple,
        box: tuple[int, int, int, int],
        stem: str,
    ) -> Path:
        def writer(destination):
            with checked_image(source) as image:
                if getattr(image, "n_frames", 1) > 1:
                    raise HelperError(
                        "Cropping animated GIFs is not supported; it would discard animation. Use an animation editor."
                    )
                oriented = ImageOps.exif_transpose(image)
                left, top, right, bottom = box
                if not (
                    0 <= left < right <= oriented.width and 0 <= top < bottom <= oriented.height
                ):
                    raise HelperError("The crop selection is outside the original image.")
                with oriented.crop(box) as cropped:
                    cropped.save(destination, "PNG")
                oriented.close()

        return self._save(post, folder, stem, ".png", writer, source=source, expected=expected)

    def trash(self, post: Post, folder: Path, source: Path, expected: tuple) -> Path:
        self.authorize(post, folder, source=source, expected=expected, deleting=True)
        destination = (
            self.paths.project_data(self.project.root)
            / "trash"
            / (datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8])
        )
        destination.mkdir(parents=True)
        backup = destination / source.name
        # Write the receipt first, so an interrupted move still has recovery information.
        atomic_json(
            destination / "receipt.json",
            {"original": str(source), "trashed_at": datetime.now().astimezone().isoformat()},
        )
        self.authorize(post, folder, source=source, expected=expected, deleting=True)
        try:
            shutil.move(str(source), backup)
        except OSError as error:
            raise HelperError(f"Could not move image to application trash: {error}") from error
        return backup


def suggested_stem(path: Path | None = None) -> str:
    if path:
        value = re.sub(r"[^a-z0-9]+", "-", path.stem.lower()).strip("-")
        if value:
            return value[:100].rstrip("-")
    return "image-" + datetime.now().strftime("%Y%m%d-%H%M%S")
