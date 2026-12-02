"""The "waiting for phone" page: LAN addresses, port and the pairing QR code."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QComboBox, QLabel, QVBoxLayout, QWidget

from mirror.config import PAIRING_SCHEME
from mirror.ui.qr import make_qr_image


def pairing_uri(address: str, port: int) -> str:
    """Return the text encoded in the QR code, ``phonemirror://<ip>:<port>``."""
    return f"{PAIRING_SCHEME}://{address}:{port}"


class PairingPanel(QWidget):
    """Shows how to connect the phone. Shown whenever no phone is connected."""

    def __init__(self, parent: QWidget | None = None) -> None:
        """Build the page; call :meth:`set_endpoint` to fill it in."""
        super().__init__(parent)
        self._port = 0

        self._title = QLabel("Waiting for phone")
        font = self._title.font()
        font.setPointSize(font.pointSize() + 6)
        font.setBold(True)
        self._title.setFont(font)

        self._qr = QLabel()
        self._qr.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._address = QLabel()
        self._address.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        address_font = self._address.font()
        address_font.setPointSize(address_font.pointSize() + 3)
        self._address.setFont(address_font)

        self._chooser = QComboBox()
        self._chooser.setToolTip("This laptop has several network addresses. Pick the Wi-Fi one.")
        self._chooser.currentTextChanged.connect(self._show_address)

        self._hint = QLabel()
        self._hint.setWordWrap(True)
        self._hint.setMinimumWidth(400)
        self._hint.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self._hint.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self._error = QLabel()
        self._error.setWordWrap(True)
        self._error.setMinimumWidth(400)
        self._error.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self._error.setStyleSheet("color: #c62828; font-weight: bold;")
        self._error.hide()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(12)
        layout.addStretch(1)
        for widget in (self._title, self._error, self._qr, self._address, self._chooser, self._hint):
            layout.addWidget(widget, alignment=Qt.AlignmentFlag.AlignHCenter)
        layout.addStretch(1)

    def set_endpoint(self, addresses: list[str], port: int) -> None:
        """Show the given LAN addresses and port; the first address is preselected."""
        self._port = port
        self._chooser.blockSignals(True)
        self._chooser.clear()
        self._chooser.addItems(addresses)
        self._chooser.blockSignals(False)
        self._chooser.setVisible(len(addresses) > 1)
        usb = f"USB: run  adb reverse tcp:{port} tcp:{port}  then connect the phone to 127.0.0.1:{port}"
        if addresses:
            self._hint.setText(
                "Scan the code with the PhoneMirror app, or type the address above.\n"
                "Phone and laptop must be on the same Wi-Fi.\n" + usb
            )
            self._show_address(addresses[0])
        else:
            self._qr.clear()
            self._address.setText("No network connection found")
            self._hint.setText("Connect this laptop to Wi-Fi, or use a cable.\n" + usb)

    def set_error(self, message: str | None) -> None:
        """Show a problem (for example the port is in use), or clear it with ``None``."""
        self._error.setVisible(bool(message))
        self._error.setText(message or "")
        self._title.setText("Not listening" if message else "Waiting for phone")

    def _show_address(self, address: str) -> None:
        if not address:
            return
        self._address.setText(f"{address}:{self._port}")
        self._qr.setPixmap(QPixmap.fromImage(make_qr_image(pairing_uri(address, self._port))))
