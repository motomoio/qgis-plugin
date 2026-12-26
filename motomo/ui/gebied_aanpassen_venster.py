# SPDX-License-Identifier: GPL-2.0-or-later
"""Het venster "Gebied aanpassen" van Mijn projecten (#4427): wat het project nu heeft, in woorden; een nieuw gebied
uit de gebiedskeuze van "Nieuw project…" (`GebiedKeuze`: kaartbeeld, selectie of de lijst van motomo); de gevolgen
uit de proefstand; en Opslaan. Het netwerk en de schrijfactie lopen via het tabblad (projects_tab.py).

De volgorde, en wat ervoor zorgt dat er nooit iets anders wordt opgeslagen dan wat de gebruiker zag:
1. "Bekijk gevolgen" legt het gebied vast en maakt het lichaam (core/gebied_aanpassen.py, `lichaam`): die bytes gaan
   naar de proefstand, en dezelfde bytes later naar het opslaan. Er wordt niets opnieuw opgebouwd.
2. Het antwoord telt alleen als het bij de laatste aanvraag hoort (volgnummer) en de keuze sindsdien niet veranderde.
   Elke verandering van de keuze, de selectie of het kaartbeeld laat de proefstand vervallen en zet Opslaan uit.
3. Opslaan rekent het gebied van nu nog één keer uit en vergelijkt de bytes met de vastgelegde; verdwijnt er data,
   dan eerst een bevestiging (Annuleren is de standaard; Enter bevestigt nooit). De taak van het tabblad vraagt vlak
   voor het opslaan de proefstand nog eens (`gebied_aanpassen.opslaan`).

Opslaan is nooit de standaardknop en geen knop hier is autoDefault: Enter in een lijst, keuzelijst of op een
nevenknop komt nooit bij Opslaan uit, en een Enter op Opslaan zelf doet niets (alleen klikken of spatie). Wat uitgaat
terwijl Opslaan aan staat, zet eerst Opslaan uit. Namen van de dienst zijn platte tekst.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from qgis.core import Qgis, QgsMessageLog
from qgis.PyQt import sip
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import QDialog, QHBoxLayout, QLabel, QMessageBox, QPushButton, QVBoxLayout, QWidget

from ..api.catalog import Proefstand
from ..core import gebied_aanpassen as ga
from ..core.nieuw_project import Gebied, GebiedFout
from .gebied_zoeker import ZoekBron, Zoeken
from .nieuw_project_venster import GebiedKeuze, gebiedsbronnen
from .taken import afgeschermd

TITEL = "Gebied aanpassen: {project}"
NU = "Nu: {gebied}"
NIEUW = "Nieuw gebied:"
BEKIJK = "Bekijk gevolgen"
OPSLAAN = "Opslaan"
BEZIG = "Bezig met opslaan…"
ANNULEREN = "Annuleren"
ABONNEMENT = "Naar je abonnement"
TOCH_OPSLAAN = "Toch opslaan"
KIES_EERST = "Kies eerst een nieuw gebied."
VERANDERD_NA_PROEF = "Het gebied is veranderd sinds je de gevolgen bekeek. Bekijk ze opnieuw voordat je opslaat."
UITLEG = (
    "Opslaan kan pas als je de gevolgen van precies dit gebied hebt bekeken. Verandert de keuze, de selectie of het "
    "kaartbeeld daarna, dan bekijk je ze opnieuw."
)
ROOD = "color: #c62828; font-weight: bold;"


@dataclass(frozen=True)
class Vastgelegd:
    """Wat de proefstand kreeg en gaf: het lichaam (de bytes die ook het opslaan stuurt), het gebied, wat de gebruiker
    daarmee weghaalt of vervangt, de proefstand en het project zoals het bij het openen was (die twee voor de controle
    vlak voor het opslaan)."""

    lichaam: bytes
    gebied: Gebied
    proefstand: Proefstand
    wijziging: ga.Wijziging
    basis: ga.Basis


def _waarde(x):
    return getattr(x, "value", x)


def _is_enter(event) -> bool:
    """Return of Enter (het numerieke blok)."""
    return _waarde(event.key()) in (_waarde(Qt.Key.Key_Return), _waarde(Qt.Key.Key_Enter))


class _Knop(QPushButton):
    """Nooit de standaardknop van het venster. `enter_klikt`: Enter klikt op de knop zelf (nooit een herhaalde Enter);
    anders slikt de knop Enter, zodat hij ook niet naar het venster gaat."""

    def __init__(self, tekst: str, parent: QWidget | None = None, enter_klikt: bool = False):
        super().__init__(tekst, parent)
        self._enter_klikt = enter_klikt
        self.setAutoDefault(False)
        self.setDefault(False)

    def keyPressEvent(self, event) -> None:
        if _is_enter(event):
            event.accept()
            if self._enter_klikt and not event.isAutoRepeat() and self.isEnabled():
                self.click()
            return
        super().keyPressEvent(event)


def bevestig_venster(parent: QWidget | None, tekst: str) -> tuple[QMessageBox, QPushButton]:
    """De bevestiging als er data verdwijnt. Platte tekst (namen van de dienst); Annuleren is de standaard, ook voor
    Escape en sluiten; "Toch opslaan" is geen autoDefault, zodat Enter met de focus erop Annuleren kiest."""
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle("motomo")
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(tekst)
    # Geen native venster (NSAlert op macOS met Qt 6): daar is niet zeker dat Return op Annuleren uitkomt. De optie
    # bestaat vanaf Qt 6.6; Qt 5 gebruikt voor QMessageBox geen native venster.
    optie = getattr(getattr(QMessageBox, "Option", None), "DontUseNativeDialog", None)
    if optie is not None:
        box.setOption(optie, True)
    toch = box.addButton(TOCH_OPSLAAN, QMessageBox.ButtonRole.DestructiveRole)
    annuleren = box.addButton(ANNULEREN, QMessageBox.ButtonRole.RejectRole)
    toch.setAutoDefault(False)
    toch.setDefault(False)
    box.setDefaultButton(annuleren)
    box.setEscapeButton(annuleren)
    return box, toch


class GebiedVenster(QDialog):
    """Standen: `kiezen` (geen geldige proefstand), `bekijken` (de proefstand loopt), `klaar` (een geldige proefstand
    van precies dit gebied; Opslaan kan), `bevestigen` (de bevestiging staat open) en `bezig` (het opslaan loopt;
    niets is te wijzigen en het venster gaat niet dicht). Het tabblad roept `fout` na een weigering en
    `sluit_zonder_antwoord` als het dock sluit of de gebruiker uitlogt."""

    def __init__(
        self,
        basis: ga.Basis,
        bekijk: Callable[[bytes, Callable[[BaseException | None, object], None]], None],
        opslaan: Callable[[Vastgelegd], None],
        open_url: Callable[[str], None],
        abonnement_url: str,
        kaart: Callable[[], object | None],
        parent: QWidget | None = None,
        zoeken: Zoeken | None = None,
        titels: Callable[[], Mapping[str, str]] = dict,
    ):
        super().__init__(parent)
        project = basis.project
        huidig = ga.huidig(project)
        self.setWindowTitle(TITEL.format(project=project.name))
        self.project = project
        self.basis = basis  # het project vers bij het openen: waartegen gekozen en vlak voor het opslaan gecontroleerd
        self.huidig = huidig
        self._bekijk = bekijk
        self._opslaan = opslaan
        self._titels = titels
        self.stand = "kiezen"
        self.vastgelegd: Vastgelegd | None = None
        self.bevestig_box: QMessageBox | None = None
        self._volgnummer = 0  # alleen het antwoord op de laatste proefstand telt
        self._dicht = False

        self.nu = QLabel(NU.format(gebied=huidig.tekst), self)
        self.nu_uitleg = QLabel(self)
        bronnen = gebiedsbronnen(kaart, self, zoeken)
        gekozen = None
        uitleg = huidig.uitleg
        if huidig.refs is not None:
            lijst = next((i for i, b in enumerate(bronnen) if isinstance(b, ZoekBron)), None)
            if lijst is None:
                uitleg = ga.KIES_NIEUW  # zonder lijst kan de plugin de gebieden niet laten zien
            else:
                bronnen[lijst].vul(huidig.refs)
                gekozen = lijst
        self.nu_uitleg.setText(uitleg)
        self.keuze = GebiedKeuze(bronnen, self, gekozen)
        self.bronnen = self.keuze.bronnen
        self.bekijk = _Knop(BEKIJK, self, enter_klikt=True)
        self.gevolgen = QLabel(ga.BEKIJK_EERST, self)
        self.waarschuwing = QLabel(self)
        self.waarschuwing.setStyleSheet(ROOD)
        self.uitleg = QLabel(UITLEG, self)
        self.melding = QLabel(self)
        for label in (self.nu, self.nu_uitleg, self.gevolgen, self.waarschuwing, self.uitleg, self.melding):
            label.setTextFormat(Qt.TextFormat.PlainText)  # namen en teksten van de dienst: nooit als HTML
            label.setWordWrap(True)
        self.melding.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.annuleren = _Knop(ANNULEREN, self, enter_klikt=True)
        self.opslaan = _Knop(OPSLAAN, self)
        self.abonnement = _Knop(ABONNEMENT, self, enter_klikt=True)
        self.abonnement.setFlat(True)

        rij = QHBoxLayout()
        rij.addWidget(self.bekijk)
        rij.addStretch(1)
        knoppen = QHBoxLayout()
        knoppen.addWidget(self.abonnement)
        knoppen.addStretch(1)
        knoppen.addWidget(self.annuleren)
        knoppen.addWidget(self.opslaan)
        kolom = QVBoxLayout(self)
        kolom.addWidget(self.nu)
        kolom.addWidget(self.nu_uitleg)
        kolom.addWidget(QLabel(NIEUW, self))
        kolom.addWidget(self.keuze)
        kolom.addLayout(rij)
        kolom.addWidget(self.gevolgen)
        kolom.addWidget(self.waarschuwing)
        kolom.addWidget(self.uitleg)
        kolom.addWidget(self.melding)
        kolom.addLayout(knoppen)
        # Na Bekijk gevolgen eerst Annuleren: gaat een widget uit dat de focus had, dan springt die nooit naar Opslaan.
        QWidget.setTabOrder(self.bekijk, self.annuleren)
        QWidget.setTabOrder(self.annuleren, self.opslaan)
        QWidget.setTabOrder(self.opslaan, self.abonnement)

        self.bekijk.clicked.connect(lambda: self._afgeschermd(self._bekijken))
        self.opslaan.clicked.connect(lambda: self._afgeschermd(self._opslaan_geklikt))
        self.annuleren.clicked.connect(self.reject)
        self.abonnement.clicked.connect(lambda: open_url(abonnement_url))
        self.keuze.veranderd.connect(self._keuze_veranderd)
        self.finished.connect(lambda _code=0: self._bij_sluiten())
        self._ongeldig(ga.BEKIJK_EERST)

    # -- standen ---------------------------------------------------------------------------------------------

    def _afgeschermd(self, stap: Callable[..., None], *args) -> None:
        """Een stap vóór het opslaan de deur uit is. Gooit hij een fout, dan blijft niets hangen: de proefstand vervalt,
        alles weer aan, een melding. Gelogd als typenaam: een tekst kan iets gevoeligs bevatten."""
        try:
            stap(*args)
        except Exception as fout:
            QgsMessageLog.logMessage(f"gebied aanpassen: {type(fout).__name__}", "motomo", Qgis.MessageLevel.Warning)
            if self.stand != "bezig":
                afgeschermd(self._ongeldig, ga.BEKIJK_EERST)
                afgeschermd(self._zeg, ga.MISLUKT_IN_PLUGIN)

    def _ongeldig(self, tekst: str) -> None:
        """De proefstand vervalt: eerst Opslaan uit, dan de rest. Een laat antwoord telt niet meer."""
        self.opslaan.setEnabled(False)
        self._volgnummer += 1
        self.vastgelegd = None
        self._sluit_bevestiging()
        if self.stand != "bezig":
            self.stand = "kiezen"
        self.gevolgen.setText(tekst)
        self.waarschuwing.setText("")
        self.waarschuwing.setVisible(False)
        self.abonnement.setVisible(False)
        self._knoppen()

    def _knoppen(self) -> None:
        bezig = self.stand == "bezig"
        # Ook aan tijdens de bevestiging: een knop met de focus die uitgaat, geeft die focus aan een ander widget.
        self.opslaan.setEnabled(self.stand in ("klaar", "bevestigen") and self.vastgelegd is not None)
        self.opslaan.setText(BEZIG if bezig else OPSLAAN)
        self.keuze.zet_bezig(bezig)
        self.bekijk.setEnabled(not bezig)
        self.annuleren.setEnabled(not bezig)

    def zeg(self, tekst: str) -> None:
        """Een melding onder in het venster, bijvoorbeeld na het opnieuw opbouwen met een vers gebied."""
        self._zeg(tekst)

    def _zeg(self, tekst: str) -> None:
        self.melding.setText(tekst)
        self.melding.setVisible(bool(tekst))

    def _keuze_veranderd(self) -> None:
        """De keuze, de selectie of het kaartbeeld veranderde. Tijdens het opslaan niet: dat lichaam ligt al vast."""
        if self._dicht or self.stand == "bezig":
            return
        self._ongeldig(ga.BEKIJK_EERST)
        self._zeg("")

    # -- de proefstand ---------------------------------------------------------------------------------------

    def _bekijken(self) -> None:
        if self.stand not in ("kiezen", "klaar") or self._dicht:
            return
        bron = self.keuze.gekozen_bron()
        if bron is None:
            self._ongeldig(ga.BEKIJK_EERST)
            self._zeg(KIES_EERST)
            return
        try:
            gebied = bron.gebied()
            data = ga.lichaam(gebied)
        except GebiedFout as fout:
            self._ongeldig(ga.BEKIJK_EERST)
            self._zeg(fout.message)
            return
        wat = ga.wijziging(self.huidig, gebied)
        if wat.ongewijzigd:
            # Dezelfde vlakken als nu: zonder nieuwe keuze gaat er niets weg, ook geen proefstand.
            self._ongeldig(ga.GEEN_VERANDERING)
            self._zeg("")
            return
        self._ongeldig(ga.BEKIJKEN)
        self._zeg("")
        self.stand = "bekijken"
        nummer = self._volgnummer
        try:
            self._bekijk(
                data,
                lambda fout, uitkomst: self._afgeschermd(self._na_proef, nummer, gebied, data, wat, fout, uitkomst),
            )
        except Exception:
            self.stand = "kiezen"
            raise

    def _na_proef(
        self, nummer: int, gebied: Gebied, data: bytes, wat: ga.Wijziging, fout: BaseException | None, uitkomst
    ) -> None:
        if sip.isdeleted(self) or self._dicht or nummer != self._volgnummer or self.stand != "bekijken":
            return  # een antwoord op een oudere proefstand, of het venster is dicht
        try:
            stand = uitkomst[0] if isinstance(uitkomst, tuple) and len(uitkomst) == 1 else None
            if fout is not None or not isinstance(stand, Proefstand):
                if fout is not None:
                    QgsMessageLog.logMessage(
                        f"proefstand mislukt: {type(fout).__name__} {getattr(fout, 'status', '')}".rstrip(),
                        "motomo",
                        Qgis.MessageLevel.Warning,
                    )
                self.stand = "kiezen"
                zin = ga.proef_mislukt(fout) if fout is not None else f"{ga.PROEF_ONBRUIKBAAR} {ga.ZONDER_PROEFSTAND}"
                self._ongeldig(zin)
                return
            gevolgen = ga.gevolgen(stand, self._titels(), wat)
            self.stand = "klaar" if gevolgen.kan_opslaan else "kiezen"
            self.vastgelegd = Vastgelegd(data, gebied, stand, wat, self.basis) if gevolgen.kan_opslaan else None
            self.gevolgen.setText(gevolgen.tekst)
            self.waarschuwing.setText(gevolgen.waarschuwing)
            self.waarschuwing.setVisible(bool(gevolgen.waarschuwing))
            self.abonnement.setVisible(gevolgen.abonnement)
            self._knoppen()
        except Exception:
            self.stand = "kiezen"
            self._ongeldig(ga.BEKIJK_EERST)
            raise

    # -- opslaan ---------------------------------------------------------------------------------------------

    def _gebied_van_nu(self) -> bytes | None:
        """Het lichaam van wat er nu gekozen staat, of None als dat niet te maken is."""
        bron = self.keuze.gekozen_bron()
        if bron is None:
            return None
        try:
            return ga.lichaam(bron.gebied())
        except GebiedFout:
            return None

    def _opslaan_geklikt(self) -> None:
        vast = self.vastgelegd
        if self.stand != "klaar" or vast is None or self._dicht:
            return
        if self._gebied_van_nu() != vast.lichaam:
            # Iets veranderde zonder signaal: niet opslaan wat de gebruiker niet zag.
            self._ongeldig(ga.BEKIJK_EERST)
            self._zeg(VERANDERD_NA_PROEF)
            return
        if not vast.proefstand.loses and not vast.wijziging.zin:
            self._verstuur(vast)
            return
        self.stand = "bevestigen"
        tekst = ga.bevestiging(self.project, vast.proefstand, self._titels(), vast.wijziging)
        box, toch = bevestig_venster(self, tekst)
        self.bevestig_box = box

        def gesloten(_code: int = 0) -> None:
            if self.bevestig_box is not box:
                return  # het venster sloot de bevestiging zelf (iets veranderde, of het ging dicht)
            self.bevestig_box = None
            gekozen = box.clickedButton() is toch
            box.deleteLater()
            if not gekozen or self.stand != "bevestigen" or self.vastgelegd is not vast or self._dicht:
                if self.stand == "bevestigen":
                    self.stand = "klaar"
                    self._knoppen()
                return
            self._verstuur(vast)

        box.finished.connect(lambda code=0: self._afgeschermd(gesloten, code))
        box.open()

    def _sluit_bevestiging(self) -> None:
        box, self.bevestig_box = self.bevestig_box, None
        if box is not None and not sip.isdeleted(box):
            box.close()
            box.deleteLater()

    def _verstuur(self, vast: Vastgelegd) -> None:
        self.opslaan.setEnabled(False)  # eerst: niets kan nu nog een tweede keer opslaan
        self.stand = "bezig"
        self._zeg("")
        self._knoppen()
        try:
            self._opslaan(vast)
        except Exception as fout:
            # Het tabblad vangt zijn eigen fouten; dit is de laatste vangst, zodat het venster nooit op bezig blijft.
            QgsMessageLog.logMessage(f"gebied aanpassen: {type(fout).__name__}", "motomo", Qgis.MessageLevel.Warning)
            self.fout(ga.MISLUKT_IN_PLUGIN)

    def fout(self, tekst: str, abonnement: bool = False) -> None:
        """Een weigering, of een fout vóór het verzoek: terug naar kiezen; de proefstand vervalt altijd, zodat een
        volgende poging opnieuw de gevolgen toont."""
        self.stand = "kiezen"
        self._ongeldig(ga.BEKIJK_EERST)
        self._zeg(tekst)
        self.abonnement.setVisible(abonnement)

    def sluit_zonder_antwoord(self) -> None:
        """Het tabblad sluit het venster (dock dicht, uitgelogd): niets wordt verstuurd."""
        self.stand = "kiezen"
        self._bij_sluiten()
        self.done(QDialog.DialogCode.Rejected)
        self.deleteLater()

    def _bij_sluiten(self) -> None:
        if self._dicht:
            return
        self._dicht = True
        self._volgnummer += 1
        self.vastgelegd = None
        self._sluit_bevestiging()
        try:
            self.keuze.veranderd.disconnect(self._keuze_veranderd)
        except (TypeError, RuntimeError):
            pass
        self.keuze.sluit()

    def reject(self) -> None:
        if self.stand == "bezig":
            return  # het opslaan loopt: eerst de uitkomst
        super().reject()

    def closeEvent(self, event) -> None:
        if self.stand == "bezig":
            event.ignore()
            return
        super().closeEvent(event)


def open_venster(
    basis: ga.Basis,
    bekijk: Callable[[bytes, Callable[[BaseException | None, object], None]], None],
    opslaan: Callable[[Vastgelegd], None],
    open_url: Callable[[str], None],
    abonnement_url: str,
    kaart: Callable[[], object | None],
    parent: QWidget | None,
    gesloten: Callable[[GebiedVenster], None],
    zoeken: Zoeken | None = None,
    titels: Callable[[], Mapping[str, str]] = dict,
) -> GebiedVenster:
    """Maakt en toont het venster zonder eigen lus; `gesloten(venster)` loopt als het dichtgaat. Niet modaal, zoals
    "Nieuw project…": met het venster open kan de gebruiker zoomen en selecteren."""
    venster = GebiedVenster(basis, bekijk, opslaan, open_url, abonnement_url, kaart, parent, zoeken, titels)
    venster.setModal(False)
    venster.finished.connect(lambda _code=0: gesloten(venster))
    venster.show()
    venster.raise_()
    venster.activateWindow()
    return venster
