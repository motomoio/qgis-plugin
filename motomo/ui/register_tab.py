# SPDX-License-Identifier: GPL-2.0-or-later
"""Het tabblad "Register": zoeken in het openbare register van bronnen en entiteiten, met of zonder inloggen."""

from __future__ import annotations

import math
from collections.abc import Iterable
from typing import Callable

from qgis.core import QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsProject, QgsTask
from qgis.PyQt.QtCore import Qt, QTimer
from qgis.PyQt.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..api.client import ApiClient
from ..api.errors import ApiError
from ..api.records import Bbox, Record, RecordPage, search
from .login_panel import open_url_in_browser
from .taken import TaakBeheer

ONVERWACHT = "Het register doorzoeken is mislukt."
BEZIG = "Bezig met zoeken…"
GEEN_RESULTATEN = "Geen resultaten."
KAARTBEELD_ONBEKEND = (
    'Het kaartbeeld is niet te bepalen, dus er is niet gezocht. Zet "alleen in kaartbeeld" uit om overal te zoeken.'
)
SOORTEN = (("Entiteiten", "entiteiten"), ("Bronnen", "bronnen"))
VERVERSING = {
    "P1D": "dagelijks",
    "P1W": "wekelijks",
    "P1M": "maandelijks",
    "P3M": "per kwartaal",
    "P6M": "halfjaarlijks",
    "P1Y": "jaarlijks",
}


def verversing_tekst(iso: str | None) -> str:
    if not iso:
        return ""
    return "Verversing: " + VERVERSING.get(iso, iso)


def begrens_wgs84(west: float, zuid: float, oost: float, noord: float) -> Bbox | None:
    """Houdt een bbox binnen de wereld (±180/±90); None als er niets bruikbaars overblijft."""
    if not all(math.isfinite(waarde) for waarde in (west, zuid, oost, noord)):
        return None
    west, oost = max(west, -180.0), min(oost, 180.0)
    zuid, noord = max(zuid, -90.0), min(noord, 90.0)
    if west >= oost or zuid >= noord:
        return None
    return (west, zuid, oost, noord)


def kaartbeeld_wgs84(canvas) -> Bbox | None:
    """Het zichtbare kaartbeeld als (west, zuid, oost, noord) in EPSG:4326, begrensd op de wereld;
    None als dat niet te bepalen is."""
    try:
        bron = canvas.mapSettings().destinationCrs()
        if not bron.isValid():
            return None
        doel = QgsCoordinateReferenceSystem("EPSG:4326")
        extent = QgsCoordinateTransform(bron, doel, QgsProject.instance()).transformBoundingBox(canvas.extent())
        if extent.isEmpty() or extent.isNull():
            return None
        return begrens_wgs84(extent.xMinimum(), extent.yMinimum(), extent.xMaximum(), extent.yMaximum())
    except Exception:
        return None


class RecordRow(QWidget):
    """Eén regel in de lijst: titel, verversing, het label "in je catalogus" en de link naar motomo.nl."""

    def __init__(self, record: Record, open_url: Callable[[str], None], parent: QWidget | None = None):
        super().__init__(parent)
        self.record = record
        self.titel = QLabel(record.title, self)
        lettertype = self.titel.font()
        lettertype.setBold(True)
        self.titel.setFont(lettertype)
        self.titel.setWordWrap(True)
        self.verversing = QLabel(verversing_tekst(record.update_frequency), self)
        self.verversing.setVisible(bool(self.verversing.text()))
        self.in_catalogus = QLabel("in je catalogus", self)
        self.in_catalogus.setHidden(True)
        self.bekijk = QPushButton("Bekijk op motomo.nl", self)
        self.bekijk.setFlat(True)
        self.bekijk.setEnabled(record.web_url is not None)
        if record.web_url is not None:
            url = record.web_url
            self.bekijk.clicked.connect(lambda: open_url(url))
        self.setToolTip(record.description)

        onder = QHBoxLayout()
        onder.setContentsMargins(0, 0, 0, 0)
        onder.addWidget(self.verversing)
        onder.addWidget(self.in_catalogus)
        onder.addStretch(1)
        onder.addWidget(self.bekijk)
        kolom = QVBoxLayout(self)
        kolom.setContentsMargins(4, 2, 4, 2)
        kolom.addWidget(self.titel)
        kolom.addLayout(onder)

    def set_in_catalogus(self, ja: bool) -> None:
        self.in_catalogus.setVisible(ja)


class RegisterTab(QWidget):
    def __init__(
        self,
        client: ApiClient,
        melding: Callable[[str], None],
        kaartbeeld: Callable[[], Bbox | None] = lambda: None,
        open_url: Callable[[str], None] = open_url_in_browser,
        vertraging_ms: int = 400,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._client = client
        self._melding = melding
        self._kaartbeeld = kaartbeeld
        self._open_url = open_url
        self._volgnummer = 0  # alleen het antwoord op de laatste aanvraag mag de lijst bijwerken
        self._beheer = TaakBeheer()  # houdt lopende taken in leven en schermt hun terugroep af
        self._geladen = False
        self._weergegeven: dict | None = None  # parameters van wat er nu in de lijst staat
        self._volgende: int | None = None
        self._in_catalogus: frozenset[str] = frozenset()
        self.bezig = False

        self.zoek = QLineEdit(self)
        self.zoek.setPlaceholderText("Zoek in het register…")
        self.zoek.setClearButtonEnabled(True)
        self.soort = QComboBox(self)
        for tekst, _ in SOORTEN:
            self.soort.addItem(tekst)
        self.alleen_kaartbeeld = QCheckBox("alleen in kaartbeeld", self)
        self.status = QLabel(self)
        self.lijst = QListWidget(self)
        self.lijst.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        self.meer = QPushButton("Meer laden", self)
        self.meer.setHidden(True)

        self.tijdklok = QTimer(self)
        self.tijdklok.setSingleShot(True)
        self.tijdklok.setInterval(vertraging_ms)
        self.tijdklok.timeout.connect(lambda: self._zoeken(0))

        rij = QHBoxLayout()
        rij.setContentsMargins(0, 0, 0, 0)
        rij.addWidget(self.soort)
        rij.addWidget(self.alleen_kaartbeeld, 1)
        kolom = QVBoxLayout(self)
        kolom.addWidget(self.zoek)
        kolom.addLayout(rij)
        kolom.addWidget(self.status)
        kolom.addWidget(self.lijst, 1)
        kolom.addWidget(self.meer)

        self.zoek.textChanged.connect(lambda _: self.tijdklok.start())
        self.soort.currentIndexChanged.connect(lambda _: self.tijdklok.start())
        self.alleen_kaartbeeld.toggled.connect(lambda _: self.tijdklok.start())
        self.meer.clicked.connect(self._meer_laden)
        self.destroyed.connect(self._beheer.sluit)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._geladen:
            # De eerste keer dat het tabblad zichtbaar wordt: het hele register, zodat het niet leeg begint.
            self._geladen = True
            self._zoeken(0)

    def markeer_in_catalogus(self, ids: Iterable[str]) -> None:
        """Zet het label "in je catalogus" op de regels waarvan `Record.id` in `ids` zit."""
        self._in_catalogus = frozenset(ids)
        for i in range(self.lijst.count()):
            self._markeer(self.lijst.itemWidget(self.lijst.item(i)))

    def _markeer(self, rij: RecordRow) -> None:
        rij.set_in_catalogus(rij.record.id in self._in_catalogus)

    def _zoeken(self, offset: int, parameters: dict | None = None) -> None:
        self.tijdklok.stop()
        if parameters is None:
            bbox = self._kaartbeeld() if self.alleen_kaartbeeld.isChecked() else None
            if self.alleen_kaartbeeld.isChecked() and bbox is None:
                # Niet stil zonder bbox zoeken: dat toont ook resultaten buiten het kaartbeeld.
                self._volgnummer += 1  # een lopende aanvraag mag deze melding niet overschrijven
                self.bezig = False
                self._melding(KAARTBEELD_ONBEKEND)
                self._status_bijwerken()
                return
            parameters = {
                "collection": SOORTEN[self.soort.currentIndex()][1],
                "q": self.zoek.text(),
                "bbox": bbox,
            }
        self._volgnummer += 1
        volgnummer = self._volgnummer
        self.bezig = True
        self.status.setText(BEZIG)
        self.meer.setEnabled(False)

        def werk(task: QgsTask):
            # Draait buiten de hoofdthread: geen widgets aanraken.
            return search(self._client, offset=offset, **parameters)

        def klaar(fout: BaseException | None, pagina: RecordPage | None) -> None:
            self._klaar(volgnummer, offset, parameters, fout, pagina)

        self._beheer.start("motomo: register doorzoeken", werk, klaar)

    def annuleer(self) -> None:
        """Lopende taken afbreken (dock gesloten); een latere terugroep raakt het tabblad niet meer."""
        self._beheer.annuleer()
        self._volgnummer += 1
        self.bezig = False
        if self._weergegeven is None:
            self._geladen = False  # er staat niets in de lijst: bij het volgende tonen opnieuw laden
        self._status_bijwerken()

    def sluit(self) -> None:
        """Bij unload: annuleren en daarna nooit meer een terugroep uitvoeren."""
        self._beheer.sluit()

    def _meer_laden(self) -> None:
        if self._volgende is not None and not self.bezig and self._weergegeven is not None:
            self._zoeken(self._volgende, self._weergegeven)

    def _klaar(self, volgnummer, offset, parameters, fout, pagina) -> None:
        # Op de hoofdthread. Een oudere aanvraag is ingehaald: zijn antwoord en zijn fout zijn niet meer van belang.
        if volgnummer != self._volgnummer:
            return
        self.bezig = False
        if fout is not None:
            self._melding(fout.message if isinstance(fout, ApiError) else ONVERWACHT)
            self._status_bijwerken()
            return
        if pagina is None:  # de taak is afgebroken
            self._status_bijwerken()
            return
        if offset == 0:
            self.lijst.clear()
        for record in pagina.items:
            self._toevoegen(record)
        self._weergegeven = parameters
        self._volgende = pagina.next_offset
        self._matched = pagina.matched
        self._status_bijwerken()

    def _toevoegen(self, record: Record) -> None:
        rij = RecordRow(record, self._open_url)
        self._markeer(rij)
        item = QListWidgetItem(self.lijst)
        item.setSizeHint(rij.sizeHint())
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsSelectable)
        self.lijst.setItemWidget(item, rij)

    def _status_bijwerken(self) -> None:
        if self._weergegeven is None:
            self.status.setText("")
        elif self.lijst.count() == 0:
            self.status.setText(GEEN_RESULTATEN)
        else:
            self.status.setText(f"{self.lijst.count()} van {self._matched}")
        self.meer.setEnabled(True)
        self.meer.setVisible(self._volgende is not None)
