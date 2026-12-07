import html
from html.parser import HTMLParser

import pytest
from markdown_it import MarkdownIt

from astro_media_helper.snippets import make_snippets, manual_commands


def test_markdown_escapes_actual_rendered_alt(project, draft):
    caption = 'Clouds [east] (west) "quoted" &copy; & 山 {sky} <sun> ! * \\ end'
    snippets = make_snippets(
        "/images/a b(1)[2]&.png",
        draft.path,
        project.root / "src/components/PostImage.astro",
        "",
        caption,
    )
    rendered = MarkdownIt().render(snippets.markdown)

    class Attributes(HTMLParser):
        def handle_starttag(self, tag, attrs):
            self.attrs = dict(attrs)

    parsed = Attributes()
    parsed.feed(rendered)
    assert parsed.attrs["alt"] == caption
    assert parsed.attrs["src"] == "/images/a%20b%281%29%5B2%5D%26.png"
    assert (
        html.escape(caption, quote=True).replace("{", "&#123;").replace("}", "&#125;")
        in snippets.figure
    )


def test_decorative_and_mdx_imports(project, draft):
    component = project.root / "src/components/PostImage.astro"
    path = project.posts / "2026/nested/test.mdx"
    snippets = make_snippets("/images/x.png", path, component, "", "Caption", "")
    assert 'alt={""}' in snippets.component
    assert 'caption={"Caption"}' in snippets.component
    assert "../../../../components/PostImage.astro" in snippets.import_line
    assert snippets.import_needed
    existing = 'import Picture from "../../../../components/PostImage.astro";'
    snippets = make_snippets("/images/x.png", path, component, existing)
    assert not snippets.import_needed and snippets.component.startswith("<Picture\n")
    assert " />" in snippets.figure
    snippets = make_snippets("/images/x.png", path, component, "```mdx\n" + existing + "\n```")
    assert snippets.import_needed


def test_manual_commands_reject_shell_and_invalid_scopes():
    assert len(manual_commands("posts/2026/example").splitlines()) == 4
    for invalid in [
        "posts/foo;whoami",
        "posts/../bad",
        "posts/with space",
        "galleries/test",
        "posts/foo\nbar",
    ]:
        with pytest.raises(ValueError):
            manual_commands(invalid)
