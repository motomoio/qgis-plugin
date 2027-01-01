# SPDX-License-Identifier: GPL-2.0-or-later
"""De brontabellen van het open project naar één GeoPackage kopiëren, als QGIS-taak.

GDAL leest elke tabel in één `SELECT` en schrijft hem weg; zo blijft ook gemengde en gebogen geometrie byte-gelijk
(docs/METING.md, "Offline kopie naar een GeoPackage"). De taak raakt het open project niet aan: de bestandsnaam,
de lagen en hun bronnen blijven zoals ze zijn. Bij een fout of annuleren blijft er geen map achter.

Een foutmelding van GDAL of QGIS over de verbinding kan het wachtwoord bevatten: die tekst gaat nergens heen, ook niet
naar stderr (`_gdal_stil`). De gebruiker krijgt een vaste tekst en het logboek alleen de soort fout."""

from __future__ import annotations

import os
import shutil
import traceback
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from types import ModuleType

from osgeo import gdal, ogr
from qgis.core import Qgis, QgsDataSourceUri, QgsMessageLog, QgsProviderConnectionException, QgsTask
from qgis.PyQt.QtCore import pyqtSignal

from ..api.catalog import DbLogin
from ..core import stijlen, stijlopslag
from ..core.offline_inventaris import REDEN_BESTAAT_NIET, REDEN_GEEN_LEESRECHT, Brontabel
from ..core.offline_kopie import Paden, vroegste, wordt_tekst

TITEL = "motomo: offline map maken"
MISLUKT = "De offline map maken is mislukt. Probeer het later opnieuw."
GEEN_VERBINDING = "De database is niet te bereiken of weigerde de login. Er is geen offline map gemaakt."
MAP_BESTAAT = "De map voor de offline kopie bestaat al. Kies een andere map of haal de oude eerst weg."
MAP_NIET_GEMAAKT = "De map voor de offline kopie kon niet worden gemaakt. Mag je daar schrijven?"

MOTOMO_KOPIE = "motomo_kopie"  # de tabel in het GeoPackage met één rij per kopie

# Vast en zonder parameters: `executeSql` kent die niet. De tabellen worden in Python opgezocht.
KOLOMMEN_SQL = " ".join(
    (
        "SELECT c.relname, a.attname, pg_catalog.format_type(a.atttypid, a.atttypmod),",
        "t.typname IN ('geometry', 'geography'),",
        "has_schema_privilege(n.oid, 'USAGE') AND has_table_privilege(c.oid, 'SELECT')",
        "FROM pg_catalog.pg_attribute a",
        "JOIN pg_catalog.pg_class c ON c.oid = a.attrelid",
        "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace",
        "JOIN pg_catalog.pg_type t ON t.oid = a.atttypid",
        f"WHERE n.nspname = '{stijlen.SCHEMA}' AND c.relkind IN ('r', 'v', 'm', 'p', 'f')",
        "AND a.attnum > 0 AND NOT a.attisdropped ORDER BY c.relname, a.attnum",
    )
)


class KopieFout(Exception):
    """Een fout met een vaste tekst voor de gebruiker, nooit de tekst van GDAL, QGIS of de database."""

    def __init__(self, tekst: str):
        super().__init__(tekst)
        self.tekst = tekst


class _Geannuleerd(Exception):
    pass


class _GdalFout(Exception):
    """GDAL meldde een fout. Zonder de melding zelf."""


@dataclass(frozen=True)
class Gekopieerd:
    brontabel: str
    geometriekolom: str  # leeg zonder geometrie
    gpkg_tabel: str
    rijen: int
    bron_bijgewerkt: str | None  # de tijd uit de catalogus; None als die onbekend is
    tekst_kolommen: tuple[str, ...]  # deze kolommen zijn in het GeoPackage tekst geworden


@dataclass(frozen=True)
class _Kolom:
    naam: str
    soort: str  # zoals `format_type` hem schrijft
    geometrie: bool


@dataclass(frozen=True)
class _Tabel:
    kolommen: tuple[_Kolom, ...]
    leesbaar: bool


def leesbaar(tabellen: Sequence[Brontabel], authcfg: str, service: str, login: DbLogin) -> dict[tuple[str, str], str]:
    """Buiten de hoofdthread: per paar (tabel, geometriekolom) dat niet te kopiëren is de reden; leeg als alles kan.

    `stijlopslag.Onbereikbaar` (zonder databasetekst) als verbinden of vragen niet lukt. `stijlopslag.AndereLogin` als
    de verbinding nog bij een ander lid hoort: QGIS deelt haar op de tekst, en die is met een `authcfg` voor elk lid
    gelijk. De leesrechten zouden dan die van het andere lid zijn. Van `login` tellen de database en de
    gebruikersnaam."""
    uri = QgsDataSourceUri()
    uri.setConnection(service, login.database, "", "", QgsDataSourceUri.SslMode.SslPrefer, authcfg)
    bekend = _lees_tabellen(uri, login.username)
    redenen = {}
    for bron in tabellen:
        tabel = bekend.get(bron.tabel)
        if tabel is None:
            reden = REDEN_BESTAAT_NIET
        elif not tabel.leesbaar:
            reden = REDEN_GEEN_LEESRECHT
        elif bron.geometriekolom and not _heeft_geometrie(tabel, bron.geometriekolom):
            reden = REDEN_BESTAAT_NIET
        else:
            continue
        redenen[(bron.tabel, bron.geometriekolom)] = reden
    return redenen


class OfflineKopieTask(QgsTask):
    """Maakt `paden.map`, kopieert elke brontabel naar `paden.part` en hernoemt dat aan het eind naar `paden.gpkg`.

    `bijgewerkt()` geeft per tabel het tijdstip waarop de bron is bijgewerkt en loopt in de werkthread, voor de eerste
    en na elke tabel. Het antwoord na een tabel is ook dat van voor de volgende; per tabel komt het vroegste van de twee
    in `motomo_kopie`. `tabel_begonnen(nummer, totaal, tabel)` komt voor elke tabel, met `nummer` vanaf 1.
    `klaar(fout, resultaat)` komt één keer, op de hoofdthread; een geannuleerde taak geeft (None, None)."""

    tabel_begonnen = pyqtSignal(int, int, str)

    def __init__(
        self,
        tabellen: Sequence[Brontabel],
        paden: Paden,
        login: DbLogin,
        service: str,
        bijgewerkt: Callable[[], Mapping[str, str | None]],
    ):
        super().__init__(TITEL)
        self._tabellen = tuple(tabellen)
        self._paden = paden
        self._login = login
        self._service = service
        self._bijgewerkt = bijgewerkt
        self.klaar: Callable[[KopieFout | None, tuple[Gekopieerd, ...] | None], None] | None = None
        self.fout: KopieFout | None = None
        self.resultaat: tuple[Gekopieerd, ...] = ()
        self._afgebroken = False

    # -- werkthread --------------------------------------------------------------------------------------

    def run(self) -> bool:
        eigen_map = False
        try:
            self._maak_map()
            eigen_map = True
            self.resultaat = self._kopieer()
            return True
        except _Geannuleerd:
            pass
        except KopieFout as fout:
            self.fout = fout
        except Exception as fout:  # noqa: BLE001 - elke fout wordt een melding, nooit een traceback in QGIS
            if not self.isCanceled():  # een afgebroken kopie is geen fout voor de gebruiker
                _log(fout)
                self.fout = KopieFout(MISLUKT)
        if eigen_map:
            ruim_map_op(self._paden.map)
        return False

    def _maak_map(self) -> None:
        tekst = None
        try:
            os.mkdir(self._paden.map)
        except FileExistsError:
            tekst = MAP_BESTAAT
        except OSError as fout:
            _log(fout)
            tekst = MAP_NIET_GEMAAKT
        if tekst:
            raise KopieFout(tekst)  # buiten de except: zo hangt de oorspronkelijke fout er niet aan

    def _kopieer(self) -> tuple[Gekopieerd, ...]:
        # GDAL eerst: lukt verbinden niet, dan probeert QGIS het niet ook nog. Die zou om een login vragen en de
        # melding van de server in het logboek zetten.
        bron = self._open_bron()
        try:
            return self._kopieer_alles(bron)
        except Exception as fout:
            # De traceback houdt `bron` anders open tot na het stille sluiten hieronder.
            traceback.clear_frames(fout.__traceback__)
            raise
        finally:
            try:
                with _gdal_stil():
                    bron = None  # sluit de verbinding
            except _GdalFout as fout:
                _log(fout)  # alles is dan al gelezen: geen reden om de kopie te laten mislukken

    def _kopieer_alles(self, bron: gdal.Dataset) -> tuple[Gekopieerd, ...]:
        login = self._login
        uri = QgsDataSourceUri()
        uri.setConnection(
            self._service, login.database, login.username, login.password, QgsDataSourceUri.SslMode.SslPrefer
        )
        bekend = _lees_tabellen(uri, login.username)
        gekopieerd, regels = [], []
        self._stop_bij_annuleren()
        voor = self._bijgewerkt()
        for index, tabel in enumerate(self._tabellen):
            self.tabel_begonnen.emit(index + 1, len(self._tabellen), tabel.tabel)
            self._stop_bij_annuleren()
            begin = datetime.now(timezone.utc)
            kolommen = [k for k in bekend[tabel.tabel].kolommen if not k.geometrie]
            rijen = self._kopieer_tabel(bron, tabel, [k.naam for k in kolommen], index)
            self._stop_bij_annuleren()
            na = self._bijgewerkt()
            kopie = Gekopieerd(
                tabel.tabel,
                tabel.geometriekolom,
                tabel.gpkg_tabel,
                rijen,
                _vroegste(voor.get(tabel.tabel), na.get(tabel.tabel)),
                tuple(k.naam for k in kolommen if wordt_tekst(k.soort)),
            )
            gekopieerd.append(kopie)
            regels.append((kopie, begin.strftime("%Y-%m-%dT%H:%M:%SZ")))
            voor = na
        _schrijf_motomo_kopie(self._paden.part, regels)
        self._stop_bij_annuleren()
        os.rename(self._paden.part, self._paden.gpkg)
        return tuple(gekopieerd)

    def _open_bron(self) -> gdal.Dataset:
        delen = {
            "service": self._service,
            "dbname": self._login.database,
            "user": self._login.username,
            "password": self._login.password,
        }
        tekst = " ".join(f"{sleutel}={_libpq(waarde)}" for sleutel, waarde in delen.items())
        bron = None
        try:
            with _gdal_stil():
                bron = gdal.OpenEx(f"PG:{tekst}", gdal.OF_VECTOR)
        except _GdalFout as fout:
            _log(fout)
        if bron is None:
            raise KopieFout(GEEN_VERBINDING)
        return bron

    def _kopieer_tabel(self, bron: gdal.Dataset, tabel: Brontabel, kolommen: list[str], index: int) -> int:
        """Schrijft de tabel in het GeoPackage in aanbouw en geeft het aantal rijen."""
        velden = kolommen + ([tabel.geometriekolom] if tabel.geometriekolom else [])
        herkomst = f"{_citeer(stijlen.SCHEMA)}.{_citeer(tabel.tabel)}"
        opties = ["-f", "GPKG", "-nln", tabel.gpkg_tabel]
        opties += ["-sql", " ".join(("SELECT", ", ".join(_citeer(v) for v in velden), "FROM", herkomst))]
        if index:
            opties.append("-update")

        def voortgang(deel: float, _tekst: str, _data: object) -> int:
            self.setProgress(100 * (index + deel) / len(self._tabellen))
            return 0 if self.isCanceled() else 1

        with _gdal_stil():
            doel = gdal.VectorTranslate(self._paden.part, bron, options=opties, callback=voortgang)
            if doel is None:
                raise _GdalFout
            rijen = doel.GetLayerByName(tabel.gpkg_tabel).GetFeatureCount()
            doel = None  # sluit het bestand hier, zodat een fout daarbij ook telt
        return rijen

    def _stop_bij_annuleren(self) -> None:
        if self.isCanceled():
            raise _Geannuleerd

    # -- hoofdthread -------------------------------------------------------------------------------------

    def cancel(self) -> None:
        self._afgebroken = True
        super().cancel()

    def finished(self, result: bool) -> None:
        if result and self._afgebroken:
            # Geannuleerd nadat `run` klaar was: QGIS noemt de taak dan gelukt en `run` ruimde niets op.
            ruim_map_op(self._paden.map)
            result = False
        if self.klaar is not None:
            self.klaar(self.fout, self.resultaat if result else None)


def ruim_map_op(pad: str) -> None:
    """Haalt een zelf gemaakte offline map weg; lukt dat niet, dan staat alleen de soort fout in het logboek."""
    try:
        shutil.rmtree(pad)
    except OSError as fout:
        _log(fout)


@contextmanager
def _gdal_stil() -> Iterator[None]:
    """Geen enkele melding van GDAL komt naar buiten, en elke fout wordt een `_GdalFout`. Ook een fout waarbij de
    aanroep zelf wel iets teruggeeft: anders telt een half gelezen tabel als gelukt."""
    fouten = []

    def ontvang(klasse: int, _nummer: int, _tekst: str) -> None:
        if klasse >= gdal.CE_Failure:
            fouten.append(klasse)

    gdal.PushErrorHandler(ontvang)
    try:
        with _zonder_uitzonderingen(gdal), _zonder_uitzonderingen(ogr):
            yield
    finally:
        gdal.PopErrorHandler()
    if fouten:
        raise _GdalFout


@contextmanager
def _zonder_uitzonderingen(module: ModuleType) -> Iterator[None]:
    """GDAL geeft fouten hier alleen aan de foutafhandelaar. Met `ExceptionMgr` geldt dat alleen in deze thread; GDAL
    ouder dan 3.7 heeft die niet, en dan gaat de algemene instelling even uit en daarna terug."""
    if hasattr(module, "ExceptionMgr"):
        with module.ExceptionMgr(useExceptions=False):
            yield
        return
    aan = module.GetUseExceptions()
    if aan:
        module.DontUseExceptions()
    try:
        yield
    finally:
        if aan:
            module.UseExceptions()


def _schrijf_motomo_kopie(pad: str, regels: Sequence[tuple[Gekopieerd, str]]) -> None:
    """De tabel `motomo_kopie`: per kopie de bron, het moment en het aantal rijen. Met GDAL: de schrijver van QGIS zet
    `.gpkg` achter een bestandsnaam die daar niet op eindigt en vindt het bestand in aanbouw dan niet."""
    with _gdal_stil():
        doel = gdal.OpenEx(pad, gdal.OF_VECTOR | gdal.OF_UPDATE)
        if doel is None:
            raise _GdalFout
        laag = doel.CreateLayer(MOTOMO_KOPIE, None, ogr.wkbNone)
        for naam in ("brontabel", "geometriekolom", "gekopieerd_op", "bron_bijgewerkt"):
            laag.CreateField(ogr.FieldDefn(naam, ogr.OFTString))
        laag.CreateField(ogr.FieldDefn("rijen", ogr.OFTInteger64))
        for kopie, gekopieerd_op in regels:
            rij = ogr.Feature(laag.GetLayerDefn())
            rij["brontabel"] = kopie.brontabel
            rij["geometriekolom"] = kopie.geometriekolom
            rij["gekopieerd_op"] = gekopieerd_op
            rij["bron_bijgewerkt"] = kopie.bron_bijgewerkt
            rij["rijen"] = kopie.rijen
            laag.CreateFeature(rij)
        rij = laag = doel = None  # sluit het bestand hier, zodat een fout daarbij ook telt


def _lees_tabellen(uri: QgsDataSourceUri, gebruiker: str) -> dict[str, _Tabel]:
    """Buiten de hoofdthread: de tabellen in `motomo_data` met hun kolommen en of `gebruiker` ze mag lezen.
    `Onbereikbaar` als dat niet lukt, `AndereLogin` als de verbinding niet als `gebruiker` draait."""
    _provider, db = stijlopslag._verbind_als(uri.uri(False), gebruiker)
    try:
        rijen = db.executeSql(KOLOMMEN_SQL)
    except QgsProviderConnectionException:
        raise stijlopslag.Onbereikbaar(stijlopslag.ONBEREIKBAAR) from None  # de databasefout kan de login noemen
    kolommen: dict[str, list[_Kolom]] = {}
    rechten = {}
    for tabel, naam, soort, geometrie, mag in rijen:
        kolommen.setdefault(str(tabel), []).append(_Kolom(str(naam), str(soort), geometrie is True))
        rechten[str(tabel)] = mag is True
    return {tabel: _Tabel(tuple(k), rechten[tabel]) for tabel, k in kolommen.items()}


def _heeft_geometrie(tabel: _Tabel, kolom: str) -> bool:
    return any(k.geometrie and k.naam == kolom for k in tabel.kolommen)


def _vroegste(voor: str | None, na: str | None) -> str | None:
    """Als `vroegste`; een tijdstip dat niet te lezen is telt als onbekend en breekt de kopie niet af."""
    try:
        return vroegste(voor, na)
    except (TypeError, ValueError) as fout:
        _log(fout)
        return None


def _citeer(naam: str) -> str:
    """Een naam als SQL-identifier."""
    return '"' + naam.replace('"', '""') + '"'


def _libpq(waarde: str) -> str:
    """Een waarde in een verbindingsregel van libpq."""
    return "'" + waarde.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _log(fout: BaseException) -> None:
    QgsMessageLog.logMessage(f"{TITEL}: {type(fout).__name__}", "motomo", Qgis.MessageLevel.Warning)
