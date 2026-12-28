# SPDX-License-Identifier: GPL-2.0-or-later
"""De vraag vóór een actie waarbij data uit de database van de organisatie kan verdwijnen (loskoppelen, gebied
aanpassen). Eén plek, zodat beide vragen zich met het toetsenbord gelijk gedragen.

Annuleren is de veilige knop: de standaard, de knop voor Escape en sluiten, en de knop met de focus als de vraag
verschijnt. Dat laatste regelt Qt niet zelf: bij het tonen krijgt de eerste knop in de rij de focus, en op macOS is
dat de knop die de actie uitvoert. Dan voert spatie haar uit, en bij een knop die autoDefault is ook Enter."""

from __future__ import annotations

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import QMessageBox, QPushButton, QWidget


class Bevestigvraag(QMessageBox):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._annuleren: QPushButton | None = None
        self.setWindowTitle("motomo")
        self.setTextFormat(Qt.TextFormat.PlainText)
        # Geen native venster (NSAlert op macOS met Qt 6): daar is niet zeker waar Return en de focus uitkomen. De
        # optie bestaat vanaf Qt 6.6; Qt 5 gebruikt voor QMessageBox geen native venster.
        optie = getattr(getattr(QMessageBox, "Option", None), "DontUseNativeDialog", None)
        if optie is not None:
            self.setOption(optie, True)

    def zet_knoppen(self, uitvoeren: str, annuleren: str) -> QPushButton:
        """Zet de knop die de actie uitvoert en Annuleren erbij, en geeft de eerste terug. De uitvoerende knop is
        nooit de standaard en geen autoDefault: Enter met de focus erop kiest Annuleren."""
        doen = self.addButton(uitvoeren, QMessageBox.ButtonRole.DestructiveRole)
        self._annuleren = self.addButton(annuleren, QMessageBox.ButtonRole.RejectRole)
        doen.setAutoDefault(False)
        doen.setDefault(False)
        self.setDefaultButton(self._annuleren)
        self.setEscapeButton(self._annuleren)
        return doen

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._annuleren is not None:
            self._annuleren.setFocus()
