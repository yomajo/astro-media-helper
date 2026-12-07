"""Native preview and crop controls. Display pixels map to oriented original pixels."""

from __future__ import annotations

import math
from datetime import date

from PIL import Image
from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QImage, QMovie, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsView,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
)

from .media import ImageInfo


def qt_image(image: Image.Image) -> QImage:
    rgba = image.convert("RGBA")
    return QImage(
        rgba.tobytes(), rgba.width, rgba.height, rgba.width * 4, QImage.Format.Format_RGBA8888
    ).copy()


def gif_movie(path, info: ImageInfo, bounds: QSize, parent) -> QMovie:
    movie = QMovie(str(path), parent=parent)
    movie.setCacheMode(QMovie.CacheMode.CacheNone)
    size = QSize(info.width, info.height)
    if size.width() > bounds.width() or size.height() > bounds.height():
        size.scale(bounds, Qt.AspectRatioMode.KeepAspectRatio)
    movie.setScaledSize(size)
    return movie


class ImageView(QGraphicsView):
    selection_changed = Signal()

    def __init__(self, image: QImage, *, crop: bool = False, parent=None):
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.picture = self.scene().addPixmap(QPixmap.fromImage(image))
        self.setSceneRect(QRectF(0, 0, image.width(), image.height()))
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setBackgroundBrush(QColor("#30343b"))
        self.crop_mode = crop
        self.rectangle: QGraphicsRectItem | None = None
        self.start = None
        self.ratio: float | None = None
        self.setMinimumSize(420, 300)

    def fit(self):
        self.fitInView(self.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)

    def showEvent(self, event):
        super().showEvent(event)
        self.fit()

    def wheelEvent(self, event):
        factor = 1.2 if event.angleDelta().y() > 0 else 1 / 1.2
        scale = self.transform().m11() * factor
        if 0.02 < scale < 32:
            self.scale(factor, factor)

    def mousePressEvent(self, event):
        if self.crop_mode and event.button() == Qt.MouseButton.LeftButton:
            point = self.mapToScene(event.position().toPoint())
            # Drag an existing selection to move it. Drag outside it to draw a new rectangle.
            if self.rectangle and self.rectangle.sceneBoundingRect().contains(point):
                super().mousePressEvent(event)
                return
            bounds = self.sceneRect()
            if bounds.contains(point):
                self.start = point
                if self.rectangle:
                    self.scene().removeItem(self.rectangle)
                self.rectangle = self.scene().addRect(
                    QRectF(point, point), QPen(QColor("#f6bb56"), 2)
                )
                self.rectangle.setFlag(QGraphicsRectItem.GraphicsItemFlag.ItemIsMovable, True)
                self.rectangle.setBrush(QColor(246, 187, 86, 35))
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.start is not None and self.rectangle:
            point = self.mapToScene(event.position().toPoint())
            bounds = self.sceneRect()
            x = max(0, min(point.x(), bounds.width()))
            y = max(0, min(point.y(), bounds.height()))
            dx, dy = x - self.start.x(), y - self.start.y()
            if self.ratio:
                width = min(abs(dx), abs(dy) * self.ratio)
                dx = math.copysign(width, dx)
                dy = math.copysign(width / self.ratio, dy)
            end = self.start + type(self.start)(dx, dy)
            self.rectangle.setRect(QRectF(self.start, end).normalized())
            self.selection_changed.emit()
            return
        super().mouseMoveEvent(event)
        if self.crop_mode:
            self.selection_changed.emit()

    def mouseReleaseEvent(self, event):
        if self.start is not None:
            self.start = None
            self.selection_changed.emit()
            return
        super().mouseReleaseEvent(event)
        self.selection_changed.emit()


class PreviewDialog(QDialog):
    def __init__(self, title: str, image: QImage, parent=None, *, gif_path=None, info=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(960, 720)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Wheel to zoom · drag to pan"))
        self.view = ImageView(image)
        layout.addWidget(self.view)
        fit = QPushButton("Fit to window")
        fit.clicked.connect(self.view.fit)
        layout.addWidget(fit)
        self.movie = None
        if gif_path is not None and info is not None:
            self.movie = gif_movie(gif_path, info, QSize(image.width(), image.height()), self)
            self.movie.frameChanged.connect(self.update_frame)
            pause = QPushButton("Pause / Resume Animation")
            pause.clicked.connect(self.toggle_animation)
            layout.addWidget(pause)
            self.finished.connect(self.stop_animation)
            self.movie.start()

    def update_frame(self, _frame):
        if self.movie:
            self.view.picture.setPixmap(self.movie.currentPixmap())

    def toggle_animation(self):
        if self.movie:
            self.movie.setPaused(self.movie.state() == QMovie.MovieState.Running)

    def stop_animation(self, _result):
        if self.movie:
            self.movie.stop()
            self.movie.deleteLater()
            self.movie = None


class CropDialog(QDialog):
    def __init__(self, image: QImage, info: ImageInfo, stem: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Crop · Save as New Image")
        self.resize(960, 760)
        self.info = info
        layout = QVBoxLayout(self)
        layout.addWidget(
            QLabel(
                "Drag outside the selection to draw; drag inside to move. Original stays intact."
            )
        )
        self.view = ImageView(image, crop=True)
        self.view.setDragMode(QGraphicsView.DragMode.NoDrag)
        layout.addWidget(self.view)
        self.coordinates = QLabel("Draw a rectangle to select a crop.")
        layout.addWidget(self.coordinates)
        form = QFormLayout()
        self.aspect = QComboBox()
        for label, ratio in [
            ("Free", None),
            ("Square · 1:1", 1),
            ("Landscape · 4:3", 4 / 3),
            ("Landscape · 16:9", 16 / 9),
            ("Portrait · 3:4", 3 / 4),
        ]:
            self.aspect.addItem(label, ratio)
        self.aspect.currentIndexChanged.connect(self.change_ratio)
        form.addRow("Aspect ratio (next selection)", self.aspect)
        self.stem = QLineEdit(stem)
        form.addRow("New filename stem", self.stem)
        layout.addLayout(form)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        self.save = buttons.button(QDialogButtonBox.StandardButton.Save)
        self.save.setText("Save as New Image")
        self.save.setEnabled(False)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.view.selection_changed.connect(self.update_coordinates)

    def change_ratio(self):
        self.view.ratio = self.aspect.currentData()

    def box(self):
        if not self.view.rectangle:
            return None
        rect = self.view.rectangle.mapRectToScene(self.view.rectangle.rect())
        bounds = self.view.sceneRect()
        if not bounds.contains(rect) or rect.width() < 1 or rect.height() < 1:
            return None
        return (
            max(0, math.floor(rect.left() * self.info.width / bounds.width())),
            max(0, math.floor(rect.top() * self.info.height / bounds.height())),
            min(self.info.width, math.ceil(rect.right() * self.info.width / bounds.width())),
            min(self.info.height, math.ceil(rect.bottom() * self.info.height / bounds.height())),
        )

    def update_coordinates(self):
        box = self.box()
        self.save.setEnabled(box is not None)
        self.coordinates.setText(
            f"Original pixels: {box} · {box[2] - box[0]} × {box[3] - box[1]}"
            if box
            else "Draw a selection fully inside the image."
        )


class NewPostDialog(QDialog):
    def __init__(self, year: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("New Markdown draft")
        self.resize(520, 360)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.year = QLineEdit(year)
        self.title = QLineEdit()
        self.stem = QLineEdit()
        self.date = QLineEdit(date.today().isoformat())
        self.url = QLineEdit()
        self.url.setPlaceholderText("Optional, e.g. /posts/example/")
        for label, widget in [
            ("Year folder", self.year),
            ("Title", self.title),
            ("Filename stem", self.stem),
            ("Local date", self.date),
            ("Explicit public URL", self.url),
        ]:
            form.addRow(label, widget)
        layout.addLayout(form)
        label = QLabel(
            "Creates .md with draft: true. Default URL uses the content ID, including the year folder. An explicit path overrides it; slug does not."
        )
        label.setWordWrap(True)
        layout.addWidget(label)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Create Draft")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self):
        return (
            self.year.text().strip(),
            self.title.text().strip(),
            self.stem.text().strip(),
            self.date.text().strip(),
            self.url.text().strip(),
        )
