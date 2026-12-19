# SPDX-License-Identifier: GPL-2.0-or-later
"""De ingang voor een schrijfactie uit een tabblad: de aanroep in een taak, en mist de sessie het recht om de
catalogus te wijzigen, eerst het venster "motomo vraagt toestemming…" (Doorgaan/Annuleren), dan de toestemming in de
browser en één herhaling (auth/schrijfrecht.py). Niets wacht op de hoofdthread: het venster opent zonder eigen lus.

Gebruik (vanaf #4425): `SchrijfActie(taken, Schrijfrecht(sessie), vraag_in_venster(self)).start(naam, aanroep, klaar)`,
met `klaar(fout, resultaat)` op de hoofdthread; `fout` is dan bijvoorbeeld een `NietUitgevoerd` met een zin voor de
gebruiker, een `NotLoggedIn` of een `ApiError`.
"""

from __future__ import annotations

from typing import Any, Callable

from qgis.PyQt.QtWidgets import QMessageBox, QWidget

from ..api.errors import NotLoggedIn
from ..auth.schrijfrecht import ACTIE_AFGEBROKEN, NietUitgevoerd, Schrijfrecht, ToestemmingNodig
from .taken import TaakBeheer, afgeschermd

VRAAG = "motomo vraagt toestemming om je catalogus te wijzigen."
UITLEG = (
    "Daarvoor heeft de plugin één keer extra toestemming van je nodig. Na Doorgaan opent je browser; bevestig het "
    "daar. Lezen blijft gewoon werken, ook als je annuleert."
)
GEANNULEERD = "Je koos Annuleren. Er is niets gewijzigd."
AFGEBROKEN = ACTIE_AFGEBROKEN

Klaar = Callable[[BaseException | None, Any], None]


def toestemmingsvenster(parent: QWidget | None) -> QMessageBox:
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Question)
    box.setWindowTitle("motomo")
    box.setText(VRAAG)
    box.setInformativeText(UITLEG)
    doorgaan = box.addButton("Doorgaan", QMessageBox.ButtonRole.AcceptRole)
    annuleren = box.addButton("Annuleren", QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(doorgaan)
    box.setEscapeButton(annuleren)
    return box


class vraag_in_venster:  # noqa: N801 - wordt gebruikt als functie: vraag_in_venster(ouder)(terug)
    """`vraag(terug)` opent het toestemmingsvenster en keert meteen terug; `terug(True)` na Doorgaan, `terug(False)`
    na Annuleren, Escape of sluiten. Precies één antwoord per vraag. Geeft een functie die het venster sluit zonder
    te antwoorden (als het tabblad sluit)."""

    def __init__(self, parent: QWidget | None):
        self._parent = parent
        self.venster: QMessageBox | None = None

    def __call__(self, terug: Callable[[bool], None]) -> Callable[[], None]:
        box = toestemmingsvenster(self._parent)
        doorgaan = box.defaultButton()
        beantwoord: list[bool] = []

        def gesloten(_code: int = 0) -> None:
            if beantwoord:
                return
            beantwoord.append(True)
            gekozen = box.clickedButton() is doorgaan
            if self.venster is box:
                self.venster = None
            box.deleteLater()
            terug(gekozen)

        def sluit() -> None:
            if beantwoord:
                return
            beantwoord.append(False)
            if self.venster is box:
                self.venster = None
            box.close()
            box.deleteLater()

        box.finished.connect(gesloten)
        self.venster = box
        box.open()
        return sluit


class SchrijfActie:
    """Zie de moduletekst. Hoogstens één toestemmingsvenster tegelijk: een tweede schrijfactie die de scope mist terwijl
    er een vraag loopt, wacht daarop. Na Doorgaan en toestemming loopt hij één keer; na Annuleren of een mislukte
    toestemming krijgt hij dezelfde melding, zonder eigen venster of browser."""

    def __init__(
        self,
        taken: TaakBeheer,
        recht: Schrijfrecht,
        vraag: Callable[[Callable[[bool], None]], Callable[[], None] | None],
    ):
        self._taken = taken
        self._recht = recht
        self._vraag = vraag
        self._wachtend: list[tuple[Callable[[], Any], Klaar]] | None = None
        self._venster_open = False
        self._sluit_venster: Callable[[], None] | None = None
        self._toestemmingstaak = None
        taken.bij_annuleren(self._geannuleerd)

    def _geannuleerd(self) -> None:
        """Het tabblad annuleert of sluit: een open venster gaat dicht en niemand wacht meer."""
        sluit, self._sluit_venster = self._sluit_venster, None
        self._venster_open = False
        self._wachtend = None
        if sluit is not None:
            sluit()

    def start(self, naam: str, aanroep: Callable[[], Any], klaar: Klaar) -> None:
        def poging(_taak) -> tuple[bool, Any]:
            try:
                return True, self._recht.probeer(aanroep)
            except ToestemmingNodig as nodig:
                return False, nodig

        self._taken.start(naam, poging, lambda fout, uitkomst: self._na_poging(naam, aanroep, klaar, fout, uitkomst))

    def _bezig(self) -> bool:
        return self._venster_open or (
            self._toestemmingstaak is not None and self._toestemmingstaak in self._taken.taken
        )

    def _na_poging(self, naam: str, aanroep: Callable[[], Any], klaar: Klaar, fout, uitkomst) -> None:
        if fout is not None or uitkomst is None:
            afgeschermd(klaar, fout if fout is not None else NietUitgevoerd(AFGEBROKEN), None)
            return
        gelukt, waarde = uitkomst
        if gelukt:
            afgeschermd(klaar, None, waarde)
            return
        if self._wachtend is not None and self._bezig():
            self._wachtend.append((aanroep, klaar))
            return
        self._wachtend = []  # een oude wachtrij van een geannuleerd tabblad vervalt
        self._venster_open = True
        generatie = self._taken.generatie
        sluit = self._vraag(lambda doorgaan: self._na_vraag(naam, aanroep, klaar, waarde, doorgaan, generatie))
        if self._venster_open:  # nog niet beantwoord
            self._sluit_venster = sluit

    def _na_vraag(
        self, naam: str, aanroep: Callable[[], Any], klaar: Klaar, nodig: ToestemmingNodig, doorgaan: bool, generatie
    ) -> None:
        self._venster_open = False
        self._sluit_venster = None
        if self._taken.gesloten or generatie != self._taken.generatie:
            self._wachtend = None  # het tabblad annuleerde intussen: niemand meer om te melden
            return
        if not doorgaan:
            wachtend, self._wachtend = self._wachtend or [], None
            for terug in [klaar, *(k for _, k in wachtend)]:
                afgeschermd(terug, NietUitgevoerd(GEANNULEERD), None)
            return

        def werk(taak):
            return self._recht.met_toestemming(aanroep, taak.isCanceled, nodig.stand)

        self._toestemmingstaak = self._taken.start(naam, werk, lambda f, r: self._na_toestemming(naam, klaar, f, r))

    def _na_toestemming(self, naam: str, klaar: Klaar, fout, resultaat) -> None:
        self._toestemmingstaak = None
        wachtend, self._wachtend = self._wachtend or [], None
        afgeschermd(klaar, fout, resultaat)
        for aanroep, terug in wachtend:
            if isinstance(fout, (NietUitgevoerd, NotLoggedIn)):
                afgeschermd(terug, fout, None)
            else:
                self._taken.start(
                    naam,
                    lambda _taak, a=aanroep: self._recht.na_toestemming(a),
                    lambda f, r, t=terug: afgeschermd(t, f, r),
                )
