"""Widget that paints the newest video frame, scaled with the aspect ratio kept."""

from __future__ import annotations

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtGui import QImage, QPainter, QPaintEvent
from PySide6.QtWidgets import QSizePolicy, QWidget


class PreviewWidget(QWidget):
    """Shows one image at a time, letterboxed on black."""

    def __init__(self, parent: QWidget | None = None) -> None:
        """Create an empty preview."""
        super().__init__(parent)
        self._image: QImage | None = None
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)

    def set_image(self, image: QImage | None) -> None:
        """Replace the displayed frame (``None`` clears to black) and repaint."""
        self._image = image
        self.update()

    def image_size(self) -> QSize | None:
        """Return the size of the current frame, if any."""
        return None if self._image is None else self._image.size()

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt naming)
        """Preferred size: a portrait phone shape."""
        return QSize(420, 800)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 (Qt naming)
        """Paint the frame centred, as large as fits."""
        painter = QPainter(self)
        painter.fillRect(self.rect(), Qt.GlobalColor.black)
        if self._image is None or self._image.isNull():
            return
        target = self._image.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
        left = (self.width() - target.width()) // 2
        top = (self.height() - target.height()) // 2
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawImage(QRect(left, top, target.width(), target.height()), self._image)
