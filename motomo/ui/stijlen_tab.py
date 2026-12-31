# SPDX-License-Identifier: GPL-2.0-or-later
"""Het tabblad "Stijlen": per laag de stijlen uit de database van de organisatie, met van wie ze zijn en welke een
nieuwe laag krijgt. Alleen met een sessie; zonder toont het de uitleg en de knop om in te loggen.

Laden gaat in twee taken met een stap op de hoofdthread ertussen, zoals "Zet op": eerst de levering en de
databaselogin, dan de auth-configuratie (QgsAuthManager), dan het lezen van de database.

Toepassen leest de QML van de gekozen stijl in een taak en zet hem op de hoofdthread op één laag in het project.

Schrijven gebeurt alleen na een klik en gaat via `_schrijf`: de wijziging en het opnieuw lezen van de lijst in één taak,
en pas succes als het resultaat in die lijst staat.

Is het open project een offline kopie (motomoio/core#4839), dan zegt één regel dat stijlen alleen voor databaselagen
werken. Laadt het tabblad daar vanzelf en is er geen verbinding, dan blijft een melding weg; na een klik niet."""

from __future__ import annotations

from dataclasses import replace
from typing import Callable

from qgis.core import Qgis, QgsMapLayer, QgsMessageLog, QgsProject, QgsTask
from qgis.PyQt.QtCore import Qt, QTimer
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QMessageBox,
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
from ..core.offline_lezen import is_offline
from .bevestigvraag import Bevestigvraag
from .projects_tab import LEVERING_ONBEKEND, geen_verbinding, levering_tekst, zet_op_foutmelding
from .taken import TaakBeheer

UITLEG = "Log in om de stijlen in de database van je organisatie te zien."
OFFLINE_REGEL = "Dit is een offline kopie. Stijlen uit de database werken alleen voor databaselagen."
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
OPSLAAN = "Opslaan als eigen stijl…"
OPSLAAN_TITEL = "Opslaan als eigen stijl"
NAAM_VRAAG = "Naam van de stijl voor {laag}:"
GEEN_SCHRIJFRECHT_TIP = "Je login mag geen stijlen opslaan."
KIES_LAAG_TIP = "Kies eerst een laag of een stijl."
NAAM_VAN_MOTOMO = "Die naam is van motomo. Kies een andere naam."
NAAM_VAN_COLLEGA = "Een collega heeft al een stijl met die naam op deze laag. Kies een andere naam."
NAAM_LEEG = "Geef de stijl een naam."
NAAM_GEWEIGERD = {"leeg": NAAM_LEEG, "motomo": NAAM_VAN_MOTOMO, "collega": NAAM_VAN_COLLEGA}
OVERSCHRIJVEN_VRAAG = "Je hebt al een stijl {stijl} op de laag {laag}. Overschrijven?"
OVERSCHRIJVEN = "Overschrijven"
ANNULEREN = "Annuleren"
OPGESLAGEN = "{stijl} is opgeslagen als eigen stijl van {laag}."
NIET_OPGESLAGEN = "Niet opgeslagen: je login mag dit niet wijzigen."
STIJL_NIET_LEESBAAR = "De stijl van de laag {laag} kon niet worden gelezen."
SCHRIJVEN_MISLUKT = "De wijziging is mislukt."
ANDERE_LOGIN = "De databaseverbinding is nog van een andere login. Herstart QGIS en probeer het opnieuw."
MAAK_STANDAARD = "Maak standaard"
GEEN_STANDAARD = "Geen standaard meer"
VERWIJDEREN = "Verwijderen"
VAN_MOTOMO_TIP = "Deze stijl is van motomo."
VAN_COLLEGA_TIP = "Deze stijl is van een collega."
VAN_EEN_ANDER_TIP = {"motomo": VAN_MOTOMO_TIP, "collega": VAN_COLLEGA_TIP}
AL_STANDAARD_TIP = "Deze stijl is al de standaard."
GEEN_STANDAARD_TIP = "Deze stijl is geen standaard."
NU_STANDAARD = "{stijl} is nu de standaard van {laag}."
NIET_MEER_STANDAARD = "{stijl} is geen standaard meer van {laag}."
VERWIJDERD = "{stijl} is verwijderd."
VERWIJDER_VRAAG = "De stijl {stijl} van de laag {laag} verwijderen? Dat kan niet ongedaan worden gemaakt."
STIJL_ID = Qt.ItemDataRole.UserRole


def vraag_naam(parent: QWidget | None, laag: str) -> str | None:
    """Vraagt in een modaal venster de naam van de stijl; None bij annuleren."""
    naam, ja = QInputDialog.getText(parent, OPSLAAN_TITEL, NAAM_VRAAG.format(laag=laag))
    return naam if ja else None


def bevestig_venster(parent: QWidget | None, vraag: str, knop: str) -> tuple[QMessageBox, QPushButton]:
    """De vraag voor een wijziging die een eigen stijl kan kosten; Annuleren is de standaard (`Bevestigvraag`)."""
    box = Bevestigvraag(parent)
    box.setIcon(QMessageBox.Icon.Question)
    box.setText(vraag)
    return box, box.zet_knoppen(knop, ANNULEREN)


def bevestig(parent: QWidget | None, vraag: str, knop: str) -> bool:
    """Toont `bevestig_venster` modaal; True als de gebruiker de knop koos."""
    box, doen = bevestig_venster(parent, vraag, knop)
    box.exec()
    gekozen = box.clickedButton() is doen
    box.deleteLater()
    return gekozen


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
        vraag_naam: Callable[[str], str | None] | None = None,
        bevestig: Callable[[str, str], bool] | None = None,
    ):
        super().__init__(parent)
        self._client = client
        self._melding = melding
        self._ingelogd = ingelogd
        self._succes = succes or melding
        self._geselecteerde_lagen = geselecteerde_lagen  # de lagen die in de lagenboom van QGIS gekozen zijn
        self._vraag_naam = vraag_naam or self._toon_naamvenster
        self._bevestig = bevestig or self._toon_bevestigvenster
        self._beheer = TaakBeheer()
        self._volgnummer = 0  # alleen het antwoord op de laatste aanvraag mag de boom bijwerken
        self._geladen = False
        self._was_ingelogd: bool | None = None
        self._verbinding: str | None = None  # waarmee `_lagen` is gelezen
        self._gebruiker: str | None = None  # de databaselogin waarvoor `_lagen` is gelezen
        self._stijlen: tuple[stijlen.Stijl, ...] = ()
        self._schrijven = False  # of de login stijlen mag opslaan
        self._lagen: tuple[stijlen.Laag, ...] = ()  # `_stijlen` per laag, met de lagen in het project; zo staat de boom
        self.bezig = False
        self._vanzelf = False  # het laatste laden begon zonder klik van de gebruiker

        self.offline = QLabel(OFFLINE_REGEL, self)
        self.offline.setWordWrap(True)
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
        self.opslaan = QPushButton(OPSLAAN, self)
        self.maak_standaard = QPushButton(MAAK_STANDAARD, self)
        self.geen_standaard = QPushButton(GEEN_STANDAARD, self)
        self.verwijderen = QPushButton(VERWIJDEREN, self)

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
        knoppen.addWidget(self.opslaan)
        knoppen.addStretch(1)
        self._knoppen = QWidget(self)
        self._knoppen.setLayout(knoppen)
        eigen = QHBoxLayout()
        eigen.setContentsMargins(0, 0, 0, 0)
        eigen.addWidget(self.maak_standaard)
        eigen.addWidget(self.geen_standaard)
        eigen.addWidget(self.verwijderen)
        eigen.addStretch(1)
        self._eigen = QWidget(self)  # wat alleen met een eigen stijl kan
        self._eigen.setLayout(eigen)
        kolom = QVBoxLayout(self)
        kolom.addWidget(self.offline)
        kolom.addWidget(self.uitleg)
        kolom.addWidget(self._uit)
        kolom.addWidget(self.status)
        kolom.addWidget(self.boom, 1)
        kolom.addWidget(self._knoppen)
        kolom.addWidget(self._eigen)

        self.inloggen.clicked.connect(lambda: inloggen())
        self.vernieuw.clicked.connect(self.vernieuwen)
        self.boom.itemSelectionChanged.connect(self._knoppen_bijwerken)
        self.toepassen.clicked.connect(self._toepassen)
        self.opslaan.clicked.connect(self._opslaan)
        self.maak_standaard.clicked.connect(self._maak_standaard)
        self.geen_standaard.clicked.connect(self._geen_standaard)
        self.verwijderen.clicked.connect(self._verwijderen)
        self.destroyed.connect(self._beheer.sluit)
        # Lagen die in het project bij komen of weggaan bepalen de lijst en welke knoppen aan staan. Eén keer na deze
        # ronde van de event loop: QGIS meldt lagen vaak per stuk, en een nieuwe laag staat bij het signaal nog niet
        # in de lagenboom.
        self._lagen_timer = QTimer(self)
        self._lagen_timer.setSingleShot(True)
        self._lagen_timer.setInterval(0)
        self._lagen_timer.timeout.connect(self._project_bijwerken)
        QgsProject.instance().layersAdded.connect(self._lagen_gewijzigd)
        QgsProject.instance().layersRemoved.connect(self._lagen_gewijzigd)
        self._offline_bijwerken()
        self._weergave_bijwerken()
        self._knoppen_bijwerken()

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
            self._weergeven(None, None, None)
        self._weergave_bijwerken()
        self.ververs_als_nodig()

    def ververs_als_nodig(self) -> None:
        """Laadt als het tabblad te zien is en sinds het inloggen (of een afgebroken aanvraag) nog niet laadde."""
        if not self._geladen and self.isVisible():
            self._laad(vanzelf=True)

    def project_geopend(self) -> None:
        """Aanroepen als er een QGIS-project is geopend."""
        self._project_gewisseld()

    def project_gesloten(self) -> None:
        """Aanroepen als het QGIS-project leeg wordt: bij een nieuw project, en vóór een ander opengaat."""
        self._project_gewisseld()

    def _project_gewisseld(self) -> None:
        self._offline_bijwerken()
        self.ververs_als_nodig()  # als het laden in een offline kopie stil mislukte

    def _offline_bijwerken(self) -> None:
        self.offline.setVisible(is_offline(QgsProject.instance()))

    def vernieuwen(self) -> None:
        """De gebruiker vraagt om de lijst: elke fout is een melding."""
        self._laad(vanzelf=False)

    def _laad(self, vanzelf: bool) -> None:
        """delivery → db_login in een taak; daarna op de hoofdthread de auth-configuratie, en dan het lezen."""
        if not self._ingelogd():
            return
        self._geladen = True
        self._vanzelf = vanzelf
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
            self._weergeven(None, None, None)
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
            self._weergeven(gelezen, verbinding, gebruiker)
            self._klaar_met_laden(self._lijst_status())
        except Exception as mislukt:  # noqa: BLE001 - QGIS slikt een fout in een terugroep in; dan bleef het bezig
            self._laden_mislukt(mislukt)

    def _laden_mislukt(self, fout: BaseException | None) -> None:
        """Eén melding; een lijst die er al stond blijft staan. Zonder fout is de taak afgebroken: geen melding. Ook
        geen melding als het tabblad vanzelf laadde in een offline kopie en er geen verbinding of sessie is: daar zegt
        `OFFLINE_REGEL` genoeg, en bij het volgende tonen of het volgende project laadt het tabblad opnieuw."""
        onbereikbaar = isinstance(fout, stijlopslag.Onbereikbaar)
        if (
            fout is not None
            and self._vanzelf
            and (onbereikbaar or geen_verbinding(fout))
            and is_offline(QgsProject.instance())
        ):
            self._geladen = False
            self._klaar_met_laden("")
            return
        if onbereikbaar:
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
        self._knoppen_bijwerken()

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
        if self._verbinding is not None:
            self._lagen_timer.start()

    def _knoppen_bijwerken(self) -> None:
        self._toepassen_bijwerken()
        self._opslaan_bijwerken()
        self._eigen_bijwerken()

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
            self._knoppen_bijwerken()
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

    # -- schrijven ---------------------------------------------------------------------------------------

    def _opslaan_bijwerken(self) -> None:
        laag = self._gekozen_laag()
        if laag is None:
            hint = KIES_LAAG_TIP
        elif not self._schrijven:
            hint = GEEN_SCHRIJFRECHT_TIP
        else:
            hint = "" if self._doellaag(laag) is not None else NIET_IN_PROJECT_TIP
        self.opslaan.setEnabled(not hint and not self.bezig)
        self.opslaan.setToolTip(hint)

    def _opslaan(self) -> None:
        """Bewaart de stijl die bij de klik op de laag in het project staat, onder een gevraagde naam."""
        laag, verbinding, gebruiker = self._gekozen_laag(), self._verbinding, self._gebruiker
        if self.bezig or laag is None or verbinding is None or gebruiker is None:
            return
        doel = self._doellaag(laag)
        if doel is None:  # net uit het project gehaald; de timer liep nog niet
            self._knoppen_bijwerken()
            return
        # Vóór de vensters: die hebben een eigen event loop, en daarna hoeft de laag er niet meer te zijn.
        stijl = stijlopslag.stijl_van(doel)
        if stijl is None:
            self._melding(STIJL_NIET_LEESBAAR.format(laag=laag.titel))
            return
        geometrietype = doel.wkbType()
        naam = self._gevraagde_naam(laag)
        if naam is None:
            return
        qml, sld = stijl
        vorige = stijlen.eigen_met_naam(laag, naam)
        was_standaard = vorige.id if vorige is not None and vorige.standaard else None

        def bewaar() -> bool:
            return stijlopslag.bewaar(
                verbinding, gebruiker, laag.tabel, laag.geometriekolom, geometrietype, naam, qml, sld, was_standaard
            )

        def bewaarde(gelezen: stijlopslag.Gelezen) -> stijlen.Stijl | None:
            sleutel = (laag.tabel, laag.geometriekolom)
            nu = tuple(s for s in gelezen.stijlen if (s.tabel, s.geometriekolom) == sleutel)
            return stijlen.eigen_met_naam(replace(laag, stijlen=nu), naam)

        def gelukt(gelezen: stijlopslag.Gelezen) -> bool:
            nieuw = bewaarde(gelezen)
            return nieuw is not None and (was_standaard is None or nieuw.standaard)

        self._schrijf("Stijl opslaan", bewaar, gelukt, OPGESLAGEN.format(stijl=naam, laag=laag.titel), kies=bewaarde)

    def _gevraagde_naam(self, laag: stijlen.Laag) -> str | None:
        """De naam waaronder de stijl bewaard mag worden. None als de gebruiker annuleert, als de naam niet mag (dan met
        een melding), of als de sessie verliep of het tabblad sloot terwijl een venster openstond."""
        volgnummer = self._volgnummer
        antwoord = self._vraag_naam(laag.titel)
        if antwoord is None or self._ingehaald(volgnummer):
            return None
        naam = antwoord.strip()
        oordeel = stijlen.naam_oordeel(naam, laag)
        if oordeel in NAAM_GEWEIGERD:
            self._melding(NAAM_GEWEIGERD[oordeel])
            return None
        if oordeel == "overschrijven":
            ja = self._bevestig(OVERSCHRIJVEN_VRAAG.format(stijl=naam, laag=laag.titel), OVERSCHRIJVEN)
            if not ja or self._ingehaald(volgnummer):
                return None
        return naam

    def _eigen_bijwerken(self) -> None:
        """De drie knoppen voor een eigen stijl; de laag hoeft niet in het project te staan."""
        gekozen = self._gekozen()
        maak = geen = ""
        if gekozen is None:
            hint = KIES_STIJL_TIP
        elif not self._schrijven:
            hint = GEEN_SCHRIJFRECHT_TIP
        else:
            laag, stijl = gekozen
            hint = VAN_EEN_ANDER_TIP.get(stijlen.herkomst(stijl), "")
            # Een eigen stijl met de vlag die niet (meer) wint, kan opnieuw de standaard worden.
            maak = AL_STANDAARD_TIP if stijl == laag.standaard else ""
            geen = "" if stijl.standaard else GEEN_STANDAARD_TIP
        for knop, tip in (
            (self.maak_standaard, hint or maak),
            (self.geen_standaard, hint or geen),
            (self.verwijderen, hint),
        ):
            knop.setEnabled(not tip and not self.bezig)
            knop.setToolTip(tip)

    def _maak_standaard(self) -> None:
        gekozen = self._gekozen()
        if gekozen is None:
            return
        laag, stijl = gekozen

        def gelukt(gelezen: stijlopslag.Gelezen) -> bool:
            # De vlag alleen is niet genoeg: een collega kan intussen later gekozen hebben.
            nu = stijlen.standaard_per_laag(gelezen.stijlen).get((laag.tabel, laag.geometriekolom))
            return nu is not None and nu.id == stijl.id

        self._wijzig("Standaard maken", stijlopslag.maak_standaard, laag, stijl, gelukt, NU_STANDAARD)

    def _geen_standaard(self) -> None:
        gekozen = self._gekozen()
        if gekozen is None:
            return
        laag, stijl = gekozen

        def gelukt(gelezen: stijlopslag.Gelezen) -> bool:
            return any(s.id == stijl.id and not s.standaard for s in gelezen.stijlen)

        self._wijzig("Standaard uitzetten", stijlopslag.geen_standaard, laag, stijl, gelukt, NIET_MEER_STANDAARD)

    def _verwijderen(self) -> None:
        """Verwijdert de stijl uit de database, na een bevestiging. Lagen in het project houden hem."""
        gekozen = self._gekozen()
        if self.bezig or gekozen is None:
            return
        laag, stijl = gekozen
        volgnummer = self._volgnummer
        ja = self._bevestig(VERWIJDER_VRAAG.format(stijl=stijl.naam, laag=laag.titel), VERWIJDEREN)
        if not ja or self._ingehaald(volgnummer):  # het venster heeft een eigen event loop
            return

        def gelukt(gelezen: stijlopslag.Gelezen) -> bool:
            return all(s.id != stijl.id for s in gelezen.stijlen)

        self._wijzig("Stijl verwijderen", stijlopslag.verwijder, laag, stijl, gelukt, VERWIJDERD)

    def _wijzig(
        self,
        naam: str,
        actie: Callable[[str, str, int], bool],
        laag: stijlen.Laag,
        stijl: stijlen.Stijl,
        gelukt: Callable[[stijlopslag.Gelezen], bool],
        succes: str,
    ) -> None:
        """Eén van de acties van `stijlopslag` op de rij van deze stijl, via `_schrijf`."""
        verbinding, gebruiker = self._verbinding, self._gebruiker
        if verbinding is None or gebruiker is None:
            return
        self._schrijf(
            naam,
            lambda: actie(verbinding, gebruiker, stijl.id),
            gelukt,
            succes.format(stijl=stijl.naam, laag=laag.titel),
        )

    def _schrijf(
        self,
        naam: str,
        werk: Callable[[], bool],
        gelukt: Callable[[stijlopslag.Gelezen], bool],
        succes: str,
        kies: Callable[[stijlopslag.Gelezen], stijlen.Stijl | None] | None = None,
    ) -> None:
        """Draait `werk` in een taak en leest daarna in dezelfde taak de lijst opnieuw, ook als `werk` False geeft.
        `succes` als `werk` True gaf én `gelukt` het resultaat in de nieuwe lijst ziet; `kies` wijst dan de stijl aan
        die gekozen komt te staan. Anders NIET_OPGESLAGEN. Gooit `werk` een fout, dan wordt er niet opnieuw gelezen.
        `naam` is de naam van de actie in het logboek."""
        verbinding, gebruiker = self._verbinding, self._gebruiker
        if self.bezig or verbinding is None or gebruiker is None:
            return
        self._volgnummer += 1
        volgnummer = self._volgnummer
        self._zet_bezig(True)

        def taak(task: QgsTask):
            geschreven = werk()
            return geschreven, stijlopslag.lees(verbinding, gebruiker)

        def klaar(fout: BaseException | None, resultaat) -> None:
            if volgnummer != self._volgnummer:
                return
            try:
                self._zet_bezig(False)
                if fout is not None or resultaat is None:
                    self._schrijven_mislukt(naam, fout)
                    return
                geschreven, gelezen = resultaat
                self._weergeven(gelezen, verbinding, gebruiker)
                self._zet_status(self._lijst_status())
                if not (geschreven and gelukt(gelezen)):
                    self._melding(NIET_OPGESLAGEN)
                    return
                if kies is not None:
                    self._kies_stijl(kies(gelezen))
                self._succes(succes)
            except Exception as mislukt:  # noqa: BLE001 - QGIS slikt een fout in een terugroep in; dan bleef het stil
                self._schrijven_mislukt(naam, mislukt)

        self._beheer.start(f"motomo: {naam.lower()}", taak, klaar)

    def _schrijven_mislukt(self, naam: str, fout: BaseException | None) -> None:
        """Eén melding. Zonder fout is de taak afgebroken: geen melding."""
        if fout is None:
            return
        if isinstance(fout, stijlopslag.Onbereikbaar):
            self._melding(ONBEREIKBAAR)
            return
        if isinstance(fout, stijlopslag.AndereLogin):
            self._melding(ANDERE_LOGIN)
            return
        # Alleen de soort fout: de tekst kan de login noemen.
        QgsMessageLog.logMessage(f"{naam}: {type(fout).__name__}", "motomo", Qgis.MessageLevel.Warning)
        self._melding(SCHRIJVEN_MISLUKT)

    def _toon_naamvenster(self, laag: str) -> str | None:
        return vraag_naam(self, laag)

    def _toon_bevestigvenster(self, vraag: str, knop: str) -> bool:
        return bevestig(self, vraag, knop)

    # -- weergave ----------------------------------------------------------------------------------------

    def _weergave_bijwerken(self) -> None:
        ingelogd = self._ingelogd()
        for widget in (self.uitleg, self._uit):
            widget.setVisible(not ingelogd)
        for widget in (self.boom, self._knoppen, self._eigen):
            widget.setVisible(ingelogd)
        self._zet_status(self.status.text())

    def _zet_status(self, tekst: str) -> None:
        self.status.setText(tekst)
        self.status.setVisible(self._ingelogd() and bool(tekst))  # een leeg label neemt geen ruimte in

    def _gekozen_id(self) -> int | None:
        gekozen = self.boom.selectedItems()  # niet currentItem: die blijft staan als de selectie wordt opgeheven
        return gekozen[0].data(0, STIJL_ID) if gekozen else None

    def _gekozen_laag(self) -> stijlen.Laag | None:
        """De laag van de gekozen regel: de laagregel zelf of die boven de stijlregel."""
        gekozen = self.boom.selectedItems()
        if not gekozen:
            return None
        ouder = gekozen[0].parent()
        index = self.boom.indexOfTopLevelItem(gekozen[0] if ouder is None else ouder)
        return self._lagen[index] if 0 <= index < len(self._lagen) else None

    def _kies_stijl(self, stijl: stijlen.Stijl | None) -> None:
        for i, laag in enumerate(self._lagen):
            if stijl in laag.stijlen:
                self.boom.setCurrentItem(self.boom.topLevelItem(i).child(laag.stijlen.index(stijl)))

    def _lijst_status(self) -> str:
        return "" if self._lagen else GEEN_STIJLEN

    def _weergeven(self, gelezen: stijlopslag.Gelezen | None, verbinding: str | None, gebruiker: str | None) -> None:
        """Toont wat er gelezen is, met de lagen in het project erbij; None maakt de lijst leeg."""
        lagen = () if gelezen is None else self._per_laag(gelezen.stijlen)
        self._stijlen = () if gelezen is None else gelezen.stijlen
        self._schrijven = gelezen is not None and gelezen.schrijven
        self._verbinding, self._gebruiker = verbinding, gebruiker
        self._vul_boom(lagen)

    def _per_laag(self, gelezen: tuple[stijlen.Stijl, ...]) -> tuple[stijlen.Laag, ...]:
        return stijlen.per_laag(gelezen, ook=stijlopslag.lagen_in(QgsProject.instance()))

    def _project_bijwerken(self) -> None:
        """Na een wijziging van de lagen in het project. De boom alleen opnieuw als er een regel bij komt of weggaat."""
        if self._verbinding is None:  # intussen uitgelogd
            return
        lagen = self._per_laag(self._stijlen)
        if lagen == self._lagen:
            self._knoppen_bijwerken()
            return
        self._vul_boom(lagen)
        if self.status.text() in ("", GEEN_STIJLEN):  # een andere tekst gaat over het laden en blijft staan
            self._zet_status(self._lijst_status())

    def _vul_boom(self, lagen: tuple[stijlen.Laag, ...]) -> None:
        """Bouwt de boom opnieuw op; de gekozen stijl of laag blijft gekozen als die er nog is."""
        stijl_id, vorige = self._gekozen_id(), self._gekozen_laag()
        laag_gekozen = None if vorige is None or stijl_id is not None else (vorige.tabel, vorige.geometriekolom)
        self._lagen = lagen
        self.boom.clear()
        for laag in lagen:
            ouder = QTreeWidgetItem(self.boom, [laag.titel])
            ouder.setExpanded(True)
            if (laag.tabel, laag.geometriekolom) == laag_gekozen:
                self.boom.setCurrentItem(ouder)
            for stijl in laag.stijlen:
                regel = QTreeWidgetItem(ouder, [stijl.naam, VAN[stijlen.herkomst(stijl)]])
                regel.setData(0, STIJL_ID, stijl.id)
                if stijl == laag.standaard:
                    regel.setText(2, STANDAARD_TEKEN)
                    regel.setToolTip(2, STANDAARD_TIP)
                if stijl.id == stijl_id:
                    self.boom.setCurrentItem(regel)
        self._knoppen_bijwerken()
