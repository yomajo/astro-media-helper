"""The filesystem integration contract and conservative publication evidence."""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from .storage import signature


class HelperError(ValueError):
    """An actionable error suitable for display in the native UI."""


class StrictLoader(yaml.SafeLoader):
    pass


# YAML 1.1's yes/on must never grant draft write permission.
StrictLoader.yaml_implicit_resolvers = {
    key: [(tag, pattern) for tag, pattern in rules if tag != "tag:yaml.org,2002:bool"]
    for key, rules in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
StrictLoader.add_implicit_resolver(
    "tag:yaml.org,2002:bool", re.compile(r"^(?:true|false)$"), list("tf")
)


def unique_mapping(loader: StrictLoader, node: yaml.MappingNode, deep: bool = False) -> dict:
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in result:
            raise HelperError(f"Duplicate YAML key: {key}")
        result[key] = loader.construct_object(value_node, deep=deep)
    return result


StrictLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, unique_mapping)


def frontmatter(text: str) -> tuple[dict[str, Any], str]:
    match = re.match(r"\A\ufeff?---\r?\n(.*?)\r?\n---(?:\r?\n|$)", text, re.S)
    if not match:
        raise HelperError("Missing or invalid YAML frontmatter")
    try:
        data = yaml.load(match[1], Loader=StrictLoader)
    except (yaml.YAMLError, TypeError) as error:
        raise HelperError(f"Invalid YAML: {error}") from error
    if not isinstance(data, dict):
        raise HelperError("Frontmatter must be a YAML mapping")
    return data, text[match.end() :]


def validate_stem(value: str) -> str:
    if len(value) > 120 or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", value):
        raise HelperError("Use a lowercase filename stem with letters, numbers and single hyphens.")
    if value.upper() in {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(10)),
        *(f"LPT{i}" for i in range(10)),
    }:
        raise HelperError("That filename is reserved on Windows.")
    return value


def safe_path(root: Path, path: Path) -> Path:
    """Check every lexical ancestor, including dangling symlinks, before resolving."""
    root = root.resolve()
    path = Path(os.path.abspath(path))
    try:
        relative = path.relative_to(root)
    except ValueError as error:
        raise HelperError("Path is outside the configured project.") from error
    current = root
    for part in relative.parts:
        current /= part
        if current.is_symlink():
            raise HelperError(f"Symlinks cannot be mutated: {current}")
    if not path.resolve().is_relative_to(root):
        raise HelperError("Resolved path escapes the configured project.")
    return path


def collision_path(folder: Path, stem: str, suffix: str) -> Path:
    validate_stem(stem)
    existing = {p.name.casefold() for p in folder.iterdir()} if folder.exists() else set()
    number = 1
    while True:
        name = f"{stem}{'' if number == 1 else f'-{number}'}{suffix}"
        if name.casefold() not in existing:
            return folder / name
        number += 1


@dataclass
class Post:
    path: Path
    data: dict = field(default_factory=dict)
    body: str = ""
    error: str = ""
    stamp: tuple | None = None

    @classmethod
    def read(cls, path: Path) -> Post:
        try:
            data, body = frontmatter(path.read_text(encoding="utf-8"))
            return cls(path, data, body, stamp=signature(path))
        except (OSError, ValueError) as error:
            return cls(path, error=str(error), stamp=signature(path))

    @property
    def title(self) -> str:
        return str(self.data.get("title", self.path.stem))

    @property
    def draft(self) -> bool:
        return not self.error and self.data.get("draft") is True

    @property
    def status(self) -> str:
        if self.error:
            return "Read-only: invalid frontmatter"
        if self.draft:
            return "Draft (publication check required)"
        if "draft" in self.data and self.data["draft"] is not False:
            return "Read-only: draft must be a boolean"
        return "Published / publishable · read-only"


class Project:
    def __init__(self, root: Path):
        self.root = root.expanduser().resolve()
        self.posts = self.root / "src/content/posts"
        self.public = self.root / "public"
        required = [
            self.posts,
            self.root / "src/content.config.ts",
            self.root / "package.json",
            self.root / "src/components/PostImage.astro",
        ]
        missing = [str(p.relative_to(self.root)) for p in required if not p.exists()]
        if missing:
            raise HelperError("This project is missing: " + ", ".join(missing))
        for path in required:
            safe_path(self.root, path)
        try:
            package = json.loads((self.root / "package.json").read_text(encoding="utf-8"))
            self.scripts = package.get("scripts", {})
        except (OSError, ValueError) as error:
            raise HelperError(f"Cannot read package.json: {error}") from error

    def discover(self) -> list[Post]:
        return sorted(
            (
                Post.read(p)
                for p in self.posts.rglob("*")
                if p.suffix.lower() in {".md", ".mdx"} and not p.is_symlink()
            ),
            key=lambda p: p.path.as_posix(),
            reverse=True,
        )

    def content_files(self) -> list[Path]:
        base = self.root / "src/content"
        return sorted(
            p
            for kind in ("posts", "pages", "galleries")
            for p in (base / kind).rglob("*")
            if p.suffix.lower() in {".md", ".mdx"} and p.is_file()
        )

    def public_url(self, file: Path) -> str:
        try:
            return "/" + file.relative_to(self.public).as_posix()
        except ValueError as error:
            raise HelperError("Only files inside public/ can be used in image snippets.") from error

    def convention_folder(self, post: Post) -> Path:
        return self.public / "images/posts" / post.path.relative_to(self.posts).with_suffix("")

    def create_post(
        self,
        year: str,
        title: str,
        stem: str,
        post_date: str,
        url: str = "",
        extension: str = ".md",
    ) -> Post:
        if not re.fullmatch(r"[12]\d{3}", year):
            raise HelperError("Choose a four-digit year between 1000 and 2999.")
        validate_stem(stem)
        if not title.strip():
            raise HelperError("Enter a title.")
        try:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", post_date):
                raise ValueError("ISO date required")
            date.fromisoformat(post_date)
        except ValueError as error:
            raise HelperError("Use a valid ISO date: YYYY-MM-DD.") from error
        if extension not in {".md", ".mdx"}:
            raise HelperError("Choose Markdown or MDX.")
        if url and (
            not re.fullmatch(r"/(?:[^/\s?#\\]+/)+", url)
            or any(p in {".", ".."} for p in url.split("/"))
        ):
            raise HelperError(
                "An explicit URL must look like /posts/example/ without traversal or query strings."
            )
        post_path = safe_path(self.root, self.posts / year / (stem + extension))
        media = safe_path(self.root, self.public / "images/posts" / year / stem)
        # A Markdown/MDX twin has the same Astro content ID.
        if post_path.parent.exists() and any(
            p.stem.casefold() == stem.casefold() for p in post_path.parent.iterdir()
        ):
            raise HelperError("A post with this stem already exists (case-insensitive check).")
        if media.parent.exists() and any(
            p.name.casefold() == stem.casefold() for p in media.parent.iterdir()
        ):
            raise HelperError("The matching media directory already exists. Choose another stem.")
        data = {
            "title": title.strip(),
            "date": post_date,
            "description": "",
            "categories": [],
            "tags": [],
            "draft": True,
            "devExcluded": False,
            "toc": False,
            "inclSubEmailForm": True,
        }
        if url:
            data["path"] = url
        scaffold = (
            "---\n"
            + yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
            + "---\n\n## Introduction\n\n"
        )
        created_dirs = []
        created_file = False
        try:
            for directory in (post_path.parent, media):
                missing = []
                current = directory
                while not current.exists():
                    missing.append(current)
                    current = current.parent
                for current in reversed(missing):
                    current.mkdir()
                    created_dirs.append(current)
            with post_path.open("x", encoding="utf-8", newline="\n") as handle:
                created_file = True
                handle.write(scaffold)
            return Post.read(post_path)
        except OSError as error:
            if created_file:
                post_path.unlink(missing_ok=True)
            for directory in reversed(created_dirs):
                try:
                    directory.rmdir()
                except OSError:
                    pass
            raise HelperError(
                f"Draft creation failed; new empty scaffolding rolled back: {error}"
            ) from error

    def git(self, *args: str, optional: bool = False) -> str:
        try:
            result = subprocess.run(
                ["git", "-c", "core.quotepath=false", "-C", str(self.root), *args],
                capture_output=True,
                timeout=20,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise HelperError(
                "Git publication evidence is unavailable; media is locked."
            ) from error
        if result.returncode:
            if optional:
                return ""
            raise HelperError("Cannot inspect Git publication evidence; media is locked.")
        return result.stdout.decode("utf-8", errors="strict").strip("\n")

    def branch(self) -> str:
        try:
            return self.git("branch", "--show-current", optional=True) or "detached / unavailable"
        except (HelperError, UnicodeError):
            return "unavailable"


@dataclass
class Evidence:
    allowed: bool
    reason: str
    warning: str = (
        "Local main/origin/main evidence only; remote state may be stale. No fetch is performed."
    )


class PublicationGuard:
    def __init__(self, project: Project):
        self.project = project

    def refs(self) -> list[str]:
        project = self.project
        if project.git("rev-parse", "--is-shallow-repository") == "true":
            raise HelperError(
                "Publication history is incomplete in a shallow checkout; media is locked."
            )
        top = project.git("rev-parse", "--show-toplevel")
        if Path(top).resolve() != project.root:
            raise HelperError(
                "The selected folder is not the Git repository root; media is locked."
            )
        refs = project.git(
            "for-each-ref", "--format=%(refname)", "refs/heads/main", "refs/remotes/origin/main"
        ).splitlines()
        if not refs:
            raise HelperError(
                "No local main or origin/main baseline is available. Media is locked."
            )
        return refs

    def check(self, post: Post) -> Evidence:
        current = Post.read(safe_path(self.project.root, post.path))
        if not current.draft:
            return Evidence(
                False, current.error or "Media changes require literal YAML draft: true."
            )
        try:
            relative = post.path.relative_to(self.project.root).as_posix()
            for ref in self.refs():
                # --follow includes former names; a published ancestor locks a reverted draft.
                history = self.project.git(
                    "log",
                    "--follow",
                    "--format=%H",
                    "--name-only",
                    "--max-count=513",
                    ref,
                    "--",
                    relative,
                )
                commit = ""
                revisions = 0
                for line in history.splitlines():
                    if re.fullmatch(r"[a-f0-9]{40,64}", line):
                        commit = line
                        revisions += 1
                        if revisions > 512:
                            raise HelperError(
                                "Publication history exceeds the inspection limit; media is locked."
                            )
                    elif line and commit:
                        text = self.project.git("show", f"{commit}:{line}", optional=True)
                        if not text:
                            continue
                        data, _ = frontmatter(text)
                        if data.get("draft") is not True and data.get("devExcluded") is not True:
                            return Evidence(
                                False,
                                "A main/origin/main ancestor contains a publishable version of this post.",
                            )
            return Evidence(
                True, "Draft; no published version found in available main/origin/main history."
            )
        except (HelperError, ValueError, UnicodeError) as error:
            return Evidence(False, str(error))

    def baselines(self) -> list[tuple[str, Path, str]]:
        """All reachable content revisions, including removed links and former filenames.

        Read blobs in a bounded Git batch, avoiding one process per historical file.
        No checkout, fetch, script execution, or Git mutation is involved.
        """
        project = self.project
        refs = self.refs()
        history = project.git(
            "log",
            "--format=%H",
            "--max-count=4097",
            *refs,
            "--",
            "src/content",
            "src/data/wordpress.json",
        )
        if len(history.splitlines()) > 4096:
            raise HelperError("Publication history exceeds the safety scan limit.")
        records = project.git(
            "log",
            "--full-history",
            "-m",
            "--raw",
            "--no-renames",
            "--no-abbrev",
            "--format=",
            "-z",
            *refs,
            "--",
            "src/content",
            "src/data/wordpress.json",
        ).split("\0")
        revisions = set()
        position = 0
        while position < len(records):
            header = records[position].strip()
            position += 1
            if not header:
                continue
            fields = header.split()
            if len(fields) != 5 or not fields[0].startswith(":") or position >= len(records):
                raise HelperError("Cannot interpret historical content paths; media is locked.")
            name = records[position]
            position += 1
            if not name.endswith((".md", ".mdx")) and name != "src/data/wordpress.json":
                continue
            for oid in fields[2:4]:
                if oid.strip("0"):
                    revisions.add((name, oid))
        if len(revisions) > 5000:
            raise HelperError("Historical content exceeds the 5,000-revision scan limit.")
        oids = sorted({oid for _, oid in revisions})
        if not oids:
            return []

        def batch(argument):
            try:
                result = subprocess.run(
                    ["git", "-C", str(project.root), "cat-file", argument],
                    input=("\n".join(oids) + "\n").encode("ascii"),
                    capture_output=True,
                    timeout=30,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired) as error:
                raise HelperError("Historical content could not be inspected.") from error
            if result.returncode:
                raise HelperError("Historical content could not be inspected.")
            return result.stdout

        size = 0
        for line in batch("--batch-check").decode("ascii").splitlines():
            fields = line.split()
            if len(fields) != 3 or fields[1] != "blob":
                raise HelperError("A historical content object is unavailable.")
            size += int(fields[2])
        if size > 64 * 1024 * 1024:
            raise HelperError("Historical text exceeds the 64 MiB safety scan limit.")
        stream = io.BytesIO(batch("--batch"))
        texts = {}
        for oid in oids:
            fields = stream.readline().decode("ascii").split()
            if len(fields) != 3 or fields[0] != oid or fields[1] != "blob":
                raise HelperError("A historical content object is unavailable.")
            texts[oid] = stream.read(int(fields[2])).decode("utf-8")
            if stream.read(1) != b"\n":
                raise HelperError("Historical text could not be decoded safely.")
        return [(oid, project.root / name, texts[oid]) for name, oid in sorted(revisions)]
