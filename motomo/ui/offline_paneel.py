# SPDX-License-Identifier: GPL-2.0-or-later
"""Het paneel "Offline kopie" in "Mijn projecten": per laag van een offline project wanneer hij is gekopieerd en, als er
is vergeleken met de catalogus, of de bron nieuwer is. Met de knop en het menu per rij vraagt het lid om te verversen
(#4840). Toont en vraagt alleen; lezen, vergelijken en verversen doet de aanroeper."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence

from qgis.PyQt import sip
from qgis.PyQt.QtCore import QPoint, Qt, QTimer, pyqtSignal
from qgis.PyQt.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core.offline_stand import MOMENTOPNAME, ONBEKEND, OfflineLaag, oudste, tijd_tekst
from .offline_venster import ANNULEREN

KOP = "Offline kopie"
KOLOMMEN = ("Laag", "Stand")
NIET_VERGELEKEN = (
    "Je ziet wanneer elke laag is gekopieerd. Met een sessie en verbinding zie je ook of de bron nieuwer is."
)
VERGELEKEN = "Vergeleken met motomo."
LEESRECHT_ONBEKEND = "Vergeleken met motomo. Of je de tabellen nog mag lezen, is niet gecontroleerd."
ANDERE_ORGANISATIE = "Niet vergeleken: de organisatie waarmee je bent ingelogd kent de projecten van deze kopie niet."
KOPIE_ONLEESBAAR = "Het GeoPackage van deze kopie is niet te lezen. Staat het nog naast het project?"
GEEN_LAGEN = "In dit project staan geen lagen van motomo meer."
OUDSTE = "Oudste laag: gekopieerd op {tijd}."
GEKOPIEERD = "gekopieerd op {tijd}"
MOMENTOPNAME_VAN = MOMENTOPNAME + " van {tijd}"
BRON_BIJGEWERKT = "bron toen bijgewerkt op {tijd}"
KNOP_VERVERS = "Ververs verouderde lagen"
ACTIE_VERVERS = "Ververs deze laag"
TIP_VERVERS = "Haal de stand van nu op voor de lagen waarvan de bron nieuwer is."
TIP_GEEN_SESSIE = "Log in om lagen te verversen."
TIP_NIET_VERGELEKEN = "De kopie is nog niet met motomo vergeleken."
TIP_NIETS_VEROUDERD = "Geen enkele laag is verouderd."
TIP_BEZIG = "Er wordt al ververst."

LAAG_ID = Qt.ItemDataRole.UserRole  # op kolom 0 van elke rij


def stand_tekst(laag: OfflineLaag, stand: str | None) -> str:
    """De tekst in de kolom "Stand"; `stand` is None als de laag niet is vergeleken."""
    if laag.kopie is None:
        return stand or ONBEKEND
    if stand is None:
        return GEKOPIEERD.format(tijd=tijd_tekst(laag.kopie.gekopieerd_op))
    if stand == MOMENTOPNAME:
        return MOMENTOPNAME_VAN.format(tijd=tijd_tekst(laag.kopie.gekopieerd_op))
    return stand


def _stand_tip(laag: OfflineLaag) -> str:
    if laag.kopie is None:
        return ""
    regels = [GEKOPIEERD.format(tijd=tijd_tekst(laag.kopie.gekopieerd_op))]
    if laag.kopie.bron_bijgewerkt:
        regels.append(BRON_BIJGEWERKT.format(tijd=tijd_tekst(laag.kopie.bron_bijgewerkt)))
    return "\n".join(regels)


class OfflinePaneel(QWidget):
    ververs_gevraagd = pyqtSignal(object)  # None: de knop; anders een tuple met één laag-id
    annuleren_gevraagd = pyqtSignal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.kop = QLabel(KOP, self)
        letter = self.kop.font()
        letter.setBold(True)
        self.kop.setFont(letter)
        self.regel = QLabel(self)
        self.regel.setWordWrap(True)
        self.oudste = QLabel(self)
        self.oudste.setWordWrap(True)
        self.boom = QTreeWidget(self)
        self.boom.setHeaderLabels(KOLOMMEN)
        self.boom.setRootIsDecorated(False)
        kop = self.boom.header()
        kop.setStretchLastSection(False)
        kop.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        kop.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.boom.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.boom.customContextMenuRequested.connect(self._menu)
        self._per_laag: frozenset[str] = frozenset()

        self.ververs = QPushButton(KNOP_VERVERS, self)
        self.ververs.setMinimumWidth(1)  # de knop bepaalt niet hoe smal het dock kan
        self.ververs.clicked.connect(lambda: self._vraag_verversen(None))
        knoprij = QHBoxLayout()
        knoprij.addWidget(self.ververs)
        knoprij.addStretch(1)

        self._voortgangsrij = QWidget(self)
        self.voortgang = QLabel(self._voortgangsrij)
        self.voortgang.setTextFormat(Qt.TextFormat.PlainText)
        self.voortgang.setWordWrap(True)
        self.voortgang.setMinimumWidth(1)  # een lange tabelnaam is één woord: die verbreedt het paneel niet
        self.annuleren = QPushButton(ANNULEREN, self._voortgangsrij)
        self.annuleren.clicked.connect(self.annuleren_gevraagd)
        rij = QHBoxLayout(self._voortgangsrij)
        rij.setContentsMargins(0, 0, 0, 0)
        rij.addWidget(self.voortgang, 1)
        rij.addWidget(self.annuleren)
        self._voortgangsrij.hide()

        kolom = QVBoxLayout(self)
        kolom.setContentsMargins(0, 0, 0, 0)
        for widget in (self.kop, self.regel, self.oudste, self.boom):
            kolom.addWidget(widget)
        kolom.addLayout(knoprij)
        kolom.addWidget(self._voortgangsrij)
        self.zet_verversen(TIP_NIET_VERGELEKEN, ())

    def toon(self, lagen: Sequence[OfflineLaag], standen: Mapping[str, str] | None, regel: str) -> None:
        """Vervangt de inhoud. `standen` (per laag-id) is None als er niet is vergeleken; een laag die erin ontbreekt
        toont zijn datum. Zonder lagen of zonder leesbare kopie staat die uitleg op de plek van `regel`."""
        if not lagen:
            regel = GEEN_LAGEN
        elif all(laag.kopie is None for laag in lagen):
            regel = KOPIE_ONLEESBAAR
        self.regel.setText(regel)
        eerste = oudste(lagen)
        self.oudste.setText(OUDSTE.format(tijd=tijd_tekst(eerste)) if eerste else "")
        self.oudste.setVisible(eerste is not None)
        self.boom.clear()
        for laag in lagen:
            rij = QTreeWidgetItem(self.boom, [laag.naam, stand_tekst(laag, (standen or {}).get(laag.laag_id))])
            rij.setData(0, LAAG_ID, laag.laag_id)
            rij.setToolTip(0, laag.naam)  # in een smal dock past de naam niet naast de datum
            rij.setToolTip(1, _stand_tip(laag))

    def zet_verversen(self, reden: str, per_laag: Collection[str]) -> None:
        """De knop staat aan als `reden` leeg is, anders is `reden` de uitleg. `per_laag`: de laag-id's waarvoor het
        menu van de rij verversen aanbiedt."""
        self.ververs.setEnabled(not reden)
        self.ververs.setToolTip(reden or TIP_VERVERS)
        self._per_laag = frozenset(per_laag)

    def zet_bezig(self, tekst: str | None, annuleerbaar: bool = True) -> None:
        """Toont de voortgang met `tekst`; None haalt hem weg."""
        self.voortgang.setText(tekst or "")
        self.voortgang.setToolTip(tekst or "")  # ook leesbaar als een smal dock hem afkapt
        self.annuleren.setEnabled(annuleerbaar)
        self._voortgangsrij.setVisible(tekst is not None)

    def _menu(self, plek: QPoint) -> None:
        rij = self.boom.itemAt(plek)
        if rij is None:
            return
        laag_id = rij.data(0, LAAG_ID)  # niet de rij zelf: `toon` kan de boom vullen terwijl het menu open staat
        menu = QMenu(self)
        menu.aboutToHide.connect(menu.deleteLater)
        actie = menu.addAction(ACTIE_VERVERS)
        actie.setEnabled(laag_id in self._per_laag)
        actie.triggered.connect(lambda: self._vraag_verversen((laag_id,)))
        menu.popup(self.boom.viewport().mapToGlobal(plek))  # geen `exec`: er loopt geen geneste eventlus

    def _vraag_verversen(self, laag_ids: tuple[str, ...] | None) -> None:
        """Uitgesteld: wie het signaal afhandelt mag events verwerken, en dat mag niet binnen een klik of menukeuze."""

        def geef() -> None:
            if not sip.isdeleted(self):
                self.ververs_gevraagd.emit(laag_ids)

        QTimer.singleShot(0, geef)
