# SPDX-License-Identifier: GPL-2.0-or-later
"""Het tabblad "Stijlen": per laag de stijlen uit de database van de organisatie, met van wie ze zijn en welke een
nieuwe laag krijgt. Alleen met een sessie; zonder toont het de uitleg en de knop om in te loggen.

Laden gaat in twee taken met een stap op de hoofdthread ertussen, zoals "Zet op": eerst de levering en de
databaselogin, dan de auth-configuratie (QgsAuthManager), dan het lezen van de database."""

from __future__ import annotations

from typing import Callable

from qgis.core import Qgis, QgsMessageLog, QgsTask
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..api import catalog
from ..api.catalog import DbLogin, Delivery
from ..api.client import ApiClient
from ..api.errors import ApiError, NotLoggedIn
from ..core import layers, stijlen, stijlopslag
from .projects_tab import LEVERING_ONBEKEND, levering_tekst, zet_op_foutmelding
from .taken import TaakBeheer

UITLEG = "Log in om de stijlen in de database van je organisatie te zien."
BEZIG = "Bezig met laden…"
GEEN_STIJLEN = "De database van je organisatie heeft nog geen stijlen."
ONBEREIKBAAR = "De database is niet bereikbaar of weigerde de login. Probeer het later opnieuw."
LADEN_MISLUKT = "De stijlen laden is mislukt."
VERNIEUWEN = "Vernieuwen"
TOEPASSEN = "Toepassen"
VAN = {"motomo": "motomo", "eigen": "eigen", "collega": "collega"}
STANDAARD_TEKEN = "●"
STANDAARD_TIP = "Deze stijl krijgt een nieuwe laag bij Zet op."
STIJL_ID = Qt.ItemDataRole.UserRole


class StijlenTab(QWidget):
    def __init__(
        self,
        client: ApiClient,
        melding: Callable[[str], None],
        ingelogd: Callable[[], bool],
        inloggen: Callable[[], None] = lambda: None,
        succes: Callable[[str], None] | None = None,
        geselecteerde_lagen: Callable[[], list] = lambda: [],
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._client = client
        self._melding = melding
        self._ingelogd = ingelogd
        self._succes = succes or melding
        self._geselecteerde_lagen = geselecteerde_lagen  # de lagen die in de lagenboom van QGIS gekozen zijn
        self._beheer = TaakBeheer()
        self._volgnummer = 0  # alleen het antwoord op de laatste aanvraag mag de boom bijwerken
        self._geladen = False
        self._was_ingelogd: bool | None = None
        self._verbinding: str | None = None  # waarmee `_lagen` is gelezen
        self._lagen: tuple[stijlen.Laag, ...] = ()
        self.bezig = False

        self.uitleg = QLabel(UITLEG, self)
        self.uitleg.setWordWrap(True)
        self.inloggen = QPushButton("Inloggen", self)
        self.status = QLabel(self)
        self.status.setWordWrap(True)
        self.boom = QTreeWidget(self)
        self.boom.setColumnCount(3)
        self.boom.setHeaderLabels(["Stijl", "Van", "Standaard"])
        self.boom.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        kop = self.boom.header()
        kop.setStretchLastSection(False)
        kop.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        kop.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        kop.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.vernieuw = QPushButton(VERNIEUWEN, self)
        self.toepassen = QPushButton(TOEPASSEN, self)
        self.toepassen.setEnabled(False)

        uit = QHBoxLayout()
        uit.setContentsMargins(0, 0, 0, 0)
        uit.addWidget(self.inloggen)
        uit.addStretch(1)
        self._uit = QWidget(self)
        self._uit.setLayout(uit)
        knoppen = QHBoxLayout()
        knoppen.setContentsMargins(0, 0, 0, 0)
        knoppen.addWidget(self.vernieuw)
        knoppen.addWidget(self.toepassen)
        knoppen.addStretch(1)
        self._knoppen = QWidget(self)
        self._knoppen.setLayout(knoppen)
        kolom = QVBoxLayout(self)
        kolom.addWidget(self.uitleg)
        kolom.addWidget(self._uit)
        kolom.addWidget(self.status)
        kolom.addWidget(self.boom, 1)
        kolom.addWidget(self._knoppen)

        self.inloggen.clicked.connect(lambda: inloggen())
        self.vernieuw.clicked.connect(self.vernieuwen)
        self.destroyed.connect(self._beheer.sluit)
        self._weergave_bijwerken()

    # -- sessie en laden ---------------------------------------------------------------------------------

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.ververs_als_nodig()

    def sessie_bijgewerkt(self) -> None:
        """Aanroepen als de sessie kan zijn gewijzigd: ruimt op bij uitloggen. Na inloggen laadt het tabblad pas als
        het te zien is. Een verversing van het token (zelfde toestand) doet niets."""
        ingelogd = self._ingelogd()
        if ingelogd == self._was_ingelogd:
            return
        self._was_ingelogd = ingelogd
        if not ingelogd:
            self.annuleer()
            self._geladen = False
            self._weergeven((), None)
        self._weergave_bijwerken()
        self.ververs_als_nodig()

    def ververs_als_nodig(self) -> None:
        """Laadt als het tabblad te zien is en sinds het inloggen (of een afgebroken aanvraag) nog niet laadde."""
        if not self._geladen and self.isVisible():
            self.vernieuwen()

    def vernieuwen(self) -> None:
        """delivery → db_login in een taak; daarna op de hoofdthread de auth-configuratie, en dan het lezen."""
        if not self._ingelogd():
            return
        self._geladen = True
        self._volgnummer += 1
        volgnummer = self._volgnummer
        self.bezig = True
        self._zet_status(BEZIG)
        self.vernieuw.setEnabled(False)
        client = self._client

        def werk(task: QgsTask):
            # Buiten de hoofdthread: alleen het netwerk, geen widgets of QgsAuthManager.
            levering = catalog.delivery(client)
            if levering.state == "not-delivering" or not levering.database_id:
                return levering, None
            return levering, catalog.db_login(client, levering.database_id)

        def klaar(fout: BaseException | None, resultaat) -> None:
            self._login_klaar(volgnummer, fout, resultaat)

        self._beheer.start("motomo: databaselogin ophalen", werk, klaar)

    def _login_klaar(
        self, volgnummer: int, fout: BaseException | None, resultaat: tuple[Delivery, DbLogin | None] | None
    ) -> None:
        # Op de hoofdthread. Een oudere aanvraag is ingehaald: zijn antwoord en zijn fout zijn niet meer van belang.
        if volgnummer != self._volgnummer:
            return
        if fout is not None or resultaat is None:
            self._laden_mislukt(fout)
            return
        levering, login = resultaat
        if login is None:
            self._klaar_met_laden(levering_tekst(levering) or LEVERING_ONBEKEND)
            self._weergeven((), None)
            return
        try:
            # Kan het venster voor het hoofdwachtwoord openen; daarbinnen kan de sessie verlopen of de plugin sluiten.
            authcfg = layers.ensure_db_authcfg(login, levering.database_id)
            if self._ingehaald(volgnummer):
                return
            self._lezen(volgnummer, stijlopslag.verbinding(login, authcfg))
        except Exception as mislukt:  # noqa: BLE001 - elke fout wordt een melding, nooit een traceback in QGIS
            if not self._ingehaald(volgnummer):
                self._laden_mislukt(mislukt)

    def _ingehaald(self, volgnummer: int) -> bool:
        return volgnummer != self._volgnummer or self._beheer.gesloten

    def _lezen(self, volgnummer: int, verbinding: str) -> None:
        def werk(task: QgsTask):
            # Een database die niet antwoordt houdt zo de taak vast en niet QGIS.
            return (stijlopslag.lees(verbinding),)  # een tupel: een leeg resultaat komt niet door TaakBeheer

        def klaar(fout: BaseException | None, resultaat) -> None:
            self._klaar(volgnummer, verbinding, fout, resultaat)

        self._beheer.start("motomo: stijlen lezen", werk, klaar)

    def _klaar(
        self,
        volgnummer: int,
        verbinding: str,
        fout: BaseException | None,
        resultaat: tuple[stijlopslag.Gelezen] | None,
    ) -> None:
        if volgnummer != self._volgnummer:
            return
        if fout is not None or resultaat is None:
            self._laden_mislukt(fout)
            return
        try:
            (gelezen,) = resultaat
            lagen = stijlen.per_laag(gelezen.stijlen) if gelezen.beschikbaar else ()
            self._klaar_met_laden("" if lagen else GEEN_STIJLEN)
            self._weergeven(lagen, verbinding)
        except Exception as mislukt:  # noqa: BLE001 - QGIS slikt een fout in een terugroep in; dan bleef het bezig
            self._laden_mislukt(mislukt)

    def _laden_mislukt(self, fout: BaseException | None) -> None:
        """Eén melding; een lijst die er al stond blijft staan. Zonder fout is de taak afgebroken: geen melding."""
        if isinstance(fout, stijlopslag.Onbereikbaar):
            self._klaar_met_laden(ONBEREIKBAAR)
            self._melding(ONBEREIKBAAR)
            return
        self._klaar_met_laden("")
        if fout is None:
            return
        if isinstance(fout, (ApiError, NotLoggedIn, layers.AuthStoreError)):
            self._melding(zet_op_foutmelding(fout))
            return
        # Alleen de soort fout: de tekst kan de login noemen.
        QgsMessageLog.logMessage(f"Stijlen laden: {type(fout).__name__}", "motomo", Qgis.MessageLevel.Warning)
        self._melding(LADEN_MISLUKT)

    def _klaar_met_laden(self, status: str) -> None:
        self.bezig = False
        self.vernieuw.setEnabled(True)
        self._zet_status(status)

    def annuleer(self) -> None:
        """Lopende taken afbreken (dock gesloten); een latere terugroep raakt het tabblad niet meer."""
        self._beheer.annuleer()
        self._volgnummer += 1
        if self.bezig or not self._lagen:
            self._geladen = False  # bij het volgende tonen opnieuw laden
        self._klaar_met_laden("")

    def sluit(self) -> None:
        """Bij unload: annuleren en daarna nooit meer een terugroep uitvoeren."""
        self._beheer.sluit()

    # -- weergave ----------------------------------------------------------------------------------------

    def _weergave_bijwerken(self) -> None:
        ingelogd = self._ingelogd()
        for widget in (self.uitleg, self._uit):
            widget.setVisible(not ingelogd)
        for widget in (self.boom, self._knoppen):
            widget.setVisible(ingelogd)
        self._zet_status(self.status.text())

    def _zet_status(self, tekst: str) -> None:
        self.status.setText(tekst)
        self.status.setVisible(self._ingelogd() and bool(tekst))  # een leeg label neemt geen ruimte in

    def _gekozen_id(self) -> int | None:
        item = self.boom.currentItem()
        return item.data(0, STIJL_ID) if item is not None else None

    def _weergeven(self, lagen: tuple[stijlen.Laag, ...], verbinding: str | None) -> None:
        """Bouwt de boom opnieuw op; de gekozen stijl blijft gekozen als zijn id er nog is."""
        gekozen = self._gekozen_id()
        self._lagen, self._verbinding = lagen, verbinding
        self.boom.clear()
        for laag in lagen:
            ouder = QTreeWidgetItem(self.boom, [laag.titel])
            ouder.setFlags(ouder.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            ouder.setExpanded(True)
            for stijl in laag.stijlen:
                regel = QTreeWidgetItem(ouder, [stijl.naam, VAN[stijlen.herkomst(stijl)]])
                regel.setData(0, STIJL_ID, stijl.id)
                if stijl == laag.standaard:
                    regel.setText(2, STANDAARD_TEKEN)
                    regel.setToolTip(2, STANDAARD_TIP)
                if stijl.id == gekozen:
                    self.boom.setCurrentItem(regel)
