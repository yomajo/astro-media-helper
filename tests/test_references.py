from astro_media_helper.references import ReferenceScanner, normalize_url, scan_text
from astro_media_helper.snippets import make_snippets


def test_markdown_html_and_frontmatter(project, draft):
    text = """---
title: Example
draft: true
featuredImage: /images/posts/2026/example/featured.png
images:
  - src: /images/posts/2026/example/gallery.png
    full: /images/posts/2026/example/full.png
---
![inline](/images/posts/2026/example/a%20b.png?x=1#anchor)
![reference][photo]

[photo]: /images/posts/2026/example/reference.png

<figure><a href="/images/posts/2026/example/download.jpg"><img src="/images/posts/2026/example/html.png" alt="A &amp; B" data-full="/images/posts/2026/example/zoom.png" srcset="/images/posts/2026/example/small.png 800w, /images/posts/2026/example/large.png 1600w" /></a><figcaption>Visible &amp; caption</figcaption></figure>

`![ignore](/images/inline-code.png)`

```md
![ignore](/images/fenced-code.png)
```
<!-- <img src="/images/comment.png"> -->
"""
    refs = scan_text(text, draft.path, project)
    assert not refs.uncertain
    for name in [
        "featured.png",
        "gallery.png",
        "full.png",
        "a b.png",
        "reference.png",
        "download.jpg",
        "html.png",
        "zoom.png",
        "small.png",
        "large.png",
    ]:
        assert "/images/posts/2026/example/" + name in refs.urls
    assert len(refs.urls) == 10
    image = next(o for o in refs.occurrences if o.kind == "img" and o.alt)
    assert image.alt == "A & B" and image.caption == "Visible & caption"


def test_static_and_dynamic_mdx(project, draft):
    mdx = draft.path.with_suffix(".mdx")
    snippet = make_snippets(
        "/images/posts/2026/example/test.png",
        mdx,
        project.root / "src/components/PostImage.astro",
        "",
        "Braces {hello} & 山",
        "",
    )
    refs = scan_text(
        "---\ndraft: true\n---\n" + snippet.import_line + "\n\n" + snippet.component, mdx, project
    )
    assert refs.urls == {"/images/posts/2026/example/test.png"}
    assert not refs.uncertain
    assert refs.occurrences[0].alt == ""
    assert refs.occurrences[0].caption == "Braces {hello} & 山"
    for dynamic in [
        "<PostImage src={someValue} />",
        "<PostImage {...props} />",
        "{photos.map(p => <img src={p.src} />)}",
    ]:
        assert scan_text("---\ndraft: true\n---\n" + dynamic, mdx, project).uncertain


def test_mdx_examples_comments_and_aliased_import(project, draft):
    mdx = draft.path.with_suffix(".mdx")
    text = """---
draft: true
---
import Photo from "../../../components/PostImage.astro";

<Photo src={"/images/real.png"} />

{/* <PostImage src="/images/comment.png" /> */}

`<PostImage src={ignored} />`

```mdx
import Other from "./something";
<PostImage src={ignored} />
```
"""
    refs = scan_text(text, mdx, project)
    assert refs.urls == {"/images/real.png"}
    assert not refs.uncertain


def test_exact_path_and_relative_normalization(project, draft):
    assert (
        normalize_url("../../../../public/images/A%20B.png?q=1#x", draft.path, project)
        == "/images/a b.png"
    )
    assert normalize_url("public/images/test.png", draft.path, project) == "/images/test.png"
    assert (
        normalize_url("https://media.example.invalid/images/Test.png", draft.path, project)
        == "/images/test.png"
    )
    assert normalize_url("data:image/png;base64,abc", draft.path, project) is None


def test_refresh_invalidates_saved_content(project, draft):
    scanner = ReferenceScanner(project)
    assert not scanner.scan().documents[draft.path].urls
    draft.path.write_text(draft.path.read_text() + "![new](/images/new.png)\n")
    assert "/images/new.png" in scanner.scan().documents[draft.path].urls


def test_saved_markdown_alt_uses_rendered_text(project, draft):
    snippet = make_snippets(
        "/images/test.png",
        draft.path,
        project.root / "src/components/PostImage.astro",
        "",
        'Clouds [east] &copy; "山"',
    )
    refs = scan_text("---\ndraft: true\n---\n" + snippet.markdown, draft.path, project)
    assert refs.occurrences[0].alt == 'Clouds [east] &copy; "山"'
