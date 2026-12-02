"""Render a QR code as a ``QImage`` without needing Pillow."""

from __future__ import annotations

import qrcode
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage


def make_qr_image(text: str, size: int = 260) -> QImage:
    """Return a square black-on-white QR code for ``text``, about ``size`` pixels wide."""
    code = qrcode.QRCode(border=4, error_correction=qrcode.constants.ERROR_CORRECT_M)
    code.add_data(text)
    code.make(fit=True)
    matrix = code.get_matrix()  # includes the quiet-zone border
    modules = len(matrix)
    image = QImage(modules, modules, QImage.Format.Format_RGB32)
    image.fill(0xFFFFFFFF)
    for y, row in enumerate(matrix):
        for x, dark in enumerate(row):
            if dark:
                image.setPixel(x, y, 0xFF000000)
    scale = max(1, size // modules)  # whole-pixel modules keep the edges sharp
    return image.scaled(
        modules * scale,
        modules * scale,
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.FastTransformation,
    )
