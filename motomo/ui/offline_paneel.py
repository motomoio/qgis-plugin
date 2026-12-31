# SPDX-License-Identifier: GPL-2.0-or-later
"""Het paneel "Offline kopie" in "Mijn projecten": per laag van een offline project wanneer hij is gekopieerd en, als er
is vergeleken met de catalogus, of de bron nieuwer is. Toont alleen; lezen en vergelijken doet de aanroeper."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import QHeaderView, QLabel, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget

from ..core.offline_stand import MOMENTOPNAME, ONBEKEND, OfflineLaag, oudste, tijd_tekst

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
        kolom = QVBoxLayout(self)
        kolom.setContentsMargins(0, 0, 0, 0)
        for widget in (self.kop, self.regel, self.oudste, self.boom):
            kolom.addWidget(widget)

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
