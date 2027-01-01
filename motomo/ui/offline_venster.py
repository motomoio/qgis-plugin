# SPDX-License-Identifier: GPL-2.0-or-later
"""De vensters en teksten van "Maak offline map…" in Mijn projecten (motomoio/core#4838): het overzicht vooraf (wat mee
gaat, wat niet mee kan, wat een verbinding nodig blijft hebben) met de keuze van de map, en de vraag na afloop of het
offline project open moet. Het werk zelf start het tabblad (projects_tab.py)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core.offline_inventaris import REDEN_ANDERE_DATABASE, Inventaris, NietMee
from ..core.offline_kopie import Paden
from ..tasks.offline_kopie import MAP_BESTAAT as MAP_BESTAAT  # dezelfde teksten als de taak
from ..tasks.offline_kopie import MISLUKT as MISLUKT
from ..tasks.offline_kopie import Gekopieerd

KNOP_OFFLINE = "Maak offline map…"
TIP_OFFLINE = "Maak een map met een kopie van de lagen van motomo, om zonder verbinding mee te werken."
TIP_GEEN_LAGEN = "Er staan geen lagen van motomo in het geopende QGIS-project."
TIP_GEEN_SESSIE = "Log in om een offline map te maken."
TIP_BEZIG = "Er wordt al een offline map gemaakt."

CONTROLEREN = "De lagen worden gecontroleerd…"
BEGINNEN = "De offline map wordt gemaakt…"
TABEL_REGEL = "Tabel {nummer} van {totaal}: {tabel}"
ANNULEREN = "Annuleren"
WORDT_GEANNULEERD = "Wordt geannuleerd…"

TITEL = "Offline map maken"
UITLEG = (
    "Motomo maakt een map met een kopie van je QGIS-project en de data van deze lagen. Van elke laag gaat alle data "
    "mee die je mag zien, ook wat een filter nu verbergt. Je geopende project blijft zoals het is."
)
KOP_LAAG = "Laag"
KOP_RIJEN = "Aantal rijen of reden"
GROEP_MEE = "Gaat mee"
GROEP_NIET_MEE = "Kan niet mee"
GROEP_VERBINDING = "Werkt alleen met een verbinding"
RIJEN_ONBEKEND = "onbekend"
NIETS_MEE = "Geen enkele laag van motomo kan mee. Een offline map maken kan nu niet."
ANDERE_ORGANISATIE = (
    "De lagen van motomo in dit project horen niet bij de database van je login. Log in bij de organisatie van dit "
    "project en probeer het opnieuw."
)
MAP_LABEL = "Bewaren in"
MAP_KIEZEN = "Kies een map"
KIEZEN = "Kies…"
MAKEN = "Maak offline map"
MAP_WEG = "Kies een map die bestaat."

GEEN_SERVICE = (
    "Een offline map maken kan niet: de beveiligde verbinding met de database is niet ingesteld. Zie het logboek."
)
ONBEREIKBAAR = "De database is niet te bereiken of weigerde de login. Er is geen offline map gemaakt."
ANDERE_LOGIN = (
    "QGIS gebruikt nog de verbinding van een ander account. Herstart QGIS en probeer het opnieuw. Er is geen offline "
    "map gemaakt."
)
PROJECT_GEWISSELD = "Er is een ander QGIS-project geopend. Er is geen offline map gemaakt."

KLAAR_MELDING = "De offline map staat in {map}."
KOLOMMEN_TEKST = "Als tekst opgeslagen: {kolommen}."
LAGEN_NIET_MEE = "Niet meegegaan: {lagen}."
OPENEN_VRAAG = "De offline map is klaar. Wil je het offline project nu openen?"
NIET_IN_MAP = "Deze lagen staan er niet in:"
OPENEN = "Openen"
NIET_OPENEN = "Niet nu"


def tekst_kolommen(gekopieerd: Sequence[Gekopieerd]) -> list[str]:
    """De kolommen die in de kopie tekst werden, elk één keer: twee kopieën van één tabel hebben dezelfde kolommen."""
    return list(dict.fromkeys(f"{kopie.brontabel}.{kolom}" for kopie in gekopieerd for kolom in kopie.tekst_kolommen))


def klaar_tekst(doel: Paden, gekopieerd: Sequence[Gekopieerd], niet_mee: Sequence[NietMee]) -> str:
    """De melding na afloop: waar de map staat, welke kolommen tekst werden en welke lagen er niet in staan."""
    delen = [KLAAR_MELDING.format(map=doel.map)]
    kolommen = tekst_kolommen(gekopieerd)
    if kolommen:
        delen.append(KOLOMMEN_TEKST.format(kolommen=", ".join(kolommen)))
    if niet_mee:
        delen.append(LAGEN_NIET_MEE.format(lagen=", ".join(laag.naam for laag in niet_mee)))
    return " ".join(delen)


class OfflineVenster(QDialog):
    """Het overzicht. `gevraagd` komt bij "Maak offline map" met een bestaande map; het tabblad sluit het venster als
    de taak begint, of houdt het open met `toon_fout`."""

    gevraagd = pyqtSignal()

    def __init__(self, inventaris: Inventaris, voorstel_map: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle(TITEL)
        uitleg = QLabel(UITLEG, self)
        uitleg.setWordWrap(True)
        self.lijst = QTreeWidget(self)
        self.lijst.setColumnCount(2)
        self.lijst.setHeaderLabels([KOP_LAAG, KOP_RIJEN])
        self.lijst.setSelectionMode(QTreeWidget.SelectionMode.NoSelection)
        self._groep(GROEP_MEE, [(naam, _rijen(bron.rijen)) for bron in inventaris.mee for naam in bron.laag_namen])
        self._groep(GROEP_NIET_MEE, [(laag.naam, laag.reden) for laag in inventaris.niet_mee])
        self._groep(GROEP_VERBINDING, [(naam, "") for naam in inventaris.verbinding_nodig])
        self.lijst.resizeColumnToContents(0)
        self.map = QLineEdit(voorstel_map, self)
        self.kies_map = QPushButton(KIEZEN, self)
        self.fout = QLabel(self)
        self.fout.setWordWrap(True)
        self.fout.setStyleSheet("color: #c62828;")
        self.maken = QPushButton(MAKEN, self)
        self.maken.setDefault(True)
        self.maken.setEnabled(bool(inventaris.mee))
        self.annuleren = QPushButton(ANNULEREN, self)
        self.toon_fout("" if inventaris.mee else _niets_mee(inventaris))

        map_rij = QHBoxLayout()
        map_rij.addWidget(QLabel(MAP_LABEL, self))
        map_rij.addWidget(self.map, 1)
        map_rij.addWidget(self.kies_map)
        knoppen = QHBoxLayout()
        knoppen.addStretch(1)
        knoppen.addWidget(self.annuleren)
        knoppen.addWidget(self.maken)
        kolom = QVBoxLayout(self)
        kolom.addWidget(uitleg)
        kolom.addWidget(self.lijst, 1)
        kolom.addLayout(map_rij)
        kolom.addWidget(self.fout)
        kolom.addLayout(knoppen)
        self.resize(560, 420)

        self.kies_map.clicked.connect(self._kies_map)
        self.maken.clicked.connect(self._maken)
        self.annuleren.clicked.connect(self.reject)

    def _groep(self, titel: str, regels: Sequence[tuple[str, str]]) -> None:
        if not regels:
            return
        groep = QTreeWidgetItem(self.lijst, [titel, ""])
        for naam, tekst in regels:
            regel = QTreeWidgetItem(groep, [naam, tekst])
            regel.setToolTip(0, naam)
            regel.setToolTip(1, tekst)
        groep.setExpanded(True)

    def gekozen_map(self) -> str:
        return self.map.text().strip()

    def toon_fout(self, tekst: str) -> None:
        self.fout.setText(tekst)
        self.fout.setVisible(bool(tekst))

    def _maken(self) -> None:
        gekozen = self.gekozen_map()
        if not gekozen or not Path(gekozen).is_dir():
            self.toon_fout(MAP_WEG)
            return
        self.toon_fout("")
        self.gevraagd.emit()

    def _kies_map(self) -> None:
        gekozen = QFileDialog.getExistingDirectory(self, MAP_KIEZEN, self.gekozen_map())
        if gekozen:
            self.map.setText(gekozen)


class OpenenVraag(QMessageBox):
    """Na afloop: het offline project openen of niet, met per laag die er niet in staat de reden."""

    def __init__(self, niet_mee: Sequence[NietMee], parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle(TITEL)
        self.setIcon(QMessageBox.Icon.Question)
        self.setTextFormat(Qt.TextFormat.PlainText)
        # Alles in de tekst zelf: of Qt de extra uitleg (`informativeText`) als HTML leest, verschilt per versie.
        regels = [f"{laag.naam}: {laag.reden}" for laag in niet_mee]
        self.setText("\n".join([OPENEN_VRAAG, "", NIET_IN_MAP, *regels] if regels else [OPENEN_VRAAG]))
        self.openen = self.addButton(OPENEN, QMessageBox.ButtonRole.AcceptRole)
        self.niet_nu = self.addButton(NIET_OPENEN, QMessageBox.ButtonRole.RejectRole)
        self.setDefaultButton(self.openen)
        self.setEscapeButton(self.niet_nu)


def _niets_mee(inventaris: Inventaris) -> str:
    elders = all(laag.reden == REDEN_ANDERE_DATABASE for laag in inventaris.niet_mee)
    return ANDERE_ORGANISATIE if elders and inventaris.niet_mee else NIETS_MEE


def _rijen(aantal: int | None) -> str:
    return RIJEN_ONBEKEND if aantal is None else f"{aantal:,}".replace(",", ".")
