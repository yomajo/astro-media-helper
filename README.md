# Astro Media Helper

A native Python desktop app for preparing media while writing Astro Markdown and MDX drafts in your editor. It uses Qt Widgets, keeps application notes outside your website repository, and runs no web server or background watcher.

## Install and run

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and Python 3.14, then from this directory:

```sh
uv sync
uv run astro-media-helper
```

To release the terminal and keep the app running independently:

```sh
uv run astro-media-helper --detach
```

Close the application's **X** to quit and terminate its process. Detached launch prints the path to `application.log` in the OS application-data directory; Qt diagnostics, including Wayland input messages, go there instead of occupying the terminal. The ordinary launch command stays attached to the terminal until the window closes.

On Ubuntu, Qt needs a working desktop session and the system libraries for your display backend. If Qt reports a missing xcb plugin dependency, install `libxcb-cursor0` with your distribution's package manager. On Windows, run the same uv commands in PowerShell.

Choose your Astro checkout in **Configure Project**. The expected integration contains `src/content/posts/`, `src/content.config.ts`, `package.json`, and `src/components/PostImage.astro`. No website path, domain, account, or remote storage credentials are built into the app.

## Workflow

1. Select a year and post, or create a Markdown draft. The scaffold explicitly sets `draft: true` and creates a matching folder under `public/images/posts/<year>/<stem>/`.
2. Select the draft's import folder, then paste with Ctrl+V, import files, or drop files into the window. No special paste mode is needed; Ctrl+V accepts clipboard images even when a search or metadata field has focus. Choose meaningful stems. Existing files are never overwritten. If paste is unavailable, the status explanation gives the reason.
3. Select an image to preview it, enter alt text and a caption, and copy Markdown, an HTML figure, or an MDX `PostImage` snippet. Paste the result in your editor; the app never rewrites existing prose. Component snippets and their imports have separate Copy buttons.
4. Save editor changes and press **Refresh** to update usage. Only saved files are analyzed. Double-click an image for a larger preview; crop saves a separate PNG and preserves the original.
5. **Copy Commands** provides the configured project's preparation, upload dry-run, upload, and verification npm commands. Run them yourself from the website checkout. Catalog membership is not proof of freshness or upload success.

Published posts are browsable and snippets remain copyable. Media changes require literal YAML `draft: true` and available local main/origin/main history. Previously publishable posts and folders with known shared references remain locked. Unrelated uncertain MDX allows adding uniquely named images to an unpublished draft's own conventional folder; the selected draft must have clear references and the scans must be readable. Crop, trash, and imports into inferred folders retain strict ownership checks. Local Git references may be stale; the app never fetches. Dynamic MDX or unreadable content blocks cleanup. Delete moves unreferenced files into project-scoped application trash outside the website; generated images and catalog entries are never removed. Open the trash folder to recover a file and its original-path receipt.

Settings, editable alt/caption notes, trash, and bounded thumbnail caches use standard OS application-data/cache directories. Existing saved markup takes priority over notes; conflicting occurrences are displayed for review. PNG, JPEG, WebP, and GIF are supported; AVIF depends on the installed Pillow decoder. Images over 64 megapixels and animated formats other than GIF are rejected.

GIF files can be imported, dropped, or copied in a file manager and pasted into the helper. Their original bytes, animation timing, loop settings, and transparency are preserved. Raw `image/gif` clipboard data is also supported; a clipboard containing only image pixels produces a still PNG. Thumbnails use the first frame; the selected preview and larger viewer play animations without caching every frame. The larger viewer has a pause/resume button. Animated GIF cropping is disabled to avoid losing animation. GIF limits are 64 MiB, 2,000 frames, and one billion total frame pixels.

**GIF publishing requires a separate step.** The existing static preparation/upload scripts skip GIFs. The helper copies snippets pointing to the original `.gif` URL, suitable for local development; ensure that your publishing process delivers that file at the same URL. Importing it or running the static upload commands does not upload it. The helper neither changes your website pipeline nor uploads GIFs automatically.

## Development

```sh
uv run pytest
uv run ruff check .
```

Tests use temporary synthetic Astro repositories and an offscreen Qt session; they do not mutate a configured website. Python 3.14 is the default interpreter. Windows, physical older-CPU compatibility, and real X11/Wayland clipboard behavior still need testing on those environments.
