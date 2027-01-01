# SPDX-License-Identifier: GPL-2.0-or-later
"""Een tabel in het GeoPackage van een offline map vervangen door zijn aanbouwtabel, terwijl het project hem open heeft
(docs/METING.md, "Een tabel verversen in een open GeoPackage").

Alles hier draait in de werkthread, opent en sluit het bestand zelf en geeft geen tekst van GDAL door."""

from __future__ import annotations

from collections.abc import Callable

from osgeo import gdal, ogr

from ..core.offline_verversen import AANBOUW, aanbouw_tabel
from .offline_kopie import MOTOMO_KOPIE, Gekopieerd, _citeer, _gdal_stil, _GdalFout, _log


def ruim_aanbouw(gpkg: str) -> None:
    """Gooit elke tabel weg waarvan de naam op `AANBOUW` eindigt: wat een eerdere keer achterbleef."""

    def ruim(bestand: gdal.Dataset) -> None:
        namen = [bestand.GetLayer(i).GetName() for i in range(bestand.GetLayerCount())]
        for naam in namen:
            if naam.endswith(AANBOUW):
                _voer_uit(bestand, f"DROP TABLE {_citeer(naam)}")

    _bewerk(gpkg, ruim)


def wissel(gpkg: str, kopie: Gekopieerd, gekopieerd_op: str) -> None:
    """Zet de aanbouwtabel van `kopie.gpkg_tabel` op zijn plek en werkt de rij in `motomo_kopie` bij, in één
    transactie: bij een fout blijft het bestand zoals het was en staat de aanbouwtabel er nog.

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
