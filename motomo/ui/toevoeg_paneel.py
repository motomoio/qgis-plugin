# SPDX-License-Identifier: GPL-2.0-or-later
"""Het stuk "Voeg toe aan project…" in het detailgedeelte van een registeritem (#4425): een project kiezen waarop de
gebruiker mag wijzigen en de entiteit daaraan koppelen. Het netwerk en de schrijfactie lopen via het tabblad
(`Regisseur`, in register_tab.py); dit paneel toont alleen de keuze en de uitkomst.

Er hoort niet bij: een project aanmaken, loskoppelen, het gebied wijzigen en aspecten kiezen. Voor de aspecten staat er
na het toevoegen een link naar de entiteit op motomo.nl.
"""

from __future__ import annotations

from typing import Any, Callable, Protocol

from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtWidgets import QComboBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from ..api import links
from ..api.catalog import Project, uitleg
from ..api.errors import ApiError, NotLoggedIn
from ..core import toevoegen

KNOP = "Voeg toe aan project…"
TOEVOEGEN = "Toevoegen"
ANNULEREN = "Annuleren"
LADEN = "Projecten laden…"
BEZIG = "Bezig met toevoegen aan {project}…"
KIES = "Kies het project:"
LADEN_MISLUKT = "Je projecten laden is mislukt."
AL_BEZIG = "Er loopt al een toevoeging. Wacht tot die klaar is."
AFGEBROKEN = "Afgebroken. Of de entiteit is toegevoegd, zie je in Mijn projecten."
ABONNEMENT = "Naar je abonnement"
ASPECTEN = "Aspecten kiezen op motomo.nl"
ASPECTEN_TIP = (
    "Een entiteit komt zonder aspecten in je catalogus. Aspecten kiest de eigenaar of een beheerder op motomo.nl."
)
MOTOMO = "Mijn projecten op motomo.nl"

Terug = Callable[[BaseException | None, Any], None]


class Regisseur(Protocol):
    def laad_projecten(self, paneel: ToevoegPaneel, terug: Terug) -> None: ...

    def voeg_toe(self, paneel: ToevoegPaneel, project: Project, terug: Terug) -> bool:
        """Start de schrijfactie; False als er al een loopt (dan gebeurt er niets)."""
        ...

    def open_url(self, url: str) -> None: ...


class ToevoegPaneel(QWidget):
    """Standen: `rust` (de knop), `laden` (projecten ophalen), `kiezen` (keuzelijst met Toevoegen en Annuleren),
    `bezig` (de schrijfactie loopt). Een klik in een andere stand dan verwacht doet niets: twee keer klikken geeft
    nooit twee aanroepen."""

    gewijzigd = pyqtSignal()  # de inhoud veranderde: de regel heeft misschien een andere hoogte nodig

    def __init__(self, entiteit: str, regisseur: Regisseur, parent: QWidget | None = None):
        super().__init__(parent)
        self.entiteit = entiteit
        self._regisseur = regisseur
        self.stand = "rust"
        self._kandidaten: dict[str, Project] = {}

        self.knop = QPushButton(KNOP, self)
        self.kies = QLabel(KIES, self)
        self.keuze = QComboBox(self)
        self.bevestig = QPushButton(TOEVOEGEN, self)
        self.terug = QPushButton(ANNULEREN, self)
        self.tekst = QLabel(self)
        self.tekst.setTextFormat(Qt.TextFormat.PlainText)  # de tekst van de dienst: nooit als HTML
        self.tekst.setWordWrap(True)
        self.abonnement = QPushButton(ABONNEMENT, self)
        self.aspecten = QPushButton(ASPECTEN, self)
        self.aspecten.setToolTip(ASPECTEN_TIP)
        self.motomo = QPushButton(MOTOMO, self)
        for knop in (self.abonnement, self.aspecten, self.motomo):
            knop.setFlat(True)

        bovenaan = QHBoxLayout()
        bovenaan.setContentsMargins(0, 0, 0, 0)
        bovenaan.addWidget(self.knop)
        bovenaan.addStretch(1)
        kiezen = QHBoxLayout()
        kiezen.setContentsMargins(0, 0, 0, 0)
        kiezen.addWidget(self.kies)
        kiezen.addWidget(self.keuze, 1)
        kiezen.addWidget(self.bevestig)
        kiezen.addWidget(self.terug)
        verder = QHBoxLayout()
        verder.setContentsMargins(0, 0, 0, 0)
        verder.addWidget(self.abonnement)
        verder.addWidget(self.aspecten)
        verder.addWidget(self.motomo)
        verder.addStretch(1)
        kolom = QVBoxLayout(self)
        kolom.setContentsMargins(0, 4, 0, 0)
        kolom.setSpacing(2)
        kolom.addLayout(bovenaan)
        kolom.addLayout(kiezen)
        kolom.addWidget(self.tekst)
        kolom.addLayout(verder)

        self.knop.clicked.connect(lambda: self._start())
        self.bevestig.clicked.connect(lambda: self._bevestig())
        self.terug.clicked.connect(lambda: self._annuleer_keuze())
        self.abonnement.clicked.connect(lambda: self._regisseur.open_url(links.abonnement_url()))
        self.aspecten.clicked.connect(lambda: self._regisseur.open_url(links.entiteit_url(self.entiteit)))
        self.motomo.clicked.connect(lambda: self._regisseur.open_url(links.projecten_url()))
        self._toon("rust")

    # -- standen ---------------------------------------------------------------------------------------------

    def _toon(self, stand: str, tekst: str = "", *, abonnement=False, aspecten=False, motomo=False) -> None:
        self.stand = stand
        self.knop.setVisible(stand in ("rust", "laden"))
        self.knop.setEnabled(stand == "rust")
        for widget in (self.kies, self.keuze, self.bevestig, self.terug):
            widget.setVisible(stand in ("kiezen", "bezig"))
        for widget in (self.keuze, self.bevestig, self.terug):
            widget.setEnabled(stand == "kiezen")
        self.tekst.setText(tekst)
        self.tekst.setVisible(bool(tekst))
        self.abonnement.setVisible(abonnement)
        self.aspecten.setVisible(aspecten)
        self.motomo.setVisible(motomo)
        self.gewijzigd.emit()

    def zet_terug(self) -> None:
        """Uitgelogd: weer de knop, zonder tekst; een lopende keuze vervalt."""
        self._kandidaten = {}
        self.keuze.clear()
        self._toon("rust")

    def afgebroken(self) -> None:
        """Het tabblad annuleerde wat liep (dock dicht). Liep de schrijfactie, dan is de uitkomst niet bekend."""
        if self.stand == "bezig":
            self._toon("rust", AFGEBROKEN)
        elif self.stand == "laden":
            self._toon("rust")

    # -- acties ----------------------------------------------------------------------------------------------

    def _start(self) -> None:
        if self.stand != "rust":
            return
        self._toon("laden", LADEN)
        self._regisseur.laad_projecten(self, self._na_laden)

    def _na_laden(self, fout: BaseException | None, projecten) -> None:
        if self.stand != "laden":
            return  # intussen teruggezet (uitgelogd of afgebroken)
        if fout is not None or projecten is None:
            self._toon("rust", _laadfout(fout))
            return
        keuze = toevoegen.keuze(projecten, self.entiteit)
        if keuze.reden is not None:
            self._toon("rust", keuze.reden, motomo=True)
            return
        self._kandidaten = {p.id: p for p in keuze.kandidaten}
        self.keuze.clear()
        for project in keuze.kandidaten:
            self.keuze.addItem(toevoegen.projectlabel(project), project.id)
        self.keuze.setCurrentIndex(0)
        self._toon("kiezen")

    def _bevestig(self) -> None:
        if self.stand != "kiezen":
            return
        project = self._kandidaten.get(self.keuze.currentData())
        if project is None:
            return
        self._toon("bezig", BEZIG.format(project=toevoegen.projectlabel(project)))
        gestart = self._regisseur.voeg_toe(self, project, lambda f, r: self._na_toevoegen(project, f))
        if not gestart:
            self._toon("kiezen", AL_BEZIG)

    def _na_toevoegen(self, project: Project, fout: BaseException | None) -> None:
        if self.stand != "bezig":
            return
        self._kandidaten = {}
        self.keuze.clear()
        if fout is None:
            self._toon("rust", toevoegen.gelukt_tekst(project), aspecten=True)
            return
        uitkomst = toevoegen.weigering(fout)
        self._toon("rust", uitkomst.tekst, abonnement=uitkomst.abonnement)

    def _annuleer_keuze(self) -> None:
        if self.stand != "kiezen":
            return
        self._kandidaten = {}
        self.keuze.clear()
        self._toon("rust")


def _laadfout(fout: BaseException | None) -> str:
    if isinstance(fout, NotLoggedIn):
        return fout.message
    if isinstance(fout, ApiError):
        return uitleg(fout)  # de tekst van de dienst, of bij status 0 een zin van de plugin ("Geen verbinding …")
    return LADEN_MISLUKT
