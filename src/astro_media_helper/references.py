"""Markdown token parsing, HTML inspection, and conservative static MDX analysis."""

from __future__ import annotations

import ast
import html
import json
import posixpath
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

from markdown_it import MarkdownIt
from markdown_it.renderer import RendererHTML

from .project import HelperError, Project, PublicationGuard, frontmatter, safe_path
from .storage import signature


def normalize_url(value: str, document: Path, project: Project) -> str | None:
    value = html.unescape(value.strip()).replace("\\", "/")
    if not value or value.startswith(("data:", "mailto:", "#")):
        return None
    try:
        parsed = urlsplit(value)
        path = unquote(parsed.path)
    except ValueError:
        return None
    if re.match(r"^[a-zA-Z]:/", path):
        return None
    if path.startswith("/public/"):
        path = path[7:]
    elif path.startswith("public/"):
        path = "/" + path[7:]
    elif not path.startswith("/"):
        # A local path is relative to the saved document, not its public route.
        local = Path(posixpath.normpath((document.parent / path).as_posix()))
        try:
            path = "/" + local.relative_to(project.public).as_posix()
        except ValueError:
            return None
    return posixpath.normpath("/" + path.lstrip("/")).casefold()


@dataclass
class Occurrence:
    url: str
    kind: str
    alt: str | None = None
    caption: str = ""
    raw: str = ""


@dataclass
class References:
    occurrences: list[Occurrence] = field(default_factory=list)
    uncertain: list[str] = field(default_factory=list)

    @property
    def urls(self) -> set[str]:
        return {entry.url for entry in self.occurrences}


class HtmlReferences(HTMLParser):
    def __init__(self, add):
        super().__init__(convert_charrefs=True)
        self.add = add
        self.figure: list[Occurrence] | None = None
        self.caption: list[str] | None = None
        self.in_caption = False
        self.ignore = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in {"script", "style", "code", "pre"}:
            self.ignore += 1
        if self.ignore:
            return
        if tag == "figure":
            self.figure, self.caption = [], []
        if tag == "figcaption":
            self.in_caption = True
        for key in ("src", "href", "data-full", "wp_full", "full", "poster"):
            if attrs.get(key):
                alt = attrs.get("alt", attrs.get("caption", "") if tag == "postimage" else None)
                occurrence = self.add(attrs[key], tag, alt, attrs.get("caption", ""))
                if occurrence and self.figure is not None and tag in {"img", "postimage"}:
                    self.figure.append(occurrence)
        if attrs.get("srcset"):
            for candidate in attrs["srcset"].split(","):
                if candidate.strip():
                    self.add(candidate.strip().split()[0], "srcset")

    handle_startendtag = handle_starttag

    def handle_endtag(self, tag):
        if tag in {"script", "style", "code", "pre"} and self.ignore:
            self.ignore -= 1
        if tag == "figcaption":
            self.in_caption = False
        if tag == "figure" and self.figure is not None:
            for occurrence in self.figure:
                occurrence.caption = "".join(self.caption or []).strip()
            self.figure = self.caption = None

    def handle_data(self, data):
        if self.in_caption and self.caption is not None and not self.ignore:
            self.caption.append(data)


STATIC_PROP = re.compile(r"=\s*\{\s*((?:\"(?:[^\"\\]|\\.)*\")|(?:'(?:[^'\\]|\\.)*'))\s*\}", re.S)


def static_html(fragment: str, result: References, mdx: bool) -> str:
    def replace(match):
        try:
            value = ast.literal_eval(match[1])
            escaped = html.escape(value, quote=True).replace("{", "&#123;").replace("}", "&#125;")
            return '="' + escaped + '"'
        except (ValueError, SyntaxError):
            result.uncertain.append("Unresolved MDX string expression")
            return match[0]

    fragment = re.sub(r"<!--.*?-->|\{/\*.*?\*/\}", "", fragment, flags=re.S)
    if mdx:
        fragment = STATIC_PROP.sub(replace, fragment)
        if "{" in fragment or re.search(r"<(?!PostImage\b)[A-Z][\w.]*\b", fragment):
            result.uncertain.append("Dynamic or custom MDX may contain media references")
    return fragment


def scan_text(text: str, document: Path, project: Project, *, migrated: bool = False) -> References:
    result = References()

    def add(value: str, kind: str, alt=None, caption=""):
        url = normalize_url(value, document, project)
        if url:
            item = Occurrence(url, kind, alt, caption, value)
            result.occurrences.append(item)
            return item
        return None

    inspector = HtmlReferences(add)
    if migrated:
        try:
            data = json.loads(text)
        except ValueError:
            result.uncertain.append("Migrated content JSON cannot be read")
            return result

        def walk(value):
            if isinstance(value, dict):
                for child in value.values():
                    walk(child)
            elif isinstance(value, list):
                for child in value:
                    walk(child)
            elif isinstance(value, str):
                inspector.feed(value)
                if "<" not in value:
                    add(value, "migrated metadata")

        walk(data)
        return result
    try:
        metadata, body = frontmatter(text)
    except HelperError as error:
        result.uncertain.append(str(error))
        return result

    def metadata_urls(value, key=""):
        if isinstance(value, dict):
            for name, child in value.items():
                metadata_urls(child, name)
        elif isinstance(value, list):
            for child in value:
                metadata_urls(child, key)
        elif isinstance(value, str) and key in {
            "featuredImage",
            "src",
            "full",
            "wp_full",
            "href",
            "url",
        }:
            add(value, "frontmatter: " + key)

    metadata_urls(metadata)
    mdx = document.suffix.lower() == ".mdx"
    tokens = MarkdownIt("commonmark", {"html": True}).parse(body)
    # Inspect imports outside code blocks only. Never execute JavaScript.
    prose = "\n".join(token.content for token in tokens if token.type in {"inline", "html_block"})
    imports = re.findall(r"^import\s+.*?;?\s*$", prose, re.M)
    aliases = set()
    for statement in imports:
        imported = re.fullmatch(
            r"""import\s+(\w+)\s+from\s+["']([^"']*/PostImage\.astro)["'];?""", statement.strip()
        )
        if (
            imported
            and (document.parent / imported[2]).resolve()
            == (project.root / "src/components/PostImage.astro").resolve()
        ):
            aliases.add(imported[1])
        elif mdx:
            result.uncertain.append("An MDX import may resolve media dynamically")

    def inspect_fragment(fragment):
        for alias in aliases:
            fragment = re.sub(r"(<\s*/?\s*)" + re.escape(alias) + r"\b", r"\1PostImage", fragment)
        inspector.feed(static_html(fragment, result, mdx))

    def visit(items):
        for token in items:
            if token.type == "image":
                alt = RendererHTML().renderInlineAsText(token.children, {}, {})
                add(token.attrGet("src") or "", "Markdown image", alt)
            elif token.type == "link_open":
                add(token.attrGet("href") or "", "Markdown link")
            elif token.type == "html_block":
                inspect_fragment(token.content)
            elif token.type == "inline":
                fragment = "".join(
                    "\n"
                    if child.type in {"softbreak", "hardbreak"}
                    else child.content
                    if child.type in {"text", "html_inline"}
                    else " "
                    for child in token.children or []
                )
                inspect_fragment(fragment)
            if token.children:
                visit(token.children)

    visit(tokens)
    # CommonMark cannot resolve undefined reference links; conservatively require review.
    without_code = "\n".join(token.content for token in tokens if token.type == "inline")
    if re.search(r"!\[[^\]]*\]\s*\[[^\]]*\]", without_code) and not any(
        o.kind == "Markdown image" for o in result.occurrences
    ):
        result.uncertain.append("An image reference could not be resolved")
    result.uncertain = list(dict.fromkeys(result.uncertain))
    return result


@dataclass
class ReferenceIndex:
    documents: dict[Path, References]
    stamps: dict[Path, tuple | None]
    baseline: list[References] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def elsewhere(self, url: str, current: Path) -> list[str]:
        return [
            str(path)
            for path, refs in self.documents.items()
            if path != current and url in refs.urls
        ]

    @property
    def uncertain(self) -> bool:
        return bool(
            self.errors or any(r.uncertain for r in [*self.documents.values(), *self.baseline])
        )

    def unchanged(self) -> bool:
        return all(signature(path) == stamp for path, stamp in self.stamps.items())


class ReferenceScanner:
    def __init__(self, project: Project):
        self.project = project
        self.cache: dict[Path, tuple[tuple, References]] = {}

    def scan(self, *, baselines: bool = False) -> ReferenceIndex:
        project = self.project
        paths = project.content_files()
        legacy = project.root / "src/data/wordpress.json"
        if legacy.exists():
            paths.append(legacy)
        index = ReferenceIndex({}, {})
        for path in paths:
            try:
                safe_path(project.root, path)
                stamp = signature(path)
                index.stamps[path] = stamp
                cached = self.cache.get(path)
                if cached and cached[0] == stamp and not baselines:
                    refs = cached[1]
                else:
                    if path.stat().st_size > 32 * 1024 * 1024:
                        raise HelperError("Content exceeds the 32 MiB text-scan limit")
                    refs = scan_text(
                        path.read_text(encoding="utf-8"), path, project, migrated=path == legacy
                    )
                    if signature(path) != stamp:
                        raise HelperError("Content changed during reference scanning")
                    self.cache[path] = stamp, refs
                index.documents[path] = refs
            except (OSError, ValueError, UnicodeError) as error:
                index.errors.append(f"{path.name}: {error}")
        if baselines:
            try:
                for _ref, path, text in PublicationGuard(project).baselines():
                    index.baseline.append(
                        scan_text(text, path, project, migrated=path.name == "wordpress.json")
                    )
            except (HelperError, UnicodeError) as error:
                index.errors.append(str(error))
        return index
