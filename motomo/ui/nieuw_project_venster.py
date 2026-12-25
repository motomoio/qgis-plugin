# SPDX-License-Identifier: GPL-2.0-or-later
"""Het venster "Nieuw project" van Mijn projecten (#4426): naam, omschrijving en het gebied. Het netwerk en de
schrijfactie lopen via het tabblad (projects_tab.py); dit venster legt bij Aanmaken vast wat er staat, toetst het
(core/nieuw_project.py) en geeft een `Invoer` door, of toont waarom niet.

Het gebied komt uit een **gebiedsbron**: een object met `titel` (de tekst bij het keuzerondje), `widget()` (wat erbij
hoort om te kiezen, of None) en `gebied()` (het `Gebied` bij de klik, op de hoofdthread; gooit `GebiedFout`). Nu zijn
er twee: het kaartbeeld en de geselecteerde vlakken van een laag. Een gebied kiezen uit een lijst op naam (#4429) is
een derde bron in `gebiedsbronnen()`, zonder dat dit venster verandert.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from qgis.core import Qgis, QgsMessageLog, QgsProject, QgsVectorLayer
from qgis.gui import QgsMapLayerComboBox
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import (
    QButtonGroup,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from ..core import nieuw_project as np
from ..core.nieuw_project import Gebied, GebiedFout, Invoer
from ..core.vorm_uit_qgis import uit_kaartbeeld, uit_selectie

TITEL = "Nieuw project"
AANMAKEN = "Aanmaken"
BEZIG = "Bezig met aanmaken…"
ANNULEREN = "Annuleren"
ABONNEMENT = "Naar je abonnement"
UITLEG = (
    "Het project begint zonder entiteiten; die voeg je daarna toe vanuit het Register. Het gebied gaat als vorm naar "
    "motomo, omgerekend naar WGS84."
)


class Gebiedsbron(Protocol):
    titel: str

    def widget(self) -> QWidget | None: ...

    def gebied(self) -> Gebied: ...


class KaartbeeldBron:
    """Het zichtbare kaartbeeld van de kaart van QGIS, ook gedraaid."""

    titel = "Het kaartbeeld"

    def __init__(self, kaart: Callable[[], object | None]):
        self._kaart = kaart

    def widget(self) -> QWidget | None:
        return None

    def gebied(self) -> Gebied:
        kaart = self._kaart()
        instellingen = kaart.mapSettings() if kaart is not None else None
        return uit_kaartbeeld(instellingen, QgsProject.instance().transformContext())


class SelectieBron:
    """De geselecteerde vlakken van een vectorlaag in het project. Elke vectorlaag staat in de lijst, zodat een laag
    met lijnen of punten een melding krijgt in plaats van stil te ontbreken."""

    titel = "De geselecteerde vlakken van een laag"

    def __init__(self, parent: QWidget | None = None):
        self._lijst = QgsMapLayerComboBox(parent)
        self._lijst.setFilters(Qgis.LayerFilter.VectorLayer)
        self._lijst.setAllowEmptyLayer(False)
        voorkeur = _laag_met_selectie()
        if voorkeur is not None:
            self._lijst.setLayer(voorkeur)

    def widget(self) -> QWidget | None:
        return self._lijst

    def laag(self):
        return self._lijst.currentLayer()

    def kies_laag(self, laag) -> None:
        self._lijst.setLayer(laag)

    def gebied(self) -> Gebied:
        return uit_selectie(self.laag(), QgsProject.instance().transformContext())


def _laag_met_selectie():
    """De eerste laag met vlakken en een selectie; anders None (de lijst kiest dan zelf de eerste)."""
    for laag in QgsProject.instance().mapLayers().values():
        if (
            isinstance(laag, QgsVectorLayer)
            and laag.geometryType() == Qgis.GeometryType.Polygon
            and laag.selectedFeatureCount() > 0
        ):
            return laag
    return None


def gebiedsbronnen(kaart: Callable[[], object | None], parent: QWidget | None = None) -> list[Gebiedsbron]:
    """De bronnen in de volgorde van het venster; de eerste staat gekozen."""
    return [KaartbeeldBron(kaart), SelectieBron(parent)]


class NieuwProjectVenster(QDialog):
    """Standen: `invullen` en `bezig` (de aanvraag loopt; niets is te wijzigen en het venster gaat niet dicht). Het
    tabblad roept `fout` aan na een weigering (terug naar `invullen`) en `sluit_zonder_antwoord` als het dock sluit of
    de gebruiker uitlogt. `maak(invoer)` start de aanvraag; een fout daarin zet het venster terug."""

    def __init__(
        self,
        maak: Callable[[Invoer], None],
        open_url: Callable[[str], None],
        abonnement_url: str,
        kaart: Callable[[], object | None],
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setWindowTitle(TITEL)
        self._maak = maak
        self.stand = "invullen"
        self.naam = QLineEdit(self)
        self.naam.setMaxLength(np.NAAM_MAX)  # Qt telt in UTF-16, net als de dienst
        self.naam.setPlaceholderText("Bijvoorbeeld: Wijk Noord")
        self.omschrijving = QPlainTextEdit(self)
        self.omschrijving.setPlaceholderText(f"Optioneel, hooguit {np.OMSCHRIJVING_MAX} tekens")
        self.omschrijving.setFixedHeight(64)
        self.bronnen = gebiedsbronnen(kaart, self)
        self._rondjes = QButtonGroup(self)
        self.uitleg = QLabel(UITLEG, self)
        self.uitleg.setWordWrap(True)
        self.melding = QLabel(self)
        self.melding.setTextFormat(Qt.TextFormat.PlainText)  # de tekst van de dienst: nooit als HTML
        self.melding.setWordWrap(True)
        self.melding.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.abonnement = QPushButton(ABONNEMENT, self)
        self.abonnement.setFlat(True)
        self.aanmaken = QPushButton(AANMAKEN, self)
        self.aanmaken.setDefault(True)
        self.annuleren = QPushButton(ANNULEREN, self)

        gebied = QVBoxLayout()
        for i, bron in enumerate(self.bronnen):
            rondje = QRadioButton(bron.titel, self)
            self._rondjes.addButton(rondje, i)
            gebied.addWidget(rondje)
            extra = bron.widget()
            if extra is not None:
                extra.setParent(self)
                rij = QHBoxLayout()
                rij.setContentsMargins(20, 0, 0, 0)
                rij.addWidget(extra, 1)
                gebied.addLayout(rij)
        formulier = QFormLayout()
        formulier.addRow("Naam", self.naam)
        formulier.addRow("Omschrijving", self.omschrijving)
        formulier.addRow("Gebied", gebied)
        knoppen = QHBoxLayout()
        knoppen.addWidget(self.abonnement)
        knoppen.addStretch(1)
        knoppen.addWidget(self.annuleren)
        knoppen.addWidget(self.aanmaken)
        kolom = QVBoxLayout(self)
        kolom.addLayout(formulier)
        kolom.addWidget(self.uitleg)
        kolom.addWidget(self.melding)
        kolom.addLayout(knoppen)

        self.aanmaken.clicked.connect(lambda: self._aanmaken())
        self.annuleren.clicked.connect(self.reject)
        self.abonnement.clicked.connect(lambda: open_url(abonnement_url))
        self._rondjes.idToggled.connect(lambda *_: self._bijwerken())
        self.kies_bron(0)
        self._toon("invullen")

    # -- standen ---------------------------------------------------------------------------------------------

    def kies_bron(self, index: int) -> None:
        self._rondjes.button(index).setChecked(True)
        self._bijwerken()

    def _gekozen(self) -> Gebiedsbron:
        return self.bronnen[max(self._rondjes.checkedId(), 0)]

    def _bijwerken(self) -> None:
        gekozen = self._rondjes.checkedId()
        bezig = self.stand == "bezig"
        for i, bron in enumerate(self.bronnen):
            self._rondjes.button(i).setEnabled(not bezig)
            extra = bron.widget()
            if extra is not None:
                extra.setEnabled(not bezig and i == gekozen)

    def _toon(self, stand: str, tekst: str = "", *, abonnement: bool = False) -> None:
        self.stand = stand
        bezig = stand == "bezig"
        for widget in (self.naam, self.omschrijving, self.annuleren):
            widget.setEnabled(not bezig)
        self.aanmaken.setEnabled(not bezig)
        self.aanmaken.setText(BEZIG if bezig else AANMAKEN)
        self.melding.setText(tekst)
        self.melding.setVisible(bool(tekst))
        self.abonnement.setVisible(abonnement)
        self._bijwerken()

    def fout(self, tekst: str, abonnement: bool = False) -> None:
        """Een weigering of een fout vóór het verzoek: terug naar invullen, met de tekst."""
        self._toon("invullen", tekst, abonnement=abonnement)

    def sluit_zonder_antwoord(self) -> None:
        """Het tabblad sluit het venster (dock dicht, uitgelogd): niets wordt verstuurd."""
        self.stand = "invullen"
        self.done(QDialog.DialogCode.Rejected)
        self.deleteLater()

    # -- acties ----------------------------------------------------------------------------------------------

    def _aanmaken(self) -> None:
        if self.stand != "invullen":
            return
        try:
            gebied = self._gekozen().gebied()
            invoer = np.invoer(self.naam.text(), self.omschrijving.toPlainText(), gebied)
        except GebiedFout as fout:
            self._toon("invullen", fout.message)
            return
        except Exception as fout:
            # Gelogd als typenaam: een tekst kan iets gevoeligs bevatten.
            QgsMessageLog.logMessage(
                f"nieuw project: gebied lezen mislukt: {type(fout).__name__}", "motomo", Qgis.MessageLevel.Warning
            )
            self._toon("invullen", np.MISLUKT_IN_PLUGIN)
            return
        self._toon("bezig")
        self._maak(invoer)

    def reject(self) -> None:
        if self.stand == "bezig":
            return  # de aanvraag loopt: eerst de uitkomst
        super().reject()

    def closeEvent(self, event) -> None:
        if self.stand == "bezig":
            event.ignore()
            return
        super().closeEvent(event)


def open_venster(
    maak: Callable[[Invoer], None],
    open_url: Callable[[str], None],
    abonnement_url: str,
    kaart: Callable[[], object | None],
    parent: QWidget | None,
    gesloten: Callable[[NieuwProjectVenster], None],
) -> NieuwProjectVenster:
    """Maakt en toont het venster zonder eigen lus; `gesloten(venster)` loopt als het dichtgaat. Niet modaal: met het
    venster open kan de gebruiker nog in- en uitzoomen en vlakken selecteren; wat geldt, wordt bij Aanmaken gelezen."""
    venster = NieuwProjectVenster(maak, open_url, abonnement_url, kaart, parent)
    venster.setModal(False)
    venster.finished.connect(lambda _code=0: gesloten(venster))
    venster.show()
    venster.raise_()
    venster.activateWindow()
    return venster
