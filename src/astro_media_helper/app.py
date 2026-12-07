"""One-window Qt workbench. All repository work starts from an explicit action."""

from __future__ import annotations

import argparse
import sys
from datetime import date, datetime
from pathlib import Path

from PySide6.QtCore import (
    QBuffer,
    QByteArray,
    QEvent,
    QIODevice,
    QObject,
    QRunnable,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import QDesktopServices, QIcon, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .media import (
    GIF_NOTICE,
    MediaService,
    ThumbnailCache,
    inventory,
    media_folders,
    preview_image,
    suggested_stem,
)
from .project import HelperError, Post, Project, PublicationGuard
from .references import ReferenceScanner, normalize_url
from .snippets import make_snippets, manual_commands
from .storage import AppPaths, JsonStore
from .widgets import CropDialog, NewPostDialog, PreviewDialog, gif_movie, qt_image


class WorkerSignals(QObject):
    result = Signal(object)
    error = Signal(str)
    finished = Signal()


class Worker(QRunnable):
    def __init__(self, function):
        super().__init__()
        self.function = function
        self.signals = WorkerSignals()

    def run(self):
        try:
            self.signals.result.emit(self.function())
        except Exception as error:
            self.signals.error.emit(str(error))
        finally:
            self.signals.finished.emit()


def button(text, action):
    widget = QPushButton(text)
    widget.clicked.connect(action)
    return widget


class MainWindow(QMainWindow):
    def __init__(self, paths: AppPaths | None = None, *, restore: bool = True):
        super().__init__()
        self.paths = paths or AppPaths()
        self.settings = JsonStore(self.paths.data / "settings.json")
        self.project = None
        self.post = None
        self.index = None
        self.notes = None
        self.entries = []
        self.all_posts = []
        self.preview = None
        self.movie = None
        self.busy = False
        self.can_mutate = False
        self.can_cleanup = False
        self.jobs = set()
        self.image_jobs = set()
        self.image_generation = 0
        self.thumbnails_busy = False
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)
        self.image_pool = QThreadPool(self)
        self.image_pool.setMaxThreadCount(1)
        self.setWindowTitle("Astro Media Helper")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.resize(1240, 860)
        self.setAcceptDrops(True)
        self.build_ui()
        self.paste_shortcut = QShortcut(QKeySequence.StandardKey.Paste, self)
        self.paste_shortcut.activated.connect(self.paste_shortcut_action)
        QApplication.instance().installEventFilter(self)
        if restore and self.settings.data.get("project"):
            self.configure(Path(self.settings.data["project"]))

    def build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        header = QHBoxLayout()
        title = QLabel("Astro Media Helper")
        title.setStyleSheet("font-size: 23px; font-weight: 600")
        header.addWidget(title)
        header.addStretch()
        self.configure_button = button("Configure Project…", self.choose_project)
        header.addWidget(self.configure_button)
        layout.addLayout(header)
        self.root_label = QLabel("Choose your Astro project to begin.")
        self.root_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.root_label)

        selection = QHBoxLayout()
        self.year = QComboBox()
        self.year.addItem("All years / other folders", "")
        self.year.currentIndexChanged.connect(self.filter_posts)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search titles and paths")
        self.search.textChanged.connect(self.filter_posts)
        self.post_combo = QComboBox()
        self.post_combo.setMinimumContentsLength(28)
        self.post_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.post_combo.currentIndexChanged.connect(self.post_changed)
        self.new_button = button("New Post…", self.new_post)
        self.refresh_button = button("Refresh", self.refresh)
        for widget, stretch in [
            (self.year, 0),
            (self.search, 1),
            (self.post_combo, 3),
            (self.new_button, 0),
            (self.refresh_button, 0),
        ]:
            selection.addWidget(widget, stretch)
        layout.addLayout(selection)
        self.post_label = QLabel("")
        self.post_label.setWordWrap(True)
        layout.addWidget(self.post_label)
        self.protection = QLabel(
            "Published posts remain browsable; media changes require an unpublished draft."
        )
        self.protection.setWordWrap(True)
        self.protection.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.protection)
        toolbar = QHBoxLayout()
        self.folder = QComboBox()
        self.folder.currentIndexChanged.connect(self.folder_changed)
        toolbar.addWidget(QLabel("Media folder"))
        toolbar.addWidget(self.folder, 1)
        self.editor_button = button("Open in Editor", self.open_editor)
        self.folder_button = button("Open Folder", self.open_folder)
        self.command_button = button("Copy Commands", self.copy_commands)
        self.trash_button = button("Open Trash", self.open_trash)
        for widget in (
            self.editor_button,
            self.folder_button,
            self.command_button,
            self.trash_button,
        ):
            toolbar.addWidget(widget)
        layout.addLayout(toolbar)

        splitter = QSplitter()
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        controls = QHBoxLayout()
        self.paste_button = button("Paste Image", self.paste_image)
        self.import_button = button("Import Files…", self.import_files)
        controls.addWidget(self.paste_button)
        controls.addWidget(self.import_button)
        self.usage = QComboBox()
        self.usage.addItems(
            [
                "All images",
                "Used in this post",
                "Not referenced in saved post",
                "Referenced elsewhere",
                "Missing file",
                "Uncertain / needs review",
            ]
        )
        self.usage.currentIndexChanged.connect(self.render_entries)
        controls.addWidget(self.usage, 1)
        left_layout.addLayout(controls)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Original", "Pixels", "Original size", "Usage"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setIconSize(QSize(64, 48))
        self.table.verticalHeader().hide()
        self.table.itemSelectionChanged.connect(self.image_selected)
        self.table.cellDoubleClicked.connect(self.open_preview)
        self.table.verticalScrollBar().valueChanged.connect(self.load_visible_thumbnails)
        left_layout.addWidget(self.table, 1)
        self.scan_label = QLabel("Usage is based on SAVED files. No watchers or automatic refresh.")
        self.scan_label.setWordWrap(True)
        left_layout.addWidget(self.scan_label)
        splitter.addWidget(left)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        self.image_label = QLabel("Select an image")
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image_label.setMinimumHeight(190)
        self.image_label.setMaximumHeight(240)
        right_layout.addWidget(self.image_label)
        self.details = QLabel("")
        self.details.setWordWrap(True)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        right_layout.addWidget(self.details)
        image_actions = QHBoxLayout()
        self.preview_button = button("Larger Preview", self.open_preview)
        self.crop_button = button("Crop as New…", self.crop_image)
        self.delete_button = button("Move to Trash…", self.delete_image)
        for widget in (self.preview_button, self.crop_button, self.delete_button):
            image_actions.addWidget(widget)
        right_layout.addLayout(image_actions)
        self.generated_group = QGroupBox("Generated versions / catalog details")
        self.generated_group.setCheckable(True)
        self.generated_group.setChecked(False)
        generated_layout = QVBoxLayout(self.generated_group)
        self.generated = QLabel("")
        self.generated.setWordWrap(True)
        self.generated.setVisible(False)
        generated_layout.addWidget(self.generated)
        self.generated_group.toggled.connect(self.generated.setVisible)
        right_layout.addWidget(self.generated_group)
        form = QFormLayout()
        self.caption = QLineEdit()
        self.alt = QLineEdit()
        self.alt.setPlaceholderText(
            "Blank uses caption; select decorative for an intentionally empty alt"
        )
        self.decorative = QCheckBox("Decorative image: explicitly empty alt")
        form.addRow("Visible caption", self.caption)
        form.addRow("Alt text", self.alt)
        form.addRow("", self.decorative)
        right_layout.addLayout(form)
        self.caption.textChanged.connect(self.update_snippets)
        self.alt.textChanged.connect(self.update_snippets)
        self.decorative.toggled.connect(self.update_snippets)
        self.notes_button = button("Save Image Notes", self.save_notes)
        right_layout.addWidget(self.notes_button)
        self.occurrences = QLabel("")
        self.occurrences.setWordWrap(True)
        self.occurrences.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        right_layout.addWidget(self.occurrences)
        self.snippet_fields = {}
        for name in ("Markdown", "HTML figure", "MDX component"):
            row = QHBoxLayout()
            row.addWidget(QLabel(name))
            row.addStretch()
            copy = button("Copy", lambda _checked=False, key=name: self.copy_snippet(key))
            row.addWidget(copy)
            right_layout.addLayout(row)
            field = QPlainTextEdit()
            field.setReadOnly(True)
            field.setMaximumHeight(100 if name != "Markdown" else 52)
            right_layout.addWidget(field)
            self.snippet_fields[name] = field, copy
        self.import_copy = button("Copy Required MDX Import", self.copy_import)
        right_layout.addWidget(self.import_copy)
        self.import_status = QLabel("")
        self.import_status.setWordWrap(True)
        for label in (
            self.root_label,
            self.post_label,
            self.protection,
            self.details,
            self.generated,
            self.occurrences,
            self.scan_label,
            self.import_status,
        ):
            label.setTextFormat(Qt.TextFormat.PlainText)
        right_layout.addWidget(self.import_status)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(right)
        splitter.addWidget(scroll)
        splitter.setSizes([650, 540])
        layout.addWidget(splitter, 1)
        self.statusBar().showMessage("Ready")
        self.update_actions()

    def fail(self, message):
        QMessageBox.warning(self, "Astro Media Helper", str(message))

    def run_task(self, label, function, success):
        if self.busy:
            return
        self.busy = True
        self.statusBar().showMessage(label)
        self.update_actions()
        worker = Worker(function)
        self.jobs.add(worker)

        def deliver(result):
            try:
                success(result)
            except Exception as error:
                self.can_mutate = False
                self.fail(str(error))

        worker.signals.result.connect(deliver)
        worker.signals.error.connect(self.fail)

        def finish():
            self.jobs.discard(worker)
            self.busy = False
            self.update_actions()
            self.statusBar().showMessage("Ready · only saved files are analyzed")

        worker.signals.finished.connect(finish)
        self.pool.start(worker)

    def run_image(self, function, success):
        worker = Worker(function)
        self.image_jobs.add(worker)
        worker.signals.result.connect(success)
        worker.signals.error.connect(lambda message: self.statusBar().showMessage(message))
        worker.signals.finished.connect(lambda: self.image_jobs.discard(worker))
        self.image_pool.start(worker)

    def choose_project(self):
        path = QFileDialog.getExistingDirectory(self, "Choose Astro project root")
        if path:
            self.configure(Path(path))

    def configure(self, path):
        try:
            project = Project(path)
            notes = JsonStore(self.paths.project_data(project.root) / "notes.json")
            self.settings.data["project"] = str(project.root)
            self.settings.save()
        except (OSError, ValueError) as error:
            self.fail(error)
            return
        self.project = project
        self.service = MediaService(project, self.paths)
        self.scanner = ReferenceScanner(project)
        self.cache = ThumbnailCache(self.paths.project_cache(project.root))
        self.notes = notes
        self.post = None
        self.index = None
        self.entries = []
        self.can_mutate = False
        self.root_label.setText(f"{project.root} · Git branch: {project.branch()}")
        self.discover_posts()

    def discover_posts(self, selected_path=None):
        def done(posts):
            self.all_posts = posts
            selected_year = self.year.currentData()
            self.year.blockSignals(True)
            self.year.clear()
            self.year.addItem("All years / other folders", "")
            for year in sorted(
                {
                    p.path.relative_to(self.project.posts).parts[0]
                    for p in posts
                    if len(p.path.relative_to(self.project.posts).parts) > 1
                },
                reverse=True,
            ):
                self.year.addItem(year, year)
            index = self.year.findData(selected_year)
            self.year.setCurrentIndex(max(0, index))
            self.year.blockSignals(False)
            self.filter_posts(selected_path=selected_path)

        self.run_task("Discovering saved posts…", self.project.discover, done)

    def filter_posts(self, *_args, selected_path=None):
        if not self.project:
            return
        selected_path = selected_path or (self.post.path if self.post else None)
        search, year = self.search.text().casefold(), self.year.currentData()
        self.post_combo.blockSignals(True)
        self.post_combo.clear()
        for post in self.all_posts:
            relative = post.path.relative_to(self.project.posts).as_posix()
            if year and not relative.startswith(year + "/"):
                continue
            if search not in f"{post.title} {relative}".casefold():
                continue
            self.post_combo.addItem(f"{post.title} · {relative} · {post.status}", post)
        target = next(
            (
                i
                for i in range(self.post_combo.count())
                if self.post_combo.itemData(i).path == selected_path
            ),
            0,
        )
        self.post_combo.setCurrentIndex(target if self.post_combo.count() else -1)
        self.post_combo.blockSignals(False)
        # A discovery worker finishes before starting the next explicit inventory task.
        QTimer.singleShot(0, self.post_changed)

    def post_changed(self, *_args):
        selected = self.post_combo.currentData()
        if not selected:
            self.post = None
            self.can_mutate = False
            self.post_label.clear()
            self.protection.setText("No post selected.")
            self.folder.clear()
            self.entries = []
            self.render_entries()
            self.update_actions()
            return
        self.load_post(selected.path)

    def load_post(self, path, selected_folder=None, select_image=None):
        project, scanner = self.project, self.scanner

        def work():
            post = Post.read(path)
            index = scanner.scan()
            folders = media_folders(project, post, index)
            convention = project.convention_folder(post)
            folder = selected_folder if selected_folder in folders else convention
            entries = inventory(project, post, folder, index)
            evidence = PublicationGuard(project).check(post)
            allowed = False
            cleanup = False
            reason = evidence.reason
            if evidence.allowed:
                try:
                    authorization = self.service.authorize(post, folder)
                    allowed = True
                    cleanup = not authorization.uncertain
                    if not cleanup:
                        reason = "New images can be pasted/imported into this draft's own folder. Uncertain references elsewhere keep crop and trash locked."
                except (ValueError, OSError) as error:
                    reason = str(error)
            return post, index, folders, folder, entries, evidence, allowed, reason, cleanup

        def done(result):
            (
                self.post,
                self.index,
                folders,
                folder,
                self.entries,
                evidence,
                self.can_mutate,
                reason,
                self.can_cleanup,
            ) = result
            self.notes = JsonStore(self.paths.project_data(project.root) / "notes.json")
            relative = self.post.path.relative_to(project.root)
            content_id = self.post.path.relative_to(project.posts).with_suffix("").as_posix()
            url = self.post.data.get("path") or f"/posts/{content_id}/"
            self.post_label.setText(
                f"{relative} · {self.post.status}\nPublic URL: {url} · slug does not override this URL"
            )
            self.protection.setText(
                f"{'Writable draft' if self.can_mutate else 'Read-only'}: {reason}\n{evidence.warning}"
            )
            self.folder.blockSignals(True)
            self.folder.clear()
            for candidate in folders:
                self.folder.addItem(str(candidate.relative_to(project.root)), candidate)
            self.folder.setCurrentIndex(
                next(i for i, candidate in enumerate(folders) if candidate == folder)
            )
            self.folder.blockSignals(False)
            self.scan_label.setText(
                f"Scanned {datetime.now().astimezone().strftime('%H:%M:%S %Z')} · {len(self.index.documents)} saved content files. No watchers."
                + (
                    " Uncertain references: cleanup requires review."
                    if self.index.uncertain
                    else ""
                )
            )
            self.render_entries(select_image=select_image)

        self.run_task("Scanning saved content and publication history…", work, done)

    def refresh(self):
        if not self.project:
            return
        selected = self.post.path if self.post else None
        self.discover_posts(selected)

    def folder_changed(self, *_args):
        if self.post and self.folder.currentData():
            self.load_post(self.post.path, self.folder.currentData())

    def new_post(self):
        dialog = NewPostDialog(self.year.currentData() or str(date.today().year), self)
        if dialog.exec() == QDialog.DialogCode.Accepted:

            def done(post):
                self.search.blockSignals(True)
                self.year.blockSignals(True)
                self.search.clear()
                self.year.setCurrentIndex(0)
                self.search.blockSignals(False)
                self.year.blockSignals(False)
                QTimer.singleShot(0, lambda: self.discover_posts(post.path))

            self.run_task(
                "Creating explicit draft scaffold…",
                lambda: self.project.create_post(*dialog.values()),
                done,
            )

    def render_entries(self, *_args, select_image=None):
        self.image_generation += 1
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        filter_text = self.usage.currentText()
        for entry in self.entries:
            matches = (
                bool(entry.elsewhere)
                if filter_text == "Referenced elsewhere"
                else entry.status == filter_text
            )
            if filter_text != "All images" and not matches:
                continue
            row = self.table.rowCount()
            self.table.insertRow(row)
            info = entry.info
            fields = [
                entry.path.name + (" ★" if entry.featured else ""),
                f"{info.width} × {info.height}" if info else "—",
                f"{info.size:,} B" if info else "—",
                entry.status,
            ]
            for column, value in enumerate(fields):
                item = QTableWidgetItem(value)
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, entry)
                item.setToolTip(entry.error or str(entry.path))
                self.table.setItem(row, column, item)
            self.table.setRowHeight(row, 60)
        self.table.blockSignals(False)
        if select_image:
            for row in range(self.table.rowCount()):
                if self.table.item(row, 0).data(Qt.ItemDataRole.UserRole).path == select_image:
                    self.table.selectRow(row)
                    break
        elif self.table.rowCount():
            self.table.selectRow(0)
        else:
            self.image_selected()
        QTimer.singleShot(0, self.load_visible_thumbnails)

    def selected_entry(self):
        row = self.table.currentRow()
        item = self.table.item(row, 0) if row >= 0 else None
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def load_visible_thumbnails(self, *_args):
        if not self.project or self.thumbnails_busy or not self.table.rowCount():
            return
        visible = []
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if not self.table.visualItemRect(item).intersects(self.table.viewport().rect()):
                item.setIcon(QIcon())
                continue
            entry = item.data(Qt.ItemDataRole.UserRole)
            if item.icon().isNull() and entry.info:
                visible.append((row, entry.path))
        if not visible:
            return
        visible = visible[:16]
        generation, cache = self.image_generation, self.cache
        self.thumbnails_busy = True

        def work():
            output = []
            for row, path in visible:
                try:
                    output.append((row, cache.thumbnail(path)))
                except (ValueError, OSError):
                    pass
            return output

        def done(items):
            self.thumbnails_busy = False
            if generation == self.image_generation:
                for row, path in items:
                    if row < self.table.rowCount():
                        self.table.item(row, 0).setIcon(QIcon(str(path)))
            else:
                QTimer.singleShot(0, self.load_visible_thumbnails)
            # Continue only for a new view; errors do not cause repeated decode attempts.

        self.run_image(work, done)

    def image_selected(self):
        self.stop_animation()
        self.preview = None
        self.image_label.setPixmap(QPixmap())
        self.image_label.setText("Select an image")
        entry = self.selected_entry()
        for field in (self.caption, self.alt, self.decorative):
            field.blockSignals(True)
        self.caption.clear()
        self.alt.clear()
        self.decorative.setChecked(False)
        self.details.clear()
        self.occurrences.clear()
        self.generated.clear()
        if entry and self.post:
            info = entry.info
            self.details.setText(
                f"{entry.path.name}\n"
                + (
                    f"ORIGINAL · {info.format} · {info.width} × {info.height} px · {info.size:,} bytes ({info.size / 1048576:.2f} MiB)"
                    if info
                    else entry.error
                )
            )
            if info and info.format == "GIF":
                self.details.setText(
                    self.details.text()
                    + f"\n{info.frames} frame(s). {GIF_NOTICE}"
                    + (" Animated crop is unavailable." if info.animated else "")
                )
            notes = self.notes.data.get(entry.url, {})
            normalized = normalize_url(entry.url, self.post.path, self.project)
            refs = self.index.documents.get(self.post.path)
            occurrences = (
                [o for o in refs.occurrences if o.url == normalized and o.alt is not None]
                if refs
                else []
            )
            values = {(o.alt, o.caption) for o in occurrences}
            if values:
                if len(values) == 1:
                    alt, caption = next(iter(values))
                    self.caption.setText(caption)
                    self.alt.setText(alt)
                    self.decorative.setChecked(alt == "")
                self.occurrences.setText(
                    "Saved markup (authoritative):\n"
                    + "\n".join(
                        f"{o.kind}: alt={o.alt!r}; caption={o.caption!r}" for o in occurrences
                    )
                    + (
                        "\nOccurrences disagree; review them in your editor. Fields do not rewrite prose."
                        if len(values) > 1
                        else ""
                    )
                )
            else:
                self.caption.setText(str(notes.get("caption", "")))
                alt = notes.get("alt")
                self.alt.setText(alt or "")
                self.decorative.setChecked(alt == "")
            if entry.elsewhere:
                self.occurrences.setText(
                    self.occurrences.text()
                    + "\nReferenced elsewhere:\n"
                    + "\n".join(entry.elsewhere)
                )
            catalog = entry.catalog
            detail = f"{'Cataloged' if catalog else 'Not cataloged'} · freshness unverified · upload UNKNOWN\n"
            if catalog:
                detail += f"Catalog profile: {catalog.get('profile', 'unknown')} · catalog featured: {catalog.get('featured', False)}\n"
                for variant in catalog.get("variants", []):
                    detail += f"GENERATED · {variant.get('width', '?')} × {variant.get('height', '?')} · {variant.get('bytes', '?')} bytes\n{variant.get('src', '')}\n"
            detail += "Original bytes are not the delivered image size. Preparation and upload are separate manual steps."
            self.generated.setText(detail)
            if info:
                path, generation = entry.path, self.image_generation
                self.image_label.setText("Loading preview…")

                def done(image):
                    selected = self.selected_entry()
                    if generation == self.image_generation and selected and selected.path == path:
                        self.preview = image
                        self.image_label.setPixmap(
                            QPixmap.fromImage(image).scaled(
                                440,
                                230,
                                Qt.AspectRatioMode.KeepAspectRatio,
                                Qt.TransformationMode.SmoothTransformation,
                            )
                        )
                        if selected.info and selected.info.animated:
                            self.movie = gif_movie(path, selected.info, QSize(440, 230), self)
                            self.movie.error.connect(
                                lambda _: self.statusBar().showMessage(
                                    "GIF playback failed; the first-frame thumbnail remains available."
                                )
                            )
                            self.image_label.setMovie(self.movie)
                            self.movie.start()
                        self.update_actions()

                self.run_image(lambda: qt_image(preview_image(path, 1600)), done)
        for field in (self.caption, self.alt, self.decorative):
            field.blockSignals(False)
        self.update_snippets()
        self.update_actions()

    def alt_value(self):
        return "" if self.decorative.isChecked() else (self.alt.text() or None)

    def update_snippets(self, *_args):
        entry = self.selected_entry()
        self.snippets = None
        if entry and self.post:
            self.snippets = make_snippets(
                entry.url,
                self.post.path,
                self.project.root / "src/components/PostImage.astro",
                self.post.body,
                self.caption.text(),
                self.alt_value(),
            )
        for key, attribute in [
            ("Markdown", "markdown"),
            ("HTML figure", "figure"),
            ("MDX component", "component"),
        ]:
            field, copy = self.snippet_fields[key]
            field.setPlainText(getattr(self.snippets, attribute) if self.snippets else "")
            copy.setEnabled(
                bool(self.snippets) and (key != "MDX component" or self.post.path.suffix == ".mdx")
            )
        needed = bool(self.snippets and self.snippets.import_needed)
        self.import_copy.setEnabled(needed)
        self.import_status.setText(
            self.snippets.import_line
            if needed
            else (
                "Equivalent component import already present."
                if self.snippets and self.post.path.suffix == ".mdx"
                else "PostImage imports require an MDX post."
            )
        )
        self.alt.setEnabled(not self.decorative.isChecked())

    def copy_snippet(self, key):
        QApplication.clipboard().setText(self.snippet_fields[key][0].toPlainText())
        self.statusBar().showMessage(f"Copied {key} · paste into your editor")

    def copy_import(self):
        if self.snippets and self.snippets.import_needed:
            QApplication.clipboard().setText(self.snippets.import_line)

    def save_notes(self):
        entry = self.selected_entry()
        if not entry:
            return
        try:
            self.notes.data[entry.url] = {"caption": self.caption.text(), "alt": self.alt_value()}
            self.notes.save()
            self.statusBar().showMessage(
                "Image notes saved outside the website; existing prose stays in your editor."
            )
        except (OSError, ValueError) as error:
            self.fail(error)

    def mutation_finished(self, path):
        post_path, folder = self.post.path, self.folder.currentData()
        QTimer.singleShot(0, lambda: self.load_post(post_path, folder, path))

    def paste_image(self):
        if self.busy:
            self.statusBar().showMessage(
                "Wait for the current scan or image operation, then paste again."
            )
            return
        if not self.post or not self.can_mutate:
            self.fail("Image paste is unavailable. " + self.protection.text())
            return
        mime = QApplication.clipboard().mimeData()
        files = (
            [Path(url.toLocalFile()) for url in mime.urls() if url.isLocalFile()] if mime else []
        )
        if files:
            self.import_files(files)
            return
        if mime and mime.hasFormat("image/gif"):
            stem, ok = QInputDialog.getText(
                self, "Paste GIF", "Meaningful filename stem (GIF):", text=suggested_stem()
            )
            if ok:
                data = bytes(mime.data("image/gif"))
                post, folder, service = self.post, self.folder.currentData(), self.service
                self.run_task(
                    "Validating and saving GIF…",
                    lambda: service.paste_image_data(post, folder, data, stem.strip()),
                    self.mutation_finished,
                )
            return
        if not mime or not mime.hasImage():
            self.fail(
                "The clipboard does not contain an image. Copy image pixels or import a file."
            )
            return
        image = QApplication.clipboard().image()
        if image.isNull() or image.width() * image.height() > 64_000_000:
            self.fail("Clipboard image is empty or exceeds 64 megapixels.")
            return
        stem, ok = QInputDialog.getText(
            self, "Paste screenshot", "Meaningful filename stem (PNG):", text=suggested_stem()
        )
        if not ok:
            return
        data = QByteArray()
        buffer = QBuffer(data)
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        if not image.save(buffer, "PNG"):
            self.fail("Could not read the clipboard image as PNG.")
            return
        buffer.close()
        post, folder, service = self.post, self.folder.currentData(), self.service
        self.run_task(
            "Validating draft and saving screenshot…",
            lambda: service.paste_image_data(post, folder, bytes(data), stem.strip()),
            self.mutation_finished,
        )

    def paste_shortcut_action(self):
        mime = QApplication.clipboard().mimeData()
        focus = QApplication.focusWidget()
        if mime and (mime.hasImage() or mime.hasUrls() or mime.hasFormat("image/gif")):
            self.paste_image()
        elif isinstance(focus, (QLineEdit, QPlainTextEdit)):
            focus.paste()

    def eventFilter(self, watched, event):
        # Text controls ordinarily claim Ctrl+V before a window shortcut sees it.
        # Route image/file paste from every main-window control, while preserving
        # ordinary text paste and native behavior in filename/crop dialogs.
        if (
            event.type() in {QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress}
            and isinstance(watched, QWidget)
            and watched.window() is self
            and event.matches(QKeySequence.StandardKey.Paste)
        ):
            mime = QApplication.clipboard().mimeData()
            media = mime and (
                mime.hasImage()
                or mime.hasFormat("image/gif")
                or any(url.isLocalFile() for url in mime.urls())
            )
            if media:
                event.accept()
                if event.type() == QEvent.Type.KeyPress:
                    self.paste_image()
                return True
        return super().eventFilter(watched, event)

    def import_files(self, files=None):
        if self.busy or not self.post or not self.can_mutate:
            return
        if not isinstance(files, list):
            paths, _ = QFileDialog.getOpenFileNames(
                self,
                "Import images",
                filter="Images (*.png *.jpg *.jpeg *.webp *.avif *.gif);;All files (*)",
            )
            files = [Path(p) for p in paths]
        choices = []
        for path in files:
            stem, ok = QInputDialog.getText(
                self, "Import image", f"Filename stem for {path.name}:", text=suggested_stem(path)
            )
            if ok:
                choices.append((path, stem.strip()))
        if not choices:
            return
        post, folder, service = self.post, self.folder.currentData(), self.service

        def work():
            successes, errors = [], []
            for source, stem in choices:
                try:
                    successes.append(service.import_file(post, folder, source, stem))
                except (ValueError, OSError) as error:
                    errors.append(f"{source.name}: {error}")
            return successes, errors

        def done(result):
            successes, errors = result
            if errors:
                self.fail("\n".join(errors))
            self.mutation_finished(successes[-1] if successes else None)

        self.run_task("Validating and importing images without recompression…", work, done)

    def crop_image(self):
        entry = self.selected_entry()
        if not entry or self.preview is None or not entry.info:
            return
        dialog = CropDialog(self.preview, entry.info, suggested_stem(entry.path) + "-crop", self)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.box():
            post, folder, service = self.post, self.folder.currentData(), self.service
            self.run_task(
                "Validating ownership and saving oriented crop…",
                lambda: service.crop(
                    post, folder, entry.path, entry.stamp, dialog.box(), dialog.stem.text().strip()
                ),
                self.mutation_finished,
            )

    def delete_image(self):
        entry = self.selected_entry()
        if not entry:
            return
        if (
            QMessageBox.question(
                self,
                "Move original to app trash?",
                f"Move {entry.path.name} to reversible application trash?\n\nSaved references and local publication evidence will be checked again. Generated versions stay in place.",
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        post, folder, service = self.post, self.folder.currentData(), self.service
        self.run_task(
            "Rechecking all references before moving to trash…",
            lambda: service.trash(post, folder, entry.path, entry.stamp),
            lambda _path: self.mutation_finished(None),
        )

    def open_preview(self, *_args):
        entry = self.selected_entry()
        if entry and self.preview is not None:
            if self.movie:
                self.movie.setPaused(True)
            try:
                PreviewDialog(
                    entry.path.name,
                    self.preview,
                    self,
                    gif_path=entry.path if entry.info and entry.info.animated else None,
                    info=entry.info,
                ).exec()
            finally:
                if self.movie:
                    self.movie.setPaused(False)

    def stop_animation(self):
        if self.movie:
            self.movie.stop()
            self.image_label.setMovie(None)
            self.movie.deleteLater()
            self.movie = None

    def open_editor(self):
        if not self.post:
            return
        # VS Code's registered URL handler uses the existing editor installation.
        path = self.post.path.as_posix()
        url = QUrl()
        url.setScheme("vscode")
        url.setHost("file")
        url.setPath(path if path.startswith("/") else "/" + path)
        QDesktopServices.openUrl(url)

    def open_folder(self):
        folder = self.folder.currentData()
        if folder:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def open_trash(self):
        if self.project:
            path = self.paths.project_data(self.project.root) / "trash"
            path.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def copy_commands(self):
        try:
            if not {"media:prepare", "media:upload"}.issubset(self.project.scripts):
                raise HelperError(
                    "This project does not define media:prepare and media:upload npm scripts."
                )
            scope = self.folder.currentData().relative_to(self.project.public / "images").as_posix()
            QApplication.clipboard().setText(manual_commands(scope))
            if any(entry.info and entry.info.format == "GIF" for entry in self.entries):
                QMessageBox.information(
                    self,
                    "GIF publishing",
                    GIF_NOTICE + "\n\nThe copied commands handle supported static images only.",
                )
            self.statusBar().showMessage(
                "Copied four commands. Run them yourself from the Astro project root."
            )
        except (ValueError, AttributeError) as error:
            self.fail(error)

    def update_actions(self):
        ready = bool(self.project) and not self.busy
        selected = bool(self.post) and ready
        entry = self.selected_entry() if hasattr(self, "table") else None
        draft = selected and self.can_mutate
        for widget in (
            self.year,
            self.search,
            self.post_combo,
            self.new_button,
            self.refresh_button,
        ):
            widget.setEnabled(ready)
        self.configure_button.setEnabled(not self.busy)
        for widget in (self.folder, self.editor_button, self.folder_button, self.command_button):
            widget.setEnabled(selected)
        self.trash_button.setEnabled(ready)
        for widget in (self.paste_button, self.import_button):
            widget.setEnabled(draft)
        self.crop_button.setEnabled(
            bool(
                draft
                and self.can_cleanup
                and entry
                and entry.info
                and not entry.info.animated
                and self.preview is not None
            )
        )
        self.delete_button.setEnabled(
            bool(
                draft
                and self.can_cleanup
                and entry
                and entry.info
                and entry.status == "Not referenced in saved post"
            )
        )
        self.preview_button.setEnabled(bool(entry and self.preview is not None))
        self.notes_button.setEnabled(bool(entry))

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() and self.post and self.can_mutate and not self.busy:
            event.acceptProposedAction()

    def dropEvent(self, event):
        files = [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()]
        self.import_files(files)
        event.acceptProposedAction()

    def closeEvent(self, event):
        if self.busy:
            self.statusBar().showMessage("Wait for the current operation before closing.")
            event.ignore()
            return
        self.image_pool.waitForDone()
        self.stop_animation()
        event.accept()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Native local media workbench for Astro drafts")
    parser.add_argument("--project", type=Path, help="Choose an Astro repository for this launch")
    parser.add_argument(
        "--detach",
        action="store_true",
        help="Launch independently of the terminal; write diagnostics to an application log",
    )
    args = parser.parse_args(argv)
    if args.detach:
        from .launcher import launch_detached

        child_args = ["--project", str(args.project.resolve())] if args.project else []
        try:
            pid, log = launch_detached(child_args)
        except OSError as error:
            parser.exit(1, f"Could not launch Astro Media Helper: {error}\n")
        print(
            f"Started Astro Media Helper (PID {pid}). Close its window to quit.\nDiagnostics: {log}"
        )
        return 0
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("Astro Media Helper")
    app.setOrganizationName("AstroMediaHelper")
    try:
        window = MainWindow(restore=args.project is None)
        if args.project:
            window.configure(args.project)
        window.show()
    except (OSError, ValueError) as error:
        QMessageBox.critical(None, "Astro Media Helper", str(error))
        return 1
    return app.exec()
