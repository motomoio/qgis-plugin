# SPDX-License-Identifier: GPL-2.0-or-later
"""Het venster "Nieuw project" van Mijn projecten (#4426): naam, omschrijving en het gebied. Het netwerk en de
schrijfactie lopen via het tabblad (projects_tab.py); dit venster legt bij Aanmaken vast wat er staat, toetst het
(core/nieuw_project.py) en geeft een `Invoer` door, of toont waarom niet.

Het gebied komt uit een **gebiedsbron** (`Gebiedsbron`): `titel` (de tekst bij het keuzerondje), `widget()` (wat erbij
hoort om te kiezen, of None), `samenvatting()` (wat er nu weg zou gaan, goedkoop: zonder samenvoegen), `bruikbaar()`
(of Aanmaken kan), `voorkeur()` (of de bron bij het openen gekozen moet staan), `volg(terug)` (roept `terug()` als de
samenvatting verandert) en `gebied()` (het `Gebied` bij de klik, op de hoofdthread; gooit `GebiedFout`). Er zijn er
drie: het kaartbeeld, de geselecteerde vlakken van een laag, en gebieden uit de lijst van motomo op naam (#4429,
ui/gebied_zoeker.py). Die laatste heeft netwerk nodig en komt er alleen bij met een `Zoeken` (het TaakBeheer en de
zoekfunctie van het tabblad); hij zoekt vooraf in zijn widget, zodat `gebied()` bij de klik synchroon blijft.

Onder de bronnen staat altijd een regel "Gebied: …" die zegt wat Aanmaken nu zou versturen, en die meeloopt met de
selectie, het kaartbeeld en de keuze van de bron.

De keuzerondjes, de widgets van de bronnen en die regel samen zijn het widget `GebiedKeuze`; "Gebied aanpassen…"
(#4427, gebied_aanpassen_venster.py) gebruikt hetzelfde widget met dezelfde bronnen.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from qgis.core import Qgis, QgsMessageLog, QgsProject, QgsVectorLayer
from qgis.gui import QgsMapLayerComboBox
from qgis.PyQt import sip
from qgis.PyQt.QtCore import QObject, Qt, pyqtSignal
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
from ..core.vorm_uit_qgis import KAARTBEELD, uit_kaartbeeld, uit_selectie
from .gebied_zoeker import ZoekBron, Zoeken

TITEL = "Nieuw project"
AANMAKEN = "Aanmaken"
BEZIG = "Bezig met aanmaken…"
ANNULEREN = "Annuleren"
ABONNEMENT = "Naar je abonnement"
UITLEG = (
    "Het project begint zonder entiteiten; die voeg je daarna toe vanuit het Register. Een vorm uit QGIS gaat "
    "omgerekend naar WGS84 naar motomo; gebieden uit de lijst gaan als de gebieden van motomo zelf."
)
GEBIED = "Gebied: {}"
KIES_LAAG = "kies een laag met vlakken"
GEEN_VLAKKEN = "{laag} heeft geen vlakken"
GEEN_SELECTIE = "nog geen vlakken geselecteerd in {laag}"
EEN_VLAK = "1 geselecteerd vlak uit {laag}"
VLAKKEN = "{aantal} geselecteerde vlakken uit {laag}"
LAAG_WEG = "de laag {laag} is uit het project gehaald; kies opnieuw een laag"
LAAG_WEG_MELDING = "De laag {laag} is uit het project gehaald. Kies opnieuw een laag."
GEEN_KEUZE = "nog niet gekozen; kies hieronder een gebied"


class Gebiedsbron(Protocol):
    titel: str

    def widget(self) -> QWidget | None: ...

    def samenvatting(self) -> str: ...

    def bruikbaar(self) -> bool: ...

    def voorkeur(self) -> bool: ...

    def volg(self, terug: Callable[[], None]) -> None: ...

    def gebied(self) -> Gebied: ...


class KaartbeeldBron(QObject):
    """Het zichtbare kaartbeeld van de kaart van QGIS, ook gedraaid. Een QObject, zodat de verbindingen met de kaart
    vanzelf vervallen als het venster weg is."""

    titel = "Het kaartbeeld"

    def __init__(self, kaart: Callable[[], object | None], parent: QObject | None = None):
        super().__init__(parent)
        self._kaart = kaart
        self._terug: Callable[[], None] = lambda: None
        canvas = kaart()
        for naam in ("extentsChanged", "rotationChanged", "destinationCrsChanged"):
            signaal = getattr(canvas, naam, None)
            if signaal is not None:
                signaal.connect(self._veranderd)

    def _veranderd(self, *_) -> None:
        self._terug()

    def widget(self) -> QWidget | None:
        return None

    def volg(self, terug: Callable[[], None]) -> None:
        self._terug = terug

    def voorkeur(self) -> bool:
        return False

    def bruikbaar(self) -> bool:
        return True

    def samenvatting(self) -> str:
        try:
            return self.gebied().tekst  # het kaartbeeld is klein: dit kost niets
        except GebiedFout as fout:
            return fout.message
        except Exception:
            return KAARTBEELD

    def gebied(self) -> Gebied:
        kaart = self._kaart()
        instellingen = kaart.mapSettings() if kaart is not None else None
        return uit_kaartbeeld(instellingen, QgsProject.instance().transformContext())


def _is_vlakkenlaag(laag) -> bool:
    return isinstance(laag, QgsVectorLayer) and laag.geometryType() == Qgis.GeometryType.Polygon


class SelectieBron(QObject):
    """De geselecteerde vlakken van een vectorlaag in het project. Elke vectorlaag staat in de lijst, zodat een laag
    met lijnen of punten een melding krijgt in plaats van stil te ontbreken.

    Zolang de gebruiker niet zelf een laag koos, volgt de lijst de laag waarin hij vlakken selecteert. Verdwijnt de
    gekozen laag uit het project, dan springt de keuze niet stil naar een andere: de samenvatting zegt dat de laag weg
    is en Aanmaken staat uit tot hij opnieuw kiest. De lijst toont zolang een lege regel: stond daar al de volgende
    laag, dan leek die gekozen terwijl hij niet gold."""

    titel = "De geselecteerde vlakken van een laag"

    def __init__(self, parent: QWidget | None = None, actieve_laag=None):
        super().__init__(parent)
        self._terug: Callable[[], None] = lambda: None
        self._zelf_gekozen = False
        self._weg: str | None = None  # de naam van de gekozen laag die uit het project ging
        project = QgsProject.instance()
        # Vóór de lijst verbinden: die kiest bij het weghalen zelf een andere laag, en Qt roept in volgorde van
        # verbinden aan. Zo zien wij eerst welke laag er gekozen stond.
        project.layersWillBeRemoved.connect(self._lagen_gaan_weg)
        self._lijst = QgsMapLayerComboBox(parent)
        self._lijst.setFilters(Qgis.LayerFilter.VectorLayer)
        self._lijst.setAllowEmptyLayer(False)
        self._voorkeur = _laag_met_selectie(actieve_laag)
        if self._voorkeur is not None:
            self._lijst.setLayer(self._voorkeur)
        self._lijst.activated.connect(self._door_gebruiker)
        self._lijst.layerChanged.connect(self._veranderd)
        project.layersAdded.connect(self._lagen_erbij)
        project.layersRemoved.connect(self._lagen_zijn_weg)
        for laag in project.mapLayers().values():
            self._volg_laag(laag)

    # -- volgen ------------------------------------------------------------------------------------------------

    def _volg_laag(self, laag) -> None:
        if isinstance(laag, QgsVectorLayer):
            laag.selectionChanged.connect(self._selectie_veranderd)

    def _lagen_erbij(self, lagen) -> None:
        for laag in lagen:
            self._volg_laag(laag)

    def _selectie_veranderd(self, *_) -> None:
        laag = self.sender()
        if (
            not self._zelf_gekozen
            and self._weg is None
            and _is_vlakkenlaag(laag)
            and laag.selectedFeatureCount() > 0
            and laag is not self._lijst.currentLayer()
        ):
            self._lijst.setLayer(laag)
        self._terug()

    def _lagen_gaan_weg(self, lagen) -> None:
        ids = {laag if isinstance(laag, str) else laag.id() for laag in lagen}
        huidig = self._lijst.currentLayer()
        if huidig is not None and huidig.id() in ids:
            self._weg = huidig.name()
        self._terug()

    def _lagen_zijn_weg(self, *_) -> None:
        """Na het weghalen heeft de lijst zelf een andere laag gekozen; ging de gekozen laag weg, dan komt daar de lege
        regel voor in de plaats."""
        if self._weg is not None and not sip.isdeleted(self._lijst):
            self._lijst.setAllowEmptyLayer(True)
            self._lijst.setLayer(None)
            self._terug()

    def _door_gebruiker(self, *_) -> None:
        if self._weg is not None:
            laag = self._lijst.currentLayer()
            if laag is None:
                return  # de lege regel: nog steeds geen laag gekozen
            self._lijst.setAllowEmptyLayer(False)
            if self._lijst.currentLayer() is not laag:
                self._lijst.setLayer(laag)
        self._zelf_gekozen = True
        self._weg = None
        self._terug()

    def _veranderd(self, *_) -> None:
        self._terug()

    # -- de bron -----------------------------------------------------------------------------------------------

    def widget(self) -> QWidget | None:
        return self._lijst

    def volg(self, terug: Callable[[], None]) -> None:
        self._terug = terug

    def voorkeur(self) -> bool:
        return self._voorkeur is not None

    def laag(self):
        return self._lijst.currentLayer()

    def kies_laag(self, laag) -> None:
        """Zoals de gebruiker een laag kiest in de lijst."""
        self._lijst.setLayer(laag)
        self._door_gebruiker()

    def bruikbaar(self) -> bool:
        return self._weg is None

    def samenvatting(self) -> str:
        if self._weg is not None:
            return LAAG_WEG.format(laag=self._weg)
        laag = self.laag()
        if laag is None:
            return KIES_LAAG
        if not _is_vlakkenlaag(laag):
            return GEEN_VLAKKEN.format(laag=laag.name())
        aantal = laag.selectedFeatureCount()
        if aantal == 0:
            return GEEN_SELECTIE.format(laag=laag.name())
        return EEN_VLAK.format(laag=laag.name()) if aantal == 1 else VLAKKEN.format(aantal=aantal, laag=laag.name())

    def gebied(self) -> Gebied:
        if self._weg is not None:
            raise GebiedFout(LAAG_WEG_MELDING.format(laag=self._weg))
        return uit_selectie(self.laag(), QgsProject.instance().transformContext())


def _laag_met_selectie(actieve_laag=None):
    """De laag met vlakken en een selectie: de actieve laag eerst, anders de eerste in het project; anders None."""
    if _is_vlakkenlaag(actieve_laag) and actieve_laag.selectedFeatureCount() > 0:
        return actieve_laag
    for laag in QgsProject.instance().mapLayers().values():
        if _is_vlakkenlaag(laag) and laag.selectedFeatureCount() > 0:
            return laag
    return None


def _actieve_laag(kaart: Callable[[], object | None]):
    """De actieve laag van QGIS (`QgsMapCanvas.currentLayer`), of None."""
    try:
        huidige = getattr(kaart(), "currentLayer", None)
        return huidige() if huidige is not None else None
    except Exception:
        return None


def gebiedsbronnen(
    kaart: Callable[[], object | None], parent: QWidget | None = None, zoeken: Zoeken | None = None
) -> list[Gebiedsbron]:
    """De bronnen in de volgorde van het venster. Gekozen staat de eerste met `voorkeur()`, anders de eerste. Zonder
    `zoeken` geen lijst: die heeft het netwerk van het tabblad nodig."""
    bronnen: list[Gebiedsbron] = [KaartbeeldBron(kaart, parent), SelectieBron(parent, _actieve_laag(kaart))]
    if zoeken is not None:
        bronnen.append(ZoekBron(zoeken, parent))
    return bronnen


class GebiedKeuze(QWidget):
    """De gebiedskeuze: een keuzerondje per bron met zijn widget eronder, en de regel "Gebied: …". `veranderd` gaat af
    als de keuze, de samenvatting of iets van een bron verandert (de selectie, het kaartbeeld, de lijst), vóór dit
    widget zijn rondjes en widgets bijwerkt: wie op de keuze leunt (een knop Opslaan), zet zich eerst uit.

    `gekozen`: het rondje dat bij het openen aan staat, of None voor geen (gebied aanpassen: zonder bewuste keuze gaat
    er niets weg). `zet_bezig` zet alles uit zolang een aanvraag loopt; `sluit` maakt de bronnen los."""

    veranderd = pyqtSignal()

    def __init__(self, bronnen: list[Gebiedsbron], parent: QWidget | None = None, gekozen: int | None = 0):
        super().__init__(parent)
        self.bronnen = bronnen
        self._bezig = False
        self._rondjes = QButtonGroup(self)
        self.samenvatting = QLabel(self)
        self.samenvatting.setTextFormat(Qt.TextFormat.PlainText)  # een laagnaam: nooit als HTML
        self.samenvatting.setWordWrap(True)
        kolom = QVBoxLayout(self)
        kolom.setContentsMargins(0, 0, 0, 0)
        for i, bron in enumerate(self.bronnen):
            rondje = QRadioButton(bron.titel, self)
            self._rondjes.addButton(rondje, i)
            kolom.addWidget(rondje)
            extra = bron.widget()
            if extra is not None:
                extra.setParent(self)
                rij = QHBoxLayout()
                rij.setContentsMargins(20, 0, 0, 0)
                rij.addWidget(extra, 1)
                kolom.addLayout(rij)
        kolom.addWidget(self.samenvatting)
        if gekozen is not None:
            self._rondjes.button(gekozen).setChecked(True)
        self._rondjes.idToggled.connect(lambda *_: self._verandering())
        for bron in self.bronnen:
            bron.volg(self._verandering)
        self.ververs()

    def _verandering(self) -> None:
        try:
            self.veranderd.emit()
        finally:
            self.ververs()

    def kies_bron(self, index: int) -> None:
        self._rondjes.button(index).setChecked(True)
        self._verandering()

    def gekozen_index(self) -> int | None:
        index = self._rondjes.checkedId()
        return index if index >= 0 else None

    def gekozen_bron(self) -> Gebiedsbron | None:
        index = self.gekozen_index()
        return None if index is None else self.bronnen[index]

    def zet_bezig(self, bezig: bool) -> None:
        self._bezig = bezig
        self.ververs()

    def ververs(self) -> None:
        """De rondjes, de widgets van de bronnen en de regel "Gebied: …", naar de stand van nu. Loopt ook op signalen
        van de kaart en de lagen: een fout hier mag het venster niet breken."""
        try:
            gekozen = self.gekozen_index()
            for i, bron in enumerate(self.bronnen):
                self._rondjes.button(i).setEnabled(not self._bezig)
                extra = bron.widget()
                if extra is not None:
                    extra.setEnabled(not self._bezig and i == gekozen)
            bron = self.gekozen_bron()
            self.samenvatting.setText(GEBIED.format(bron.samenvatting() if bron is not None else GEEN_KEUZE))
        except Exception as fout:
            QgsMessageLog.logMessage(
                f"gebiedskeuze: bijwerken mislukt: {type(fout).__name__}", "motomo", Qgis.MessageLevel.Warning
            )

    def sluit(self) -> None:
        """Het venster gaat dicht: de bronnen roepen niet meer terug en de zoeker zoekt niets meer."""
        for bron in self.bronnen:
            bron.volg(lambda: None)
            sluit = getattr(bron, "sluit", None)
            if sluit is not None:
                sluit()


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
        zoeken: Zoeken | None = None,
    ):
        super().__init__(parent)
        self.setWindowTitle(TITEL)
        self._maak = maak
        self.stand = "invullen"
        self._melding_bij: tuple[int | None, str] | None = None  # zie `_zet_melding`
        self.naam = QLineEdit(self)
        self.naam.setMaxLength(np.NAAM_MAX)  # Qt telt in UTF-16, net als de dienst
        self.naam.setPlaceholderText("Bijvoorbeeld: Wijk Noord")
        self.omschrijving = QPlainTextEdit(self)
        self.omschrijving.setPlaceholderText(f"Optioneel, hooguit {np.OMSCHRIJVING_MAX} tekens")
        self.omschrijving.setFixedHeight(64)
        bronnen = gebiedsbronnen(kaart, self, zoeken)
        voorkeur = next((i for i, b in enumerate(bronnen) if b.voorkeur()), 0)
        self.keuze = GebiedKeuze(bronnen, self, voorkeur)
        self.bronnen = self.keuze.bronnen
        self.samenvatting = self.keuze.samenvatting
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

        formulier = QFormLayout()
        formulier.addRow("Naam", self.naam)
        formulier.addRow("Omschrijving", self.omschrijving)
        formulier.addRow("Gebied", self.keuze)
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
        self.keuze.veranderd.connect(self._gebied_veranderd)
        self.finished.connect(lambda _code=0: self.keuze.sluit())
        self._toon("invullen")

    # -- standen ---------------------------------------------------------------------------------------------

    def kies_bron(self, index: int) -> None:
        self.keuze.kies_bron(index)

    def gekozen_bron(self) -> Gebiedsbron:
        return self.keuze.gekozen_bron() or self.bronnen[0]

    def _gebied_nu(self) -> tuple[int | None, str]:
        """De gekozen bron en wat die nu zou versturen, in woorden: waaraan te zien is of het gebied veranderde."""
        bron = self.keuze.gekozen_bron()
        return self.keuze.gekozen_index(), bron.samenvatting() if bron is not None else ""

    def _zet_melding(self, tekst: str, *, over_gebied: bool = False) -> None:
        # Bij een melding over het gebied: het gebied van dat moment, of None als de melding daar niet over gaat.
        self._melding_bij = self._gebied_nu() if tekst and over_gebied else None
        self.melding.setText(tekst)
        self.melding.setVisible(bool(tekst))

    def _gebied_veranderd(self) -> None:
        """De bron, de selectie, het kaartbeeld of de lijst gaf een signaal. Een melding over het gebied van de vorige
        klik ("Selecteer eerst…") geldt niet meer zodra dat gebied anders is; een melding over de naam of van de dienst
        blijft staan. Een signaal zonder ander gebied (een zoekresultaat, een selectie in een andere laag) laat de
        melding staan."""
        try:
            if self._melding_bij is not None and self.stand == "invullen" and self._gebied_nu() != self._melding_bij:
                self._zet_melding("")
        finally:
            self._bijwerken()

    def _bijwerken(self) -> None:
        """De gebiedskeuze en Aanmaken, naar de stand van nu. Loopt ook op signalen van de kaart en de lagen: een fout
        hier mag het venster niet breken."""
        try:
            bezig = self.stand == "bezig"
            self.keuze.zet_bezig(bezig)
            self.aanmaken.setEnabled(not bezig and self.gekozen_bron().bruikbaar())
        except Exception as fout:
            QgsMessageLog.logMessage(
                f"nieuw project: bijwerken mislukt: {type(fout).__name__}", "motomo", Qgis.MessageLevel.Warning
            )

    def _toon(self, stand: str, tekst: str = "", *, abonnement: bool = False, over_gebied: bool = False) -> None:
        self.stand = stand
        bezig = stand == "bezig"
        for widget in (self.naam, self.omschrijving, self.annuleren):
            widget.setEnabled(not bezig)
        self.aanmaken.setText(BEZIG if bezig else AANMAKEN)
        self._zet_melding(tekst, over_gebied=over_gebied)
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
        bron = self.gekozen_bron()
        try:
            gebied = bron.gebied()
        except GebiedFout as fout:
            self._toon("invullen", fout.message, over_gebied=True)
            return
        except Exception as fout:
            self._mislukt(fout)
            return
        try:
            invoer = np.invoer(self.naam.text(), self.omschrijving.toPlainText(), gebied)
        except GebiedFout as fout:
            self._toon("invullen", fout.message, over_gebied=fout.message == np.TE_GROOT)
            return
        except Exception as fout:
            self._mislukt(fout)
            return
        self._toon("bezig")
        try:
            self._maak(invoer)
        except Exception as fout:
            # Het tabblad vangt zijn eigen fouten; dit is de laatste vangst, zodat het venster nooit op bezig blijft.
            self._mislukt(fout)

    def _mislukt(self, fout: BaseException) -> None:
        # Gelogd als typenaam: een tekst kan iets gevoeligs bevatten.
        QgsMessageLog.logMessage(f"nieuw project mislukt: {type(fout).__name__}", "motomo", Qgis.MessageLevel.Warning)
        self._toon("invullen", np.MISLUKT_IN_PLUGIN)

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
    zoeken: Zoeken | None = None,
) -> NieuwProjectVenster:
    """Maakt en toont het venster zonder eigen lus; `gesloten(venster)` loopt als het dichtgaat. Niet modaal: met het
    venster open kan de gebruiker nog in- en uitzoomen en vlakken selecteren; de regel "Gebied: …" loopt mee, en wat
    geldt wordt bij Aanmaken gelezen."""
    venster = NieuwProjectVenster(maak, open_url, abonnement_url, kaart, parent, zoeken)
    venster.setModal(False)
    venster.finished.connect(lambda _code=0: gesloten(venster))
    venster.show()
    venster.raise_()
    venster.activateWindow()
    return venster
