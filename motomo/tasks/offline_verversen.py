# SPDX-License-Identifier: GPL-2.0-or-later
"""Verouderde tabellen in het GeoPackage van een offline map verversen, terwijl het project hem open heeft
(docs/METING.md, "Een tabel verversen in een open GeoPackage").

Per tabel gaat de inhoud uit de database naar een aanbouwtabel in hetzelfde bestand, en die neemt in één transactie de
plek van de oude in. Alles draait in de werkthread en raakt geen laag van QGIS aan; alleen de vraag vóór een wissel (is
er een laag in bewerking?) en het herladen erna gebeuren op de hoofdthread. Geen tekst van GDAL, QGIS of de database
komt naar buiten (zie `offline_kopie`)."""

from __future__ import annotations

import os
import threading
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from osgeo import gdal, ogr
from qgis.core import QgsProject, QgsTask
from qgis.PyQt.QtCore import pyqtBoundSignal, pyqtSignal, pyqtSlot

from ..api.catalog import DbLogin
from ..core import stijlopslag
from ..core.offline_inventaris import Brontabel
from ..core.offline_lezen import herlaad, herteken, in_bewerking, lees_kopie
from ..core.offline_project import _filter_werkt
from ..core.offline_verversen import (
    AANBOUW,
    REDEN_IN_BEWERKING,
    REDEN_NIEUW_FILTER,
    aanbouw_tabel,
    verdwenen_kolom,
)
from . import offline_kopie
from .offline_kopie import (
    MOTOMO_KOPIE,
    Gekopieerd,
    KopieFout,
    _citeer,
    _gdal_stil,
    _GdalFout,
    _Geannuleerd,
    _gekopieerd,
    _Kolom,
    _lees_tabellen_met_login,
    _niet_te_kopieren,
    _nu,
    _Tabel,
    _vroegste,
    kopieer_tabel,
    met_bron,
    open_bron,
)

TITEL = "motomo: offline map verversen"
MISLUKT = "Het verversen is mislukt. De lagen die nog niet aan de beurt waren, zijn onveranderd."
GEEN_VERBINDING = "De database is niet te bereiken of weigerde de login. Er is niets ververst."
ANDERE_LOGIN = (
    "QGIS gebruikt nog de verbinding van een ander account. Herstart QGIS en probeer het opnieuw. Er is niets ververst."
)
NIET_SCHRIJFBAAR = "Het GeoPackage van deze kopie is niet te beschrijven. Er is niets ververst."


@dataclass(frozen=True)
class Uitkomst:
    ververst: tuple[Gekopieerd, ...]
    niet_gewisseld: tuple[tuple[str, str], ...]  # (gpkg_tabel, reden)
    afgebroken: bool
    kapotte_filters: tuple[tuple[str, str], ...] = ()  # (gpkg_tabel, filter), bij `REDEN_NIEUW_FILTER`


class VerversTask(QgsTask):
    """Ververst `tabellen` in `gpkg`, een voor een; wat gewisseld is blijft, ook als een latere tabel mislukt.

    `filters` geeft per `gpkg_tabel` de filters van alle lagen op die tabel: werkt er een niet op de nieuwe inhoud, dan
    blijft de oude staan. `bijgewerkt()` is die van `OfflineKopieTask`. Is er vlak voor de wissel een
    laag op de tabel in bewerking, dan blijft de oude inhoud ook staan: opslaan zou een oude wijziging in de nieuwe
    zetten.

    `tabel_begonnen(nummer, totaal, tabel)` komt voor elke tabel, met `nummer` vanaf 1; `tabel_ververst(gpkg_tabel)` na
    elke wissel. `klaar(fout, uitkomst)` komt één keer, op de hoofdthread, nadat de lagen herladen zijn. Annuleren is
    geen fout: dan is `uitkomst.afgebroken` waar.

    De taak wacht voor en na elke wissel zonder bovengrens op de hoofdthread. Wie daar op het einde van de taak wacht,
    annuleert hem dus eerst."""

    tabel_begonnen = pyqtSignal(int, int, str)
    tabel_ververst = pyqtSignal(str)
    vraag_bewerking = pyqtSignal(str)  # alleen voor de taak zelf: (gpkg_tabel) naar `_kijk_naar_bewerking`

    def __init__(
        self,
        tabellen: Sequence[Brontabel],
        gpkg: str,
        filters: Mapping[str, Sequence[str]],
        login: DbLogin,
        service: str,
        bijgewerkt: Callable[[], Mapping[str, str | None]],
    ):
        super().__init__(TITEL)
        self._tabellen = tuple(tabellen)
        self._gpkg = gpkg
        self._filters = filters
        self._login = login
        self._service = service
        self._bijgewerkt = bijgewerkt
        self.klaar: Callable[[KopieFout | None, Uitkomst], None] | None = None
        self.fout: KopieFout | None = None
        self._ververst: list[Gekopieerd] = []
        self._niet_gewisseld: list[tuple[str, str]] = []
        self._kapotte_filters: list[tuple[str, str]] = []
        self._te_herladen: list[str] = []
        self._bezet: bool | None = None  # het antwoord op `vraag_bewerking`; None als dat er niet is
        self._hoofdthread_klaar = threading.Event()
        self._afgebroken = True  # tot `run` zelf klaar is: geannuleerd voor het begin loopt `run` niet
        self.vraag_bewerking.connect(self._kijk_naar_bewerking)
        self.tabel_ververst.connect(self._herlaad)

    # -- werkthread --------------------------------------------------------------------------------------

    def run(self) -> bool:
        tekst = None
        try:
            self._ververs()
        except _Geannuleerd:
            return False
        except KopieFout as fout:
            tekst = fout.tekst
        except Exception as fout:  # noqa: BLE001 - elke fout wordt een melding, nooit een traceback in QGIS
            _log(fout)
            tekst = MISLUKT
        self._afgebroken = False
        if tekst is not None:
            self.fout = KopieFout(tekst)  # buiten de except: zo hangt de oorspronkelijke fout er niet aan
        return tekst is None

    def _ververs(self) -> None:
        try:
            ruim_aanbouw(self._gpkg)
            # In een map die alleen-lezen is gaat het bestand wel open, maar kan SQLite geen journaal maken.
            _probeer_te_schrijven(os.path.dirname(self._gpkg))
        except (_GdalFout, OSError) as fout:
            _log(fout)
            raise KopieFout(NIET_SCHRIJFBAAR) from None
        self._stop_bij_annuleren()
        met_bron(self._open_bron, self._ververs_alles, TITEL)

    def _open_bron(self) -> gdal.Dataset:
        try:
            return open_bron(self._login, self._service, TITEL)
        except KopieFout:  # met de tekst van het maken van een map
            raise KopieFout(GEEN_VERBINDING) from None

    def _lees_tabellen(self) -> dict[str, _Tabel]:
        try:
            return _lees_tabellen_met_login(self._login, self._service)
        except (stijlopslag.Onbereikbaar, stijlopslag.AndereLogin) as fout:
            _log(fout)
            andere = isinstance(fout, stijlopslag.AndereLogin)
            raise KopieFout(ANDERE_LOGIN if andere else GEEN_VERBINDING) from None

    def _ververs_alles(self, bron: gdal.Dataset) -> None:
        bekend = self._lees_tabellen()
        self._stop_bij_annuleren()
        voor = self._vraag_bijgewerkt()
        for index, tabel in enumerate(self._tabellen):
            self.tabel_begonnen.emit(index + 1, len(self._tabellen), tabel.tabel)
            self._stop_bij_annuleren()
            reden = _niet_te_kopieren(bekend, tabel)
            if reden is None:
                reden, voor = self._ververs_tabel(bron, tabel, bekend[tabel.tabel].kenmerken(), index, voor)
            if reden is not None:
                self._niet_gewisseld.append((tabel.gpkg_tabel, reden))

    def _ververs_tabel(
        self,
        bron: gdal.Dataset,
        tabel: Brontabel,
        kolommen: Sequence[_Kolom],
        index: int,
        voor: Mapping[str, str | None],
    ) -> tuple[str | None, Mapping[str, str | None]]:
        """(reden om niet te wisselen, de tijden van na het kopiëren). Zonder wissel blijft er geen aanbouwtabel."""
        gewisseld = False
        try:
            begin = _nu()
            rijen = self._kopieer(bron, tabel, [k.naam for k in kolommen], index)
            self._stop_bij_annuleren()
            na = self._vraag_bijgewerkt()
            kapot = _kapotte_filters(self._gpkg, tabel.gpkg_tabel, self._filters.get(tabel.gpkg_tabel, ()))
            if kapot:
                self._kapotte_filters += [(tabel.gpkg_tabel, filter_) for filter_ in kapot]
                return REDEN_NIEUW_FILTER, na
            if self._is_in_bewerking(tabel.gpkg_tabel):
                return REDEN_IN_BEWERKING, na
            bijgewerkt = _vroegste(voor.get(tabel.tabel), na.get(tabel.tabel), TITEL)
            self._wissel(_gekopieerd(tabel, kolommen, rijen, bijgewerkt), begin)
            gewisseld = True
            return None, na
        finally:
            if not gewisseld:
                laat_aanbouw_los(self._gpkg, tabel.gpkg_tabel)

    def _kopieer(self, bron: gdal.Dataset, tabel: Brontabel, kolommen: list[str], index: int) -> int:
        """Schrijft de aanbouwtabel. `_Geannuleerd` als GDAL stopte omdat de gebruiker dat vroeg."""
        gestopt = False

        def voortgang(deel: float) -> bool:
            nonlocal gestopt
            self.setProgress(100 * (index + deel) / len(self._tabellen))
            gestopt = self.isCanceled()
            return not gestopt

        try:
            return kopieer_tabel(bron, tabel, kolommen, self._gpkg, aanbouw_tabel(tabel.gpkg_tabel), True, voortgang)
        except _GdalFout:
            if not gestopt:
                raise
        # Buiten de except: de traceback van de GDAL-fout hangt er anders aan en houdt `bron` open tot na het stille
        # sluiten in `met_bron`.
        raise _Geannuleerd

    def _wissel(self, kopie: Gekopieerd, gekopieerd_op: str) -> None:
        self._te_herladen.append(kopie.gpkg_tabel)  # ook na een fout: zie hieronder
        try:
            wissel(self._gpkg, kopie, gekopieerd_op)
        except _GdalFout:
            # Meldt GDAL pas bij het sluiten een fout, dan staat de nieuwe inhoud er al.
            rij = (lees_kopie(self._gpkg) or {}).get(kopie.gpkg_tabel)
            if rij is not None and rij.gekopieerd_op == gekopieerd_op:
                self._ververst.append(kopie)
            raise
        self._ververst.append(kopie)
        # Eén keer kon QGIS het bestand niet openen bij het herladen terwijl de taak de volgende tabel schreef
        # (docs/METING.md, "Een tabel verversen in een open GeoPackage", onder "Niet gemeten"). Daarom eerst herladen.
        self._laat_hoofdthread(self.tabel_ververst, kopie.gpkg_tabel)

    def _is_in_bewerking(self, gpkg_tabel: str) -> bool:
        """Vlak voor de wissel, en niet alleen voor de start: het lid kan tijdens het kopiëren gaan bewerken."""
        self._stop_bij_annuleren()
        self._bezet = None
        self._laat_hoofdthread(self.vraag_bewerking, gpkg_tabel)
        self._stop_bij_annuleren()
        if self._bezet is None:
            raise KopieFout(MISLUKT)  # de hoofdthread zette de fout al in het logboek
        return self._bezet

    def _laat_hoofdthread(self, signaal: pyqtBoundSignal, gpkg_tabel: str) -> None:
        """Geeft `signaal` en wacht tot het slot ervan op de hoofdthread klaar is, of tot annuleren: dan kan de
        hoofdthread op het einde van de taak wachten."""
        self._hoofdthread_klaar.clear()
        signaal.emit(gpkg_tabel)
        while not self._hoofdthread_klaar.wait(0.1) and not self.isCanceled():
            pass

    def _vraag_bijgewerkt(self) -> Mapping[str, str | None]:
        try:
            return self._bijgewerkt()
        except Exception:
            self._stop_bij_annuleren()  # een vraag die door het annuleren mislukt is geen fout
            raise

    def _stop_bij_annuleren(self) -> None:
        if self.isCanceled():
            raise _Geannuleerd

    # -- hoofdthread -------------------------------------------------------------------------------------

    @pyqtSlot(str)
    def _kijk_naar_bewerking(self, gpkg_tabel: str) -> None:
        try:
            self._bezet = in_bewerking(QgsProject.instance(), self._gpkg, gpkg_tabel)
        except Exception as fout:  # noqa: BLE001 - zonder antwoord wisselt de taak niet
            _log(fout)
        finally:
            self._hoofdthread_klaar.set()

    @pyqtSlot(str)
    def _herlaad(self, gpkg_tabel: str) -> None:
        if gpkg_tabel in self._te_herladen:
            self._te_herladen.remove(gpkg_tabel)
            try:
                herlaad(QgsProject.instance(), self._gpkg, gpkg_tabel)
            except Exception as fout:  # noqa: BLE001 - het bestand is goed; `klaar` moet nog komen
                _log(fout)
            finally:
                self._hoofdthread_klaar.set()

    def finished(self, _result: bool) -> None:
        for gpkg_tabel in tuple(self._te_herladen):
            self._herlaad(gpkg_tabel)
        try:
            # Na een wissel schreef de taak door aan de volgende tabel; wat toen getekend werd kan leeg zijn.
            herteken(QgsProject.instance(), self._gpkg, [kopie.gpkg_tabel for kopie in self._ververst])
        except Exception as fout:  # noqa: BLE001 - als in `_herlaad`
            _log(fout)
        if self.klaar is not None:
            uitkomst = Uitkomst(
                tuple(self._ververst), tuple(self._niet_gewisseld), self._afgebroken, tuple(self._kapotte_filters)
            )
            self.klaar(self.fout, uitkomst)


def ruim_aanbouw(gpkg: str) -> None:
    """Gooit elke tabel weg waarvan de naam op `AANBOUW` eindigt: wat een eerdere keer achterbleef."""

    def ruim(bestand: gdal.Dataset) -> None:
        namen = [bestand.GetLayer(i).GetName() for i in range(bestand.GetLayerCount())]
        for naam in namen:
            if naam.endswith(AANBOUW):
                _voer_uit(bestand, f"DROP TABLE {_citeer(naam)}")

    _bewerk(gpkg, ruim)


def _probeer_te_schrijven(map_: str) -> None:
    """`OSError` als er in `map_` geen bestand te maken is. Eén poging: `tempfile` blijft het op Windows bij een
    weigering met andere namen proberen, vrijwel eindeloos."""
    pad = os.path.join(map_, f".motomo-{uuid.uuid4().hex}.tmp")
    nummer = os.open(pad, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    try:
        os.close(nummer)
    finally:
        os.remove(pad)


def wissel(gpkg: str, kopie: Gekopieerd, gekopieerd_op: str) -> None:
    """Zet de aanbouwtabel van `kopie.gpkg_tabel` op zijn plek en werkt de rij in `motomo_kopie` bij, in één
    transactie: nooit het een zonder het ander. Bij een fout is het bestand zoals het was en staat de aanbouwtabel er
    nog, behalve als GDAL pas bij het vastleggen of sluiten een fout meldt: dan kan de nieuwe inhoud er al staan. De rij
    in `motomo_kopie` zegt welke van de twee het is (zie `VerversTask._wissel`).

    Eén poging: GDAL wacht zelf al op een bezet bestand."""
    tabel, nieuw = kopie.gpkg_tabel, aanbouw_tabel(kopie.gpkg_tabel)

    def verwissel(bestand: gdal.Dataset) -> None:
        _eis(bestand.StartTransaction())
        try:
            _voer_uit(bestand, f"DROP TABLE {_citeer(tabel)}")
            _voer_uit(bestand, f"ALTER TABLE {_citeer(nieuw)} RENAME TO {_citeer(tabel)}")
            _werk_rij_bij(bestand, kopie, gekopieerd_op)
        except BaseException:
            bestand.RollbackTransaction()
            raise
        # Na een mislukte vastlegging is er geen transactie meer om terug te draaien: sluiten is genoeg.
        _eis(bestand.CommitTransaction())

    _bewerk(gpkg, verwissel)


def laat_aanbouw_los(gpkg: str, gpkg_tabel: str) -> None:
    """Gooit de aanbouwtabel van `gpkg_tabel` weg als hij er is; lukt dat niet, dan alleen een regel in het logboek."""
    naam = aanbouw_tabel(gpkg_tabel)

    def gooi_weg(bestand: gdal.Dataset) -> None:
        if bestand.GetLayerByName(naam) is not None:
            _voer_uit(bestand, f"DROP TABLE {_citeer(naam)}")

    try:
        _bewerk(gpkg, gooi_weg)
    except _GdalFout as fout:
        _log(fout)


def _kapotte_filters(gpkg: str, tabel: str, filters: Sequence[str]) -> list[str]:
    """De filters van de lagen op `tabel` die op zijn aanbouwtabel niet werken. `_GdalFout` als dat niet na te gaan
    is."""
    filters = list(dict.fromkeys(filter_ for filter_ in filters if filter_))
    if not filters:
        return []
    nieuw = aanbouw_tabel(tabel)
    kolommen_oud, kolommen_nieuw = _kolommen(gpkg, tabel), _kolommen(gpkg, nieuw)
    try:
        return [
            filter_
            for filter_ in filters
            if verdwenen_kolom(filter_, kolommen_oud, kolommen_nieuw) or not _filter_werkt(gpkg, nieuw, filter_)
        ]
    except KopieFout:  # met de tekst van het offline project
        pass
    raise _GdalFout  # buiten de except: de traceback van de andere fout houdt het bestand vast


def _kolommen(gpkg: str, tabel: str) -> list[str]:
    namen = []
    with _gdal_stil():
        bestand = gdal.OpenEx(gpkg, gdal.OF_VECTOR, allowed_drivers=["GPKG"])
        laag = None if bestand is None else bestand.GetLayerByName(tabel)
        if laag is not None:
            velden = laag.GetLayerDefn()
            namen = [velden.GetFieldDefn(i).GetName() for i in range(velden.GetFieldCount())]
            namen += [laag.GetFIDColumn(), laag.GetGeometryColumn()]
        velden = laag = bestand = None  # laat het bestand hier los
    if not namen:
        raise _GdalFout
    return namen


def _bewerk(gpkg: str, doe: Callable[[gdal.Dataset], None]) -> None:
    """Opent het GeoPackage om te schrijven, laat `doe` erop los en sluit het; elke fout wordt een `_GdalFout`.

    `doe` houdt niets van het bestand vast. Een fout wordt hierbinnen afgehandeld: zijn traceback zou het bestand
    openhouden tot na de foutafhandelaar van GDAL."""
    gelukt = False
    with _gdal_stil():
        bestand = gdal.OpenEx(gpkg, gdal.OF_VECTOR | gdal.OF_UPDATE, allowed_drivers=["GPKG"])
        if bestand is not None:
            try:
                doe(bestand)
                gelukt = True
            except _GdalFout:
                pass
            except Exception as fout:  # noqa: BLE001 - de soort gaat naar het logboek, de aanroeper krijgt _GdalFout
                _log(fout)
        bestand = None  # sluit het bestand hier, zodat een fout daarbij ook telt
    if not gelukt:
        raise _GdalFout


def _werk_rij_bij(bestand: gdal.Dataset, kopie: Gekopieerd, gekopieerd_op: str) -> None:
    """De rij van deze brontabel en geometriekolom in `motomo_kopie`; geen rij is een fout."""
    laag = bestand.GetLayerByName(MOTOMO_KOPIE)
    if laag is None:
        raise _GdalFout
    for rij in laag:
        if (rij["brontabel"], rij["geometriekolom"] or "") == (kopie.brontabel, kopie.geometriekolom):
            rij.SetField("gekopieerd_op", gekopieerd_op)
            rij.SetField("bron_bijgewerkt", kopie.bron_bijgewerkt)
            rij.SetField("rijen", kopie.rijen)
            _eis(laag.SetFeature(rij))
            return
    raise _GdalFout


def _voer_uit(bestand: gdal.Dataset, sql: str) -> None:
    """`ExecuteSQL` geeft niets terug waaraan een fout te zien is, en `_gdal_stil` meldt die pas na afloop: te laat om
    niet vast te leggen."""
    gdal.ErrorReset()
    bestand.ExecuteSQL(sql)
    if gdal.GetLastErrorType() >= gdal.CE_Failure:
        raise _GdalFout


def _eis(code: int) -> None:
    if code != ogr.OGRERR_NONE:
        raise _GdalFout


def _log(fout: BaseException) -> None:
    offline_kopie._log(fout, TITEL)
