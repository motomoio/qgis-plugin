# SPDX-License-Identifier: GPL-2.0-or-later
"""Het tabblad "Stijlen": per laag de stijlen uit de database van de organisatie, met van wie ze zijn en welke een
nieuwe laag krijgt. Alleen met een sessie; zonder toont het de uitleg en de knop om in te loggen.

Laden gaat in twee taken met een stap op de hoofdthread ertussen, zoals "Zet op": eerst de levering en de
databaselogin, dan de auth-configuratie (QgsAuthManager), dan het lezen van de database.

Toepassen leest de QML van de gekozen stijl in een taak en zet hem op de hoofdthread op één laag in het project."""

from __future__ import annotations

from typing import Callable

from qgis.core import Qgis, QgsMapLayer, QgsMessageLog, QgsProject, QgsTask
from qgis.PyQt.QtCore import Qt, QTimer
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
KIES_STIJL_TIP = "Kies eerst een stijl."
NIET_IN_PROJECT_TIP = "Deze laag staat niet in je project."
TOEGEPAST = "{stijl} staat nu op de laag {laag}."
PAST_NIET = "De stijl {stijl} past niet op de laag {laag}; er is niets veranderd."
STIJL_WEG = "De stijl {stijl} staat niet meer in de database. Vernieuw de lijst."
TOEPASSEN_MISLUKT = "De stijl toepassen is mislukt."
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
        self._gebruiker: str | None = None  # de databaselogin waarvoor `_lagen` is gelezen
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
        self.boom.itemSelectionChanged.connect(self._toepassen_bijwerken)
        self.toepassen.clicked.connect(self._toepassen)
        self.destroyed.connect(self._beheer.sluit)
        # Lagen die in het project bij komen of weggaan bepalen of Toepassen kan. Eén keer na deze ronde van de event
        # loop: QGIS meldt lagen vaak per stuk, en een nieuwe laag staat bij het signaal nog niet in de lagenboom.
        self._lagen_timer = QTimer(self)
        self._lagen_timer.setSingleShot(True)
        self._lagen_timer.setInterval(0)
        self._lagen_timer.timeout.connect(self._toepassen_bijwerken)
        QgsProject.instance().layersAdded.connect(self._lagen_gewijzigd)
        QgsProject.instance().layersRemoved.connect(self._lagen_gewijzigd)
        self._weergave_bijwerken()
        self._toepassen_bijwerken()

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
            self._weergeven((), None, None)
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
        self._zet_bezig(True)
        self._zet_status(BEZIG)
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
            self._weergeven((), None, None)
            return
        try:
            # Kan het venster voor het hoofdwachtwoord openen; daarbinnen kan de sessie verlopen of de plugin sluiten.
            authcfg = layers.ensure_db_authcfg(login, levering.database_id)
            if self._ingehaald(volgnummer):
                return
            self._lezen(volgnummer, stijlopslag.verbinding(login, authcfg), login.username)
        except Exception as mislukt:  # noqa: BLE001 - elke fout wordt een melding, nooit een traceback in QGIS
            if not self._ingehaald(volgnummer):
                self._laden_mislukt(mislukt)

    def _ingehaald(self, volgnummer: int) -> bool:
        return volgnummer != self._volgnummer or self._beheer.gesloten

    def _lezen(self, volgnummer: int, verbinding: str, gebruiker: str) -> None:
        def werk(task: QgsTask):
            # Een database die niet antwoordt houdt zo de taak vast en niet QGIS.
            return (stijlopslag.lees(verbinding, gebruiker),)  # een tupel: een leeg resultaat komt niet door TaakBeheer

        def klaar(fout: BaseException | None, resultaat) -> None:
            self._klaar(volgnummer, verbinding, gebruiker, fout, resultaat)

        self._beheer.start("motomo: stijlen lezen", werk, klaar)

    def _klaar(
        self,
        volgnummer: int,
        verbinding: str,
        gebruiker: str,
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
            self._weergeven(lagen, verbinding, gebruiker)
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
        self._zet_bezig(False)
        self._zet_status(status)

    def _zet_bezig(self, bezig: bool) -> None:
        self.bezig = bezig
        self.vernieuw.setEnabled(not bezig)
        self._toepassen_bijwerken()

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
        self._lagen_timer.stop()
        for signaal in (QgsProject.instance().layersAdded, QgsProject.instance().layersRemoved):
            try:
                signaal.disconnect(self._lagen_gewijzigd)
            except (TypeError, RuntimeError):
                pass

    # -- toepassen ---------------------------------------------------------------------------------------

    def _gekozen(self) -> tuple[stijlen.Laag, stijlen.Stijl] | None:
        gekozen = self._gekozen_id()
        for laag in self._lagen:
            for stijl in laag.stijlen:
                if stijl.id == gekozen:
                    return laag, stijl
        return None

    def _doellaag(self, laag: stijlen.Laag) -> QgsMapLayer | None:
        """De laag in het project die de stijl krijgt: bij meer dan één de geselecteerde, anders de bovenste."""
        lagen = stijlopslag.lagen_voor(QgsProject.instance(), laag.tabel, laag.geometriekolom)
        return stijlen.kies_laag(lagen, self._geselecteerde_lagen())

    def _lagen_gewijzigd(self, *_) -> None:
        if self._lagen:
            self._lagen_timer.start()

    def _toepassen_bijwerken(self) -> None:
        gekozen = self._gekozen()
        if gekozen is None:
            hint = KIES_STIJL_TIP
        else:
            hint = "" if self._doellaag(gekozen[0]) is not None else NIET_IN_PROJECT_TIP
        self.toepassen.setEnabled(not hint and not self.bezig)
        self.toepassen.setToolTip(hint)

    def _toepassen(self) -> None:
        """De QML lezen in een taak; daarna op de hoofdthread de stijl op de laag zetten."""
        gekozen, verbinding = self._gekozen(), self._verbinding
        if self.bezig or gekozen is None or verbinding is None:
            return
        laag, stijl = gekozen
        doel = self._doellaag(laag)
        if doel is None:  # net uit het project gehaald; de timer liep nog niet
            self._toepassen_bijwerken()
            return
        doel_id = doel.id()  # alleen de laag van de klik krijgt de stijl, wat er tijdens het lezen ook verandert
        self._volgnummer += 1
        volgnummer = self._volgnummer
        self._zet_bezig(True)

        def werk(task: QgsTask):
            return (stijlopslag.lees_qml(verbinding, stijl.id),)  # een tupel: een lege QML komt niet door TaakBeheer

        def klaar(fout: BaseException | None, resultaat) -> None:
            self._qml_klaar(volgnummer, laag, stijl, doel_id, fout, resultaat)

        self._beheer.start("motomo: stijl toepassen", werk, klaar)

    def _qml_klaar(
        self,
        volgnummer: int,
        laag: stijlen.Laag,
        stijl: stijlen.Stijl,
        doel_id: str,
        fout: BaseException | None,
        resultaat: tuple[str] | None,
    ) -> None:
        if volgnummer != self._volgnummer:
            return
        try:
            self._zet_bezig(False)
            if fout is not None or resultaat is None:
                self._toepassen_mislukt(fout)
                return
            (qml,) = resultaat
            self._zet_op_laag(laag, stijl, doel_id, qml)
        except Exception as mislukt:  # noqa: BLE001 - QGIS slikt een fout in een terugroep in; dan bleef het stil
            self._toepassen_mislukt(mislukt)

    def _zet_op_laag(self, laag: stijlen.Laag, stijl: stijlen.Stijl, doel_id: str, qml: str) -> None:
        if not qml:
            self._melding(STIJL_WEG.format(stijl=stijl.naam))
            return
        lagen = stijlopslag.lagen_voor(QgsProject.instance(), laag.tabel, laag.geometriekolom)
        doel = next((la for la in lagen if la.id() == doel_id), None)  # tijdens het lezen kan de laag zijn weggehaald
        if doel is None:
            return
        if stijlopslag.pas_toe(doel, stijl.naam, qml):
            self._succes(TOEGEPAST.format(stijl=stijl.naam, laag=doel.name()))
        else:
            self._melding(PAST_NIET.format(stijl=stijl.naam, laag=doel.name()))

    def _toepassen_mislukt(self, fout: BaseException | None) -> None:
        """Eén melding. Zonder fout is de taak afgebroken: geen melding."""
        if fout is None:
            return
        if isinstance(fout, stijlopslag.Onbereikbaar):
            self._melding(ONBEREIKBAAR)
            return
        # Alleen de soort fout: de tekst kan de login noemen.
        QgsMessageLog.logMessage(f"Stijl toepassen: {type(fout).__name__}", "motomo", Qgis.MessageLevel.Warning)
        self._melding(TOEPASSEN_MISLUKT)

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
        gekozen = self.boom.selectedItems()  # niet currentItem: die blijft staan als de selectie wordt opgeheven
        return gekozen[0].data(0, STIJL_ID) if gekozen else None

    def _weergeven(self, lagen: tuple[stijlen.Laag, ...], verbinding: str | None, gebruiker: str | None) -> None:
        """Bouwt de boom opnieuw op; de gekozen stijl blijft gekozen als zijn id er nog is."""
        gekozen = self._gekozen_id()
        self._lagen, self._verbinding, self._gebruiker = lagen, verbinding, gebruiker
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
        self._toepassen_bijwerken()
