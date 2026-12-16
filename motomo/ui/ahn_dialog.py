# SPDX-License-Identifier: GPL-2.0-or-later
"""Het venster van de knop "AHN": variant, stap, gebied en map. Het venster blijft open zolang de dienst de
aanvraag nog niet heeft aangenomen, zodat een weigering (te groot, buiten Nederland) er direct in staat."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from qgis.core import QgsProject
from qgis.PyQt.QtCore import pyqtSignal
from qgis.PyQt.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from ..api.errors import ApiError, NotLoggedIn
from ..tasks.ahn import UitsnedeFout

VARIANTEN = (
    ("dtm", "Terreinmodel (dtm, zonder bebouwing en begroeiing)"),
    ("dsm", "Oppervlaktemodel (dsm, met bebouwing)"),
)
STAPPEN = ((0.5, "0,5 m"), (1.0, "1 m"), (2.0, "2 m"), (5.0, "5 m"))
STANDAARD_STAP = 0.5

TITEL = "AHN-hoogtemodel"
KAARTBEELD_ONBEKEND = "Het kaartbeeld is niet te bepalen; zoom de kaart naar het gebied en probeer het opnieuw."
MAP_KIEZEN = "Kies een map"
ONVERWACHT = "De AHN-uitsnede is mislukt."
BEZET_TEKST = "De raster-dienst is nu druk bezet. Probeer het over een paar minuten opnieuw."
VERLOPEN_TEKST = "De uitsnede is niet meer beschikbaar: de link is verlopen of de uitsnede is al opgehaald."


@dataclass(frozen=True)
class AhnKeuze:
    variant: Literal["dtm", "dsm"]
    step_m: float
    gebied: Literal["project", "kaartbeeld"]
    map: str


def standaard_map() -> str:
    """De map van het QGIS-project, anders de thuismap."""
    projectmap = QgsProject.instance().homePath()
    return projectmap if projectmap and Path(projectmap).is_dir() else str(Path.home())


def _getal(waarde: float) -> str:
    return f"{waarde:g}".replace(".", ",")


def te_groot_advies(gebied: str, step_m: float | None) -> str:
    """Wat de gebruiker kan doen: een grotere stap (niet als de grootste al staat) en een kleiner gebied
    (bij het project het kaartbeeld, bij het kaartbeeld verder inzoomen)."""
    kleiner = "het kaartbeeld" if gebied == "project" else "zoom verder in"
    if step_m is not None and step_m >= max(waarde for waarde, _ in STAPPEN):
        return f"Kies {kleiner}." if gebied == "project" else "Zoom verder in."
    return f"Kies een grotere stap of {kleiner}."


def te_groot_tekst(fout: ApiError, keuze: AhnKeuze | None = None) -> str:
    geschat, maximum = fout.details.get("geschat_gb"), fout.details.get("max_gb")
    if all(isinstance(w, (int, float)) and not isinstance(w, bool) for w in (geschat, maximum)):
        advies = te_groot_advies(keuze.gebied if keuze else "project", keuze.step_m if keuze else None)
        return f"De uitsnede is naar schatting {_getal(geschat)} GB; het maximum is {_getal(maximum)} GB. {advies}"
    return fout.message


def ahn_foutmelding(fout: BaseException, keuze: AhnKeuze | None = None) -> str:
    """De tekst voor de gebruiker bij een mislukte uitsnede; `keuze` stemt het advies bij TE_GROOT af."""
    if isinstance(fout, ApiError):
        if fout.code == "TE_GROOT":
            return te_groot_tekst(fout, keuze)
        if fout.status == 503:  # BEZET, ook na de herhalingen
            return BEZET_TEKST
        if fout.status == 404 and fout.code == "NOT_FOUND":
            return VERLOPEN_TEKST
        return fout.message  # BUITEN_NEDERLAND, ONGELDIG en de rest: de tekst van de dienst
    if isinstance(fout, (NotLoggedIn, UitsnedeFout)):
        return fout.message
    return ONVERWACHT


class AhnDialog(QDialog):
    gevraagd = pyqtSignal(object)  # een AhnKeuze

    def __init__(self, project_naam: str, heeft_gebied: bool, map: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle(f"{TITEL}: {project_naam}")
        self.variant = QComboBox(self)
        for waarde, tekst in VARIANTEN:
            self.variant.addItem(tekst, waarde)
        self.stap = QComboBox(self)
        for waarde, tekst in STAPPEN:
            self.stap.addItem(tekst, waarde)
        self.stap.setCurrentIndex(self.stap.findData(STANDAARD_STAP))
        self.gebied_project = QRadioButton("Het gebied van het project", self)
        self.gebied_kaartbeeld = QRadioButton("Het kaartbeeld", self)
        self.gebied_project.setEnabled(heeft_gebied)
        if not heeft_gebied:
            self.gebied_project.setToolTip("Dit project heeft geen gebied")
        (self.gebied_project if heeft_gebied else self.gebied_kaartbeeld).setChecked(True)
        self.map = QLineEdit(map, self)
        self.kies_map = QPushButton("Kies…", self)
        self.fout = QLabel(self)
        self.fout.setWordWrap(True)
        self.fout.setStyleSheet("color: #c62828;")
        self.fout.setVisible(False)
        self.aanvragen = QPushButton("Aanvragen", self)
        self.aanvragen.setDefault(True)
        self.annuleren = QPushButton("Annuleren", self)

        map_rij = QHBoxLayout()
        map_rij.addWidget(self.map, 1)
        map_rij.addWidget(self.kies_map)
        gebied = QVBoxLayout()
        gebied.addWidget(self.gebied_project)
        gebied.addWidget(self.gebied_kaartbeeld)
        formulier = QFormLayout()
        formulier.addRow("Model", self.variant)
        formulier.addRow("Stap", self.stap)
        formulier.addRow("Gebied", gebied)
        formulier.addRow("Bewaren in", map_rij)
        knoppen = QHBoxLayout()
        knoppen.addStretch(1)
        knoppen.addWidget(self.annuleren)
        knoppen.addWidget(self.aanvragen)
        kolom = QVBoxLayout(self)
        kolom.addLayout(formulier)
        kolom.addWidget(self.fout)
        kolom.addLayout(knoppen)

        self.kies_map.clicked.connect(self._kies_map)
        self.aanvragen.clicked.connect(self._aanvragen)
        self.annuleren.clicked.connect(self.reject)

    def keuze(self) -> AhnKeuze:
        return AhnKeuze(
            variant=self.variant.currentData(),
            step_m=self.stap.currentData(),
            gebied="project" if self.gebied_project.isChecked() else "kaartbeeld",
            map=self.map.text().strip(),
        )

    def zet_bezig(self, bezig: bool) -> None:
        for widget in (self.variant, self.stap, self.gebied_project, self.gebied_kaartbeeld, self.map, self.kies_map):
            widget.setEnabled(not bezig)
        if not bezig and self.gebied_project.toolTip():
            self.gebied_project.setEnabled(False)  # een project zonder gebied biedt alleen het kaartbeeld
        self.aanvragen.setEnabled(not bezig)
        self.aanvragen.setText("Bezig met aanvragen…" if bezig else "Aanvragen")

    def toon_fout(self, tekst: str) -> None:
        self.fout.setText(tekst)
        self.fout.setVisible(bool(tekst))

    def _aanvragen(self) -> None:
        self.toon_fout("")
        self.gevraagd.emit(self.keuze())

    def _kies_map(self) -> None:
        gekozen = QFileDialog.getExistingDirectory(self, MAP_KIEZEN, self.map.text())
        if gekozen:
            self.map.setText(gekozen)
