import time

import pytest
from PySide6.QtCore import QMimeData, QPointF, QRectF, Qt, QUrl
from PySide6.QtGui import QColor, QImage, QMovie
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QInputDialog

from astro_media_helper.app import MainWindow
from astro_media_helper.media import ImageInfo
from astro_media_helper.widgets import CropDialog, NewPostDialog, PreviewDialog


@pytest.fixture(scope="session")
def qt_app():
    app = QApplication.instance() or QApplication([])
    yield app
    # Release Python-created MIME objects before Qt tears down its clipboard plugin.
    app.clipboard().clear()
    app.closeAllWindows()
    app.processEvents()


def wait_until(qt_app, condition, seconds=8):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        qt_app.processEvents()
        if condition():
            return
        time.sleep(0.01)
    raise AssertionError("Qt operation did not complete before timeout")


def test_native_clipboard_vertical_slice(qt_app, project, paths, draft, monkeypatch, tmp_path):
    # Reproduce a new draft alongside unrelated dynamic MDX, including its history.
    from conftest import git

    dynamic = project.root / "src/content/pages/dynamic.mdx"
    dynamic.write_text(
        '---\ntitle: Dynamic\n---\nimport Other from "./other";\n\n<Other src={unknown} />'
    )
    git(project.root, "add", str(dynamic))
    git(
        project.root,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "-m",
        "Dynamic content",
    )
    window = MainWindow(paths, restore=False)
    failures = []
    window.fail = failures.append
    window.show()
    window.configure(project.root)
    wait_until(qt_app, lambda: window.post is not None and not window.busy)
    assert window.can_mutate
    assert window.paste_button.isEnabled()
    assert not window.can_cleanup
    image = QImage(72, 48, QImage.Format.Format_RGBA8888)
    image.fill(QColor(40, 100, 160, 100))
    QApplication.clipboard().setImage(image)
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("screenshot", True))
    window.activateWindow()
    window.search.setFocus()
    qt_app.processEvents()
    QTest.keyClick(window.search, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
    wait_until(qt_app, lambda: window.table.rowCount() == 1 and not window.busy)
    window.caption.setFocus()
    qt_app.processEvents()
    QTest.keyClick(window.caption, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
    wait_until(qt_app, lambda: window.table.rowCount() == 2 and not window.busy)
    wait_until(qt_app, lambda: window.preview is not None)
    assert not failures
    folder = project.convention_folder(draft)
    assert (folder / "screenshot.png").exists()
    assert (folder / "screenshot-2.png").exists()
    window.caption.setText('A "quote" & 山 [sky]')
    window.copy_snippet("HTML figure")
    assert "&amp;" in QApplication.clipboard().text()
    assert not window.import_copy.isEnabled()
    assert not window.crop_button.isEnabled()
    assert not window.delete_button.isEnabled()
    window.grab().save(str(tmp_path / "workbench.png"))
    window.close()
    qt_app.processEvents()


def test_locked_paste_explains_why(qt_app, paths):
    window = MainWindow(paths, restore=False)
    failures = []
    window.fail = failures.append
    window.paste_image()
    assert len(failures) == 1 and "unavailable" in failures[0]
    window.close()


def test_published_ui_disables_mutations(qt_app, project, paths, draft):
    draft.path.write_text(draft.path.read_text().replace("draft: true", "draft: false"))
    window = MainWindow(paths, restore=False)
    window.configure(project.root)
    wait_until(qt_app, lambda: window.post is not None and not window.busy)
    assert not window.can_mutate
    assert not window.import_button.isEnabled()
    assert not window.paste_button.isEnabled()
    window.close()


def test_crop_selection_maps_to_oriented_original(qt_app):
    image = QImage(400, 200, QImage.Format.Format_RGB32)
    dialog = CropDialog(image, ImageInfo("JPEG", 4000, 2000, 1000), "test-crop")
    dialog.view.rectangle = dialog.view.scene().addRect(QRectF(40, 20, 200, 100))
    assert dialog.box() == (400, 200, 2400, 1200)
    dialog.view.rectangle.setPos(QPointF(10, 10))
    assert dialog.box() == (500, 300, 2500, 1300)
    dialog.view.rectangle.setPos(QPointF(-100, 0))
    assert dialog.box() is None
    dialog.close()


def test_new_post_when_search_is_filtered(qt_app, project, paths, draft, monkeypatch):
    window = MainWindow(paths, restore=False)
    failures = []
    window.fail = failures.append
    window.configure(project.root)
    wait_until(qt_app, lambda: window.post is not None and not window.busy)
    window.search.setText("quoted")
    wait_until(qt_app, lambda: not window.busy)
    qt_app.processEvents()
    monkeypatch.setattr(NewPostDialog, "exec", lambda self: QDialog.DialogCode.Accepted)
    monkeypatch.setattr(
        NewPostDialog, "values", lambda self: ("2027", "Another post", "another", "2026-12-07", "")
    )
    window.new_post()
    wait_until(
        qt_app,
        lambda: window.post is not None and window.post.path.stem == "another" and not window.busy,
    )
    assert window.can_mutate and not failures
    assert window.folder.currentData() == project.public / "images/posts/2027/another"
    window.close()


def test_text_paste_in_metadata_field(qt_app, paths):
    window = MainWindow(paths, restore=False)
    window.show()
    window.caption.setFocus()
    qt_app.processEvents()
    QApplication.clipboard().setText("A pasted caption")
    window.paste_shortcut_action()
    assert window.caption.text() == "A pasted caption"
    window.close()


def test_gif_file_and_raw_clipboard_with_animation(
    qt_app, project, paths, draft, gif_source, monkeypatch
):
    window = MainWindow(paths, restore=False)
    failures = []
    window.fail = failures.append
    window.show()
    window.configure(project.root)
    wait_until(qt_app, lambda: window.post is not None and not window.busy)
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("animation", True))
    files = QMimeData()
    files.setUrls([QUrl.fromLocalFile(str(gif_source))])
    QApplication.clipboard().setMimeData(files)
    window.paste_image()
    wait_until(qt_app, lambda: window.movie is not None and not window.busy)
    assert not failures
    changed = []
    window.movie.frameChanged.connect(changed.append)
    wait_until(qt_app, lambda: len(set(changed)) >= 2)
    assert window.movie.cacheMode() == QMovie.CacheMode.CacheNone
    assert not window.crop_button.isEnabled()
    assert "skip GIFs" in window.details.text()
    window.movie.setPaused(True)
    entry = window.selected_entry()
    dialog = PreviewDialog("GIF", window.preview, window, gif_path=entry.path, info=entry.info)
    dialog.show()
    wait_until(qt_app, lambda: dialog.movie.currentFrameNumber() >= 1)
    dialog.close()
    assert dialog.movie is None
    raw = QMimeData()
    raw.setData("image/gif", gif_source.read_bytes())
    QApplication.clipboard().setMimeData(raw)
    window.activateWindow()
    window.caption.setFocus()
    qt_app.processEvents()
    QTest.keyClick(window.caption, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
    wait_until(
        qt_app,
        lambda: window.table.rowCount() == 2 and window.movie is not None and not window.busy,
    )
    folder = project.convention_folder(draft)
    assert (folder / "animation.gif").read_bytes() == gif_source.read_bytes()
    assert (folder / "animation-2.gif").read_bytes() == gif_source.read_bytes()
    window.close()
    assert window.movie is None
