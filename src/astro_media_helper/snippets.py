"""Render independent snippet syntaxes without modifying post source."""

from __future__ import annotations

import html
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from markdown_it import MarkdownIt


def public_url(url: str) -> str:
    return quote(url, safe="/-._~")


def md_text(text: str) -> str:
    # Inline HTML is parsed inside alt text by some Markdown engines.
    escaped = text.replace("&", "&amp;").replace("\r", " ").replace("\n", " ")
    return re.sub(r"([\\\[\]`*_{}<>!])", r"\\\1", escaped)


def jsx_text(text: str) -> str:
    return html.escape(text, quote=True).replace("{", "&#123;").replace("}", "&#125;")


def jsx_prop(value: str) -> str:
    return "{" + json.dumps(value, ensure_ascii=False) + "}"


@dataclass
class Snippets:
    markdown: str
    figure: str
    component: str
    import_line: str
    import_needed: bool


def make_snippets(
    url: str, post: Path, component_path: Path, body: str, caption: str = "", alt: str | None = None
) -> Snippets:
    alt = caption if alt is None else alt
    url = public_url(url)
    mdx = post.suffix.lower() == ".mdx"
    markdown = f"![{md_text(alt)}]({url})"
    closing = " />" if mdx else ">"
    figure = f'<figure>\n  <img src="{jsx_text(url)}" alt="{jsx_text(alt)}" loading="lazy" decoding="async"{closing}'
    if caption:
        figure += f"\n  <figcaption>{jsx_text(caption)}</figcaption>"
    figure += "\n</figure>"
    relative = Path(os.path.relpath(component_path, post.parent)).as_posix()
    if not relative.startswith("."):
        relative = "./" + relative
    name = "PostImage"
    equivalent = False
    prose = "\n".join(
        token.content
        for token in MarkdownIt().parse(body)
        if token.type == "inline"
        and not any(child.type == "code_inline" for child in token.children or [])
    )
    for match in re.finditer(
        r"""^import\s+([A-Za-z_$][\w$]*)\s+from\s+["']([^"']+)["'];?""", prose, re.M
    ):
        if (post.parent / match[2]).resolve() == component_path.resolve():
            name, equivalent = match[1], True
            break
    lines = [f"<{name}", f"  src={jsx_prop(url)}"]
    if caption:
        lines.append(f"  caption={jsx_prop(caption)}")
    lines.extend([f"  alt={jsx_prop(alt)}", "/>"])
    return Snippets(
        markdown,
        figure,
        "\n".join(lines)
        if mdx
        else "Component snippets require .mdx. Use the HTML figure for this Markdown post.",
        f'import {name} from "{relative}";',
        mdx and not equivalent,
    )


def manual_commands(scope: str) -> str:
    # Match the existing uploader's contract; unsafe/unaccepted names are never interpolated.
    if not re.fullmatch(r"posts(?:/[a-zA-Z0-9_-]+)+", scope):
        raise ValueError("This folder does not match the project's command scope syntax.")
    return "\n".join(
        [
            f"npm run media:prepare -- {scope}",
            f"npm run media:upload -- {scope} --dry-run",
            f"npm run media:upload -- {scope}",
            f"npm run media:upload -- {scope} --check",
        ]
    )
