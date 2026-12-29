# SPDX-License-Identifier: GPL-2.0-or-later
"""Een gebied kiezen uit een lijst op naam (#4429): het widget `GebiedZoeker` en de gebiedsbron `ZoekBron` voor de
gebiedskeuze (`GebiedKeuze`, nieuw_project_venster.py) van "Nieuw project…" en "Gebied aanpassen…" (#4427). De bron
kent geen venster, alleen een `Zoeken` (een TaakBeheer en de zoekfunctie) en levert een `Gebied` met `kind: "areas"`.

Bij gebied aanpassen vult `vul` de lijst met de vlakken die het project al heeft, allemaal, ook boven de grens van
500 die `kies` stelt: de dienst weigert alleen groei boven die grens (core/gebied_zoeken.py, `past`). Het venster
roept `sluit` als het dichtgaat; daarna zoekt de zoeker niets meer, ook niet als een timer nog loopt.

Zoeken loopt na een pauze in het typen (PAUZE_MS) en pas vanaf de minimale lengte (core/gebied_zoeken.py), buiten de
hoofdthread via het TaakBeheer van het tabblad. Alleen het antwoord op de laatste zoekopdracht telt: een later
antwoord op een oudere term valt weg. Na een 429 zoekt het widget een paar seconden niet; het herhaalt niets uit
zichzelf, alleen wat de gebruiker intussen typte gaat na de rust één keer weg.

Gekozen gebieden staan in een eigen lijst: ze blijven als de zoekterm verandert en zijn daar weer weg te halen.
Geen widget in de zoeker zet zichzelf uit op grond van de keuze of de selectie (Verwijderen staat altijd aan en doet
zonder selectie niets): een widget dat uitgaat terwijl het de focus heeft, geeft die focus aan het volgende widget in
de tabvolgorde, buiten de zoeker, en dan maakt een volgende Enter of spatie het project (Aanmaken is de
standaardknop). Lijsten en soortkeuze slikken Enter, de knop een herhaalde Enter.
Namen van de dienst zijn gegevens: alleen platte tekst (lijsten, labels zonder rich text, geen tooltips).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from qgis.core import Qgis, QgsMessageLog
from qgis.PyQt import sip
from qgis.PyQt.QtCore import QObject, Qt, QTimer, pyqtSignal
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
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

from ..api.errors import ApiError
from ..api.gebieden import SOORTEN, Treffer
from ..core import gebied_zoeken as gz
from ..core.nieuw_project import Gebied
from .taken import TaakBeheer, afgeschermd

PAUZE_MS = 300  # de web-app wacht 250 ms (area-pick.tsx:18); 30 per 10 s is de grens van de dienst
ALLE_SOORTEN = "Alle soorten"
PLAATSHOUDER = "Zoek een gemeente, provincie, wijk, buurt, postcode…"
GEKOZEN = "Gekozen:"
VERWIJDEREN = "Verwijderen"


@dataclass(frozen=True)
class Zoeken:
    """Wat de zoekbron nodig heeft van wie hem maakt: het TaakBeheer (zodat annuleren en sluiten van het tabblad ook
    het zoeken stoppen) en de zoekfunctie, die in een werkthread loopt (`gebieden.zoek` met de client)."""

    beheer: TaakBeheer
    zoek: Callable[[str, str | None], tuple[Treffer, ...]]


def _waarde(x):
    return getattr(x, "value", x)


def _is_enter(event) -> bool:
    """Return of Enter (het numerieke blok)."""
    return _waarde(event.key()) in (_waarde(Qt.Key.Key_Return), _waarde(Qt.Key.Key_Enter))


# Een lijst, een gesloten keuzelijst en een knop zonder autoDefault laten Enter door naar het venster, en dat klikt dan
# op zijn standaardknop Aanmaken. Elk widget in de zoeker vangt Enter dus zelf af en geeft het signaal `enter`.


class _Zoekveld(QLineEdit):
    """Enter zoekt meteen."""

    enter = pyqtSignal()

    def keyPressEvent(self, event) -> None:
        if _is_enter(event):
            event.accept()
            self.enter.emit()
            return
        super().keyPressEvent(event)


class _Lijst(QListWidget):
    """Enter op de lijst: `enter`, nooit naar het venster; een spatie op een lege lijst ook niet."""

    enter = pyqtSignal()

    def keyPressEvent(self, event) -> None:
        if _is_enter(event):
            event.accept()
            self.enter.emit()
            return
        if self.count() == 0 and _waarde(event.key()) == _waarde(Qt.Key.Key_Space):
            event.accept()
            return
        super().keyPressEvent(event)


class _Soort(QComboBox):
    """Enter op de gesloten keuzelijst doet niets (de open lijst handelt Enter zelf af)."""

    def keyPressEvent(self, event) -> None:
        if _is_enter(event):
            event.accept()
            return
        super().keyPressEvent(event)


class _Knop(QPushButton):
    """Geen autoDefault (de knop wordt nooit de standaardknop van het venster); Enter klikt op de knop zelf, en een
    herhaalde Enter (autorepeat) nooit. Waar de focus na de klik heen gaat, regelt de actie zelf (zie
    `GebiedZoeker._verwijder_geselecteerd`)."""

    def __init__(self, tekst: str, parent: QWidget | None = None):
        super().__init__(tekst, parent)
        self.setAutoDefault(False)
        self.setDefault(False)

    def keyPressEvent(self, event) -> None:
        if _is_enter(event):
            event.accept()
            if not event.isAutoRepeat() and self.isEnabled():
                self.click()
            return
        super().keyPressEvent(event)


class GebiedZoeker(QWidget):
    """Zoekveld, soort, treffers (aan te vinken) en de gekozen gebieden. `veranderd` gaat af als de keuze verandert."""

    veranderd = pyqtSignal()

    def __init__(self, zoeken: Zoeken, parent: QWidget | None = None):
        super().__init__(parent)
        self._zoeken = zoeken
        self._volgnummer = 0  # alleen het antwoord op de laatste zoekopdracht telt
        self.bezig = False  # de laatste zoekopdracht loopt
        self._rust_tot = 0.0  # na een 429: tot dan (time.monotonic) geen zoekopdracht
        self._gekozen: list[Treffer] = []
        self._gekozen_getoond: list[Treffer] = []  # wat de gekozen lijst nu toont, rij voor rij
        self._getoond: list[Treffer] = []
        self._vullen = False
        # Gebieden die ooit naast een gelijknamige stonden: die houden hun code in de tekst, ook als de andere weg is.
        self._dubbel: set[tuple[str, str]] = set()
        self._laatst: tuple[tuple[str, str | None], int] | None = None  # (term, soort) en nummer van de laatste start
        self._laatst_gelukt = False
        self._opgeslagen: frozenset[tuple[str, str]] = frozenset()  # de vlakken die het project al had (`vul`)
        self._gesloten = False  # het venster is dicht: niets meer versturen

        self.veld = _Zoekveld(self)
        self.veld.setMaxLength(gz.MAX_TEKENS)  # Qt telt in UTF-16, net als de dienst
        self.veld.setPlaceholderText(PLAATSHOUDER)
        self.veld.setClearButtonEnabled(True)
        self.soort = _Soort(self)
        self.soort.addItem(ALLE_SOORTEN, None)
        for soort in SOORTEN:
            self.soort.addItem(gz.soort_tekst(soort), soort)
        self.status = QLabel(self)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.treffers = _Lijst(self)
        self.treffers.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.treffers.setFixedHeight(120)
        self.gekozen_kop = QLabel(GEKOZEN, self)
        self.gekozen_lijst = _Lijst(self)
        self.gekozen_lijst.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.gekozen_lijst.setFixedHeight(72)
        self.verwijderen = _Knop(VERWIJDEREN, self)

        boven = QHBoxLayout()
        boven.setContentsMargins(0, 0, 0, 0)
        boven.addWidget(self.veld, 1)
        boven.addWidget(self.soort)
        onder = QHBoxLayout()
        onder.setContentsMargins(0, 0, 0, 0)
        onder.addWidget(self.gekozen_lijst, 1)
        onder.addWidget(self.verwijderen, 0, Qt.AlignmentFlag.AlignTop)
        kolom = QVBoxLayout(self)
        kolom.setContentsMargins(0, 0, 0, 0)
        kolom.addLayout(boven)
        kolom.addWidget(self.status)
        kolom.addWidget(self.treffers)
        kolom.addWidget(self.gekozen_kop)
        kolom.addLayout(onder)

        self._pauze = QTimer(self)
        self._pauze.setSingleShot(True)
        self._pauze.timeout.connect(lambda: afgeschermd(self._start))
        self.veld.textChanged.connect(lambda *_: afgeschermd(self._term_veranderd))
        self.veld.enter.connect(lambda: afgeschermd(self._nu_zoeken))
        self.soort.currentIndexChanged.connect(lambda *_: afgeschermd(self._term_veranderd))
        self.treffers.itemChanged.connect(lambda item: afgeschermd(self._aangevinkt, item))
        # Dubbelklikken draait om, niet `itemActivated`: op een platform dat met één klik activeert, zou die klik het
        # vinkje anders twee keer omzetten. Enter regelt `enter` zelf.
        self.treffers.itemDoubleClicked.connect(lambda item: afgeschermd(self._omdraaien, item))
        self.treffers.enter.connect(lambda: afgeschermd(self._huidige_omdraaien))
        self.verwijderen.clicked.connect(lambda: afgeschermd(self._verwijder_geselecteerd))
        self._gekozen_tonen()

    # -- de keuze ----------------------------------------------------------------------------------------------

    def gekozen(self) -> tuple[Treffer, ...]:
        return tuple(self._gekozen)

    def kies(self, treffer: Treffer) -> bool:
        """Voegt een gebied toe aan de keuze; False als het er al is of de keuze vol is."""
        if any(t.sleutel == treffer.sleutel for t in self._gekozen):
            return False
        if not gz.past([*self._gekozen, treffer], self._opgeslagen):
            self.status.setText(gz.TE_VEEL_GEKOZEN)
            return False
        self._gekozen.append(treffer)
        self._na_keuze()
        return True

    def vul(self, treffers: tuple[Treffer, ...]) -> None:
        """De keuze wordt precies deze gebieden (het gebied dat het project al heeft), hoeveel het er ook zijn: niets
        valt stil weg. Dubbele gebieden neemt hij niet aan (ValueError); de aanroeper toont dan geen lijst."""
        if len({t.sleutel for t in treffers}) != len(treffers):
            raise ValueError("dubbele gebieden")
        self._gekozen = list(treffers)
        self._opgeslagen = frozenset(t.sleutel for t in treffers)
        self._dubbel |= gz.dubbele(treffers)
        self._na_keuze()

    def opgeslagen(self) -> frozenset[tuple[str, str]]:
        return self._opgeslagen

    def sluit(self) -> None:
        """Het venster is dicht: de pauze stopt, een laat antwoord telt niet meer en er gaat niets meer weg."""
        self._gesloten = True
        self._volgnummer += 1
        self.bezig = False
        if not sip.isdeleted(self):
            self._pauze.stop()

    def verwijder(self, treffer: Treffer) -> None:
        self._gekozen = [t for t in self._gekozen if t.sleutel != treffer.sleutel]
        self._na_keuze()

    def _na_keuze(self) -> None:
        self._gekozen_tonen()
        self._vinkjes_bijwerken()
        self.veranderd.emit()

    def _gekozen_tonen(self) -> None:
        """Bouwt de gekozen lijst opnieuw op; wat geselecteerd was (en er nog is) blijft geselecteerd."""
        rijen = {self.gekozen_lijst.row(item) for item in self.gekozen_lijst.selectedItems()}
        geselecteerd = {t.sleutel for i, t in enumerate(self._gekozen_getoond) if i in rijen}
        # Zonder signalen: een heropbouw zendt geen tussentijdse selectiewijziging uit.
        oud = self.gekozen_lijst.blockSignals(True)
        try:
            self.gekozen_lijst.clear()
            self._gekozen_getoond = list(self._gekozen)
            for treffer in self._gekozen:
                item = QListWidgetItem(gz.treffer_tekst(treffer, self._dubbel))
                self.gekozen_lijst.addItem(item)
                if treffer.sleutel in geselecteerd:
                    item.setSelected(True)
        finally:
            self.gekozen_lijst.blockSignals(oud)

    def _vinkjes_bijwerken(self) -> None:
        gekozen = {t.sleutel for t in self._gekozen}
        self._vullen = True
        try:
            for i, treffer in enumerate(self._getoond):
                staat = Qt.CheckState.Checked if treffer.sleutel in gekozen else Qt.CheckState.Unchecked
                item = self.treffers.item(i)
                if item is not None and item.checkState() != staat:
                    item.setCheckState(staat)
        finally:
            self._vullen = False

    def _aangevinkt(self, item: QListWidgetItem) -> None:
        if self._vullen:
            return
        rij = self.treffers.row(item)
        if not 0 <= rij < len(self._getoond):
            return
        treffer = self._getoond[rij]
        if item.checkState() == Qt.CheckState.Checked:
            if not self.kies(treffer):
                self._vinkjes_bijwerken()  # vol: het vinkje gaat weer uit
        else:
            self.verwijder(treffer)

    def dubbel(self) -> set[tuple[str, str]]:
        """De gebieden die hun code in de tekst krijgen (core/gebied_zoeken.py, `dubbele`)."""
        return set(self._dubbel)

    def _huidige_omdraaien(self) -> None:
        item = self.treffers.currentItem()
        if item is not None:
            self._omdraaien(item)

    def _omdraaien(self, item: QListWidgetItem) -> None:
        """Dubbelklikken of Enter op een treffer: aan- of uitvinken."""
        aan = item.checkState() != Qt.CheckState.Checked
        item.setCheckState(Qt.CheckState.Checked if aan else Qt.CheckState.Unchecked)

    def _verwijder_geselecteerd(self) -> None:
        rijen = {self.gekozen_lijst.row(item) for item in self.gekozen_lijst.selectedItems()}
        if not rijen:
            return  # zonder selectie doet Verwijderen niets
        self._gekozen = [t for i, t in enumerate(self._gekozen) if i not in rijen]
        # Extra: de focus naar de gekozen lijst, die Enter en spatie slikt. Verwijderen gaat zelf nooit uit.
        if self.verwijderen.hasFocus():
            self.gekozen_lijst.setFocus()
        self._na_keuze()

    # -- zoeken ------------------------------------------------------------------------------------------------

    def _term(self) -> tuple[str | None, str | None]:
        return gz.zoekterm(self.veld.text()), self.soort.currentData()

    def _term_veranderd(self) -> None:
        self._volgnummer += 1  # een antwoord dat nog onderweg is, hoort nu bij een oude term
        self.bezig = False
        term, _ = self._term()
        if term is None:
            self._pauze.stop()
            self._toon_treffers(())
            self.status.setText(gz.TYP_VERDER if self.veld.text().strip() else "")
            return
        rust_ms = int((self._rust_tot - time.monotonic()) * 1000)
        if rust_ms <= 0:
            # Meteen, niet pas na de pauze: anders blijft de tekst van de vorige stand staan ("Typ minstens…" of een
            # telling van de vorige term of soort). Tijdens de rust na een 429 blijft die melding staan.
            self.status.setText(gz.ZOEKEN)
        self._pauze.start(max(PAUZE_MS, rust_ms))

    def _nu_zoeken(self) -> None:
        sleutel = self._term()
        if self._laatst == (sleutel, self._volgnummer) and (self.bezig or self._laatst_gelukt):
            return  # dezelfde term en soort lopen nog of zijn net beantwoord: niet nog eens (de throttle telt elke)
        self._pauze.stop()
        if time.monotonic() < self._rust_tot:
            self._pauze.start(int((self._rust_tot - time.monotonic()) * 1000) + 1)
            return
        self._volgnummer += 1
        self._start()

    def _start(self) -> None:
        # Op de vlag van het venster, niet op `isVisible`: een zoeker die (nog) niet getoond is, op een verborgen
        # tabblad of in een venster dat nog opent, zou dan stil niets zoeken.
        if sip.isdeleted(self) or self._gesloten:
            return  # het venster is dicht: niets meer versturen
        nog = self._rust_tot - time.monotonic()
        if nog > 0:
            self._pauze.start(int(nog * 1000) + 1)
            return
        term, soort = self._term()
        if term is None:
            return
        self._volgnummer += 1
        nummer = self._volgnummer
        zoek = self._zoeken.zoek
        self._laatst, self._laatst_gelukt = ((term, soort), nummer), False
        self.bezig = True
        self.status.setText(gz.ZOEKEN)
        try:
            self._zoeken.beheer.start(
                "motomo: gebieden zoeken",
                # In een tupel: QgsTask.fromFunction geeft een onwaar resultaat (een lege lijst) niet door.
                lambda _taak: (zoek(term, soort),),
                lambda fout, uitkomst: afgeschermd(self._klaar, nummer, fout, uitkomst),
            )
        except Exception as fout:
            self.bezig = False
            self._fout(fout)

    def _klaar(self, nummer: int, fout: BaseException | None, uitkomst) -> None:
        if sip.isdeleted(self) or self._gesloten:
            return  # het venster is weg
        rust = gz.rust_s(fout) if fout is not None else 0
        if rust:
            self._rust_tot = max(self._rust_tot, time.monotonic() + rust)  # ook na een 429 op een oudere term
        if nummer != self._volgnummer:
            return  # een antwoord op een oudere term
        self.bezig = False
        treffers = uitkomst[0] if isinstance(uitkomst, tuple) and len(uitkomst) == 1 else None
        if fout is None and treffers is None:
            self.status.setText("")  # de taak is afgebroken
            return
        if fout is not None or not isinstance(treffers, tuple):
            self._fout(fout)
            return
        try:
            self._toon_treffers(treffers)
        except Exception as onverwacht:
            self._fout(onverwacht)
            return
        self._laatst_gelukt = True
        if not treffers:
            self.status.setText(gz.NIETS_GEVONDEN)
        else:
            self.status.setText(gz.EEN_GEVONDEN if len(treffers) == 1 else gz.GEVONDEN.format(aantal=len(treffers)))

    def _fout(self, fout: BaseException | None) -> None:
        soort = type(fout).__name__
        if isinstance(fout, ApiError):
            soort += f" {fout.status}"
        # Alleen het soort fout: geen zoekterm, geen tekst (die kan een token of de term bevatten).
        QgsMessageLog.logMessage(f"gebied zoeken mislukt: {soort}", "motomo", Qgis.MessageLevel.Warning)
        self._toon_treffers(())
        self.status.setText(gz.zoekfout_tekst(fout) if fout is not None else gz.ONVERWACHT)

    def _toon_treffers(self, treffers: tuple[Treffer, ...]) -> None:
        dubbel = self._dubbel | gz.dubbele([*treffers, *self._gekozen])
        if dubbel != self._dubbel:
            self._dubbel = dubbel
            self._gekozen_tonen()
            self.veranderd.emit()  # de regel "Gebied: …" krijgt de codes erbij
        self._vullen = True
        try:
            self.treffers.clear()
            self._getoond = []
            gekozen = {t.sleutel for t in self._gekozen}
            for treffer in treffers:
                item = QListWidgetItem(gz.treffer_tekst(treffer, self._dubbel))
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                staat = Qt.CheckState.Checked if treffer.sleutel in gekozen else Qt.CheckState.Unchecked
                item.setCheckState(staat)
                self.treffers.addItem(item)
                self._getoond.append(treffer)
        finally:
            self._vullen = False


class ZoekBron(QObject):
    """Een gebiedsbron (`Gebiedsbron`, nieuw_project_venster.py): een of meer gebieden uit de lijst van motomo.
    Het netwerk loopt in het widget, vooraf; `gebied()` bij de klik geeft alleen de keuze van dat moment."""

    titel = "Gebieden uit de lijst van motomo (zoeken op naam)"

    def __init__(self, zoeken: Zoeken, parent: QWidget | None = None):
        super().__init__(parent)
        self._terug: Callable[[], None] = lambda: None
        self.zoeker = GebiedZoeker(zoeken, parent)
        self.zoeker.veranderd.connect(lambda: self._terug())

    def widget(self) -> QWidget | None:
        return self.zoeker

    def volg(self, terug: Callable[[], None]) -> None:
        self._terug = terug

    def voorkeur(self) -> bool:
        """Gekozen bij het openen als de lijst het gebied van het project al heeft (`vul`)."""
        return bool(self.zoeker.opgeslagen())

    def vul(self, treffers: tuple[Treffer, ...]) -> None:
        self.zoeker.vul(treffers)

    def sluit(self) -> None:
        self.zoeker.sluit()

    def bruikbaar(self) -> bool:
        # Ook zonder gekozen gebied: de klik geeft dan de melding van `gebied()`, net als een laag zonder selectie.
        return gz.past(self.zoeker.gekozen(), self.zoeker.opgeslagen())

    def samenvatting(self) -> str:
        return gz.samenvatting(self.zoeker.gekozen(), self.zoeker.dubbel())

    def gebied(self) -> Gebied:
        return gz.gebied(self.zoeker.gekozen(), self.zoeker.dubbel(), self.zoeker.opgeslagen())

