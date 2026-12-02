"""Settings dialog: save folder and port."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QWidget,
)

from mirror.config import MAX_PORT, MIN_PORT


class SettingsDialog(QDialog):
    """Lets the user pick the recordings folder and the listening port."""

    def __init__(
        self, save_dir: Path, port: int, *, port_locked: bool = False, parent: QWidget | None = None
    ) -> None:
        """Build the dialog.

        :param save_dir: the current recordings folder.
        :param port: the port currently in use.
        :param port_locked: disable the port field (a phone is connected, and
            changing the port would cut it off).
        """
        super().__init__(parent)
        self.setWindowTitle("Settings")

        self._folder = QLineEdit(str(save_dir))
        self._folder.setMinimumWidth(320)
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        folder_row = QHBoxLayout()
        folder_row.addWidget(self._folder, 1)
        folder_row.addWidget(browse)

        self._port = QSpinBox()
        self._port.setRange(MIN_PORT, MAX_PORT)
        self._port.setValue(min(max(port, MIN_PORT), MAX_PORT))
        self._port.setEnabled(not port_locked)
        port_note = QLabel(
            "Disconnect the phone to change the port."
            if port_locked
            else "The phone must use the same port. The firewall rule must allow it."
        )
        port_note.setWordWrap(True)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        form = QFormLayout(self)
        form.addRow("Save recordings to", folder_row)
        form.addRow("Port", self._port)
        form.addRow("", port_note)
        form.addRow(buttons)

    def save_dir(self) -> Path:
        """The folder in the field, as an absolute path."""
        return Path(self._folder.text().strip()).expanduser().absolute()

    def port(self) -> int:
        """The port in the field."""
        return self._port.value()

    def accept(self) -> None:
        """Close with OK only if the folder exists or can be created."""
        if not self._folder.text().strip():
            QMessageBox.warning(self, "Settings", "Choose a folder for the recordings.")
            return
        try:
            self.save_dir().mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            QMessageBox.warning(self, "Settings", f"Cannot use this folder:\n{exc}")
            return
        super().accept()

    def _browse(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Recordings folder", self._folder.text())
        if chosen:
            self._folder.setText(str(Path(chosen)))
