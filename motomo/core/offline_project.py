# SPDX-License-Identifier: GPL-2.0-or-later
"""Het offline project naast het GeoPackage: de stand van het open project, ook wat nog niet is opgeslagen, met elke
motomo-laag op de kopie. Op de hoofdthread.

Het open project gaat via een tijdelijk bestand naar een tweede `QgsProject`, zonder verbinding met de database
(`DontResolveLayers`). Het open project houdt zijn bestandsnaam, gewijzigd-vlag, eigenschappen en lagen. Alleen de
opslagstempel verandert (`lastSaveDateTime`, `lastSaveVersion`, `saveUser`, `saveUserFullName`): `write()` zet die en
QGIS heeft er geen setter voor."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator, Sequence
from contextlib import contextmanager

from osgeo import gdal
from qgis.core import (
    Qgis,
    QgsDataProvider,
    QgsDataSourceUri,
    QgsProject,
    QgsVectorLayer,
    QgsWkbTypes,
)

from ..tasks.offline_kopie import MOTOMO_KOPIE, Gekopieerd, KopieFout, _gdal_stil, _GdalFout
from .offline_inventaris import Inventaris
from .offline_kopie import OFFLINE_ACHTERVOEGSEL, Paden

GROEP_OVER = "Over deze kopie"
LAAG_OVER = "Gekopieerde tabellen"
MISLUKT = "Het offline project kon niet worden geschreven."
FILTER_WERKT_NIET = "Het filter van de laag '{laag}' werkt niet in een offline kopie. Pas het aan en probeer opnieuw."

EIGENSCHAP = ("motomo", "offline")
TIJDELIJK = "open-project.tijdelijk.qgz"
# De groepen projecteigenschappen waarin `QgsProject.write()` zelf sleutels zet, als het project die nog niet heeft.
OPSLAGGROEPEN = ("Digitizing", "Gui", "Measurement", "PAL", "PositionPrecision")


def schrijf_offline_project(
    project: QgsProject, paden: Paden, gekopieerd: Sequence[Gekopieerd], inventaris: Inventaris
) -> None:
    """Schrijft `paden.qgz` naast het gevulde GeoPackage. `KopieFout` als dat niet lukt; `paden.map` opruimen is dan
    aan de aanroeper."""
    tijdelijk = os.path.join(paden.map, TIJDELIJK)
    offline = QgsProject()
    try:
        with _onveranderd(project):
            geschreven = project.write(tijdelijk)
        if not geschreven or not offline.read(tijdelijk, Qgis.ProjectReadFlag.DontResolveLayers):
            raise KopieFout(MISLUKT)
        _zet_om(project, offline, paden, gekopieerd, inventaris)
        if not offline.write(paden.qgz):
            raise KopieFout(MISLUKT)
    finally:
        offline.clear()  # laat het GeoPackage los
        if os.path.exists(tijdelijk):
            os.remove(tijdelijk)


@contextmanager
def _onveranderd(project: QgsProject) -> Iterator[None]:
    """Zet na een `write()` naar een ander bestand de bestandsnaam, de gewijzigd-vlag en de eigenschappen terug."""
    bestand, gewijzigd, sleutels = project.fileName(), project.isDirty(), _sleutels(project)
    try:
        yield
    finally:
        for groep, sleutel in _sleutels(project) - sleutels:
            project.removeEntry(groep, sleutel)
        project.setFileName(bestand)
        project.setDirty(gewijzigd)  # als laatste: de regels hierboven zetten hem aan


def _sleutels(project: QgsProject) -> set[tuple[str, str]]:
    def onder(groep: str, pad: str) -> Iterator[tuple[str, str]]:
        for sleutel in project.entryList(groep, pad):
            yield groep, f"{pad}/{sleutel}"
        for sub in project.subkeyList(groep, pad):
            yield from onder(groep, f"{pad}/{sub}")

    return {paar for groep in OPSLAGGROEPEN for paar in onder(groep, "")}


def _zet_om(
    project: QgsProject, offline: QgsProject, paden: Paden, gekopieerd: Sequence[Gekopieerd], inventaris: Inventaris
) -> None:
    aanwezig = {kopie.gpkg_tabel for kopie in gekopieerd}
    for bron in inventaris.mee:
        if bron.gpkg_tabel not in aanwezig:
            raise KopieFout(MISLUKT)
        for laag_id in bron.laag_ids:
            laag = offline.mapLayer(laag_id)
            if laag is not None:  # tijdens het kopiëren uit het open project gehaald
                _zet_op_kopie(laag, project.mapLayer(laag_id).wkbType(), paden.gpkg, bron.gpkg_tabel)
                # Met de hand verplaatste labels: `DontResolveLayers` koppelt die niet.
                laag.loadAuxiliaryLayer(offline.auxiliaryStorage())
    offline.removeMapLayers([laag.laag_id for laag in inventaris.niet_mee if offline.mapLayer(laag.laag_id)])

    over = QgsVectorLayer(f"{paden.gpkg}|layername={MOTOMO_KOPIE}", LAAG_OVER, "ogr")
    if not over.isValid():
        raise KopieFout(MISLUKT)
    over.setReadOnly(True)
    offline.addMapLayer(over, False)
    offline.layerTreeRoot().insertGroup(0, GROEP_OVER).addLayer(over)

    titel = offline.title() or os.path.splitext(os.path.basename(paden.qgz))[0]
    offline.setTitle(titel + OFFLINE_ACHTERVOEGSEL)
    projecten = [{"id": pid, "naam": naam} for pid, naam in inventaris.projecten]
    offline.writeEntry(*EIGENSCHAP, json.dumps({"projecten": projecten}, ensure_ascii=False))
    offline.writeEntryBool("Paths", "/Absolute", False)


def _zet_op_kopie(laag: QgsVectorLayer, soort: Qgis.WkbType, gpkg: str, tabel: str) -> None:
    """Zet de bron op de tabel in het GeoPackage; laag-id, stijl, eigenschappen en filter blijven.

    Het filter gaat in één keer mee in de bron. `setSubsetString` erna geeft dezelfde bron, maar opent het bestand
    opnieuw terwijl andere lagen het open hebben; gemeten in 3.44 en 4.4: de volgende lagen kunnen het dan soms niet
    lezen ("unable to open database file")."""
    uri = QgsDataSourceUri(laag.source())
    bron = f"{gpkg}|layername={tabel}"
    if uri.geometryColumn():
        bron += f"|geometrytype={_ogr_soort(soort)}"
    if uri.sql():
        if not _filter_werkt(gpkg, tabel, uri.sql()):
            raise KopieFout(FILTER_WERKT_NIET.format(laag=laag.name()))
        bron += f"|subset={uri.sql()}"  # altijd als laatste
    laag.setDataSource(bron, laag.name(), "ogr", QgsDataProvider.ProviderOptions(), False)
    if not laag.isValid() or laag.subsetString() != uri.sql():
        raise KopieFout(MISLUKT)
    laag.setReadOnly(True)


def _filter_werkt(gpkg: str, tabel: str, filter_: str) -> bool:
    """QGIS neemt ook een filter aan dat SQLite niet kent (`ILIKE`, `~`, `::text`); de laag is dan geldig
    en stil leeg. Eén rij lezen met GDAL laat de fout wel zien."""
    try:
        with _gdal_stil():
            bestand = gdal.OpenEx(gpkg, gdal.OF_VECTOR)
            laag = bestand.GetLayerByName(tabel)
            laag.SetAttributeFilter(filter_)
            laag.GetNextFeature()
            laag = bestand = None  # laat het bestand los
    except _GdalFout:
        return False
    return True


def _ogr_soort(soort: Qgis.WkbType) -> str:
    """De naam die QGIS in `geometrytype=` begrijpt. Een onbekende naam telt stil als geen soort, en dan toont de laag
    elke rij: `PolygonZ` moet `Polygon25D` zijn, `CurvePolygonZ` juist niet, en een soort met M heeft geen naam. De
    laag toont dan geen M-waarden; het bestand houdt ze."""
    plat = QgsWkbTypes.flatType(soort)
    naam = QgsWkbTypes.displayString(plat)
    if not QgsWkbTypes.hasZ(soort):
        return naam
    return naam + ("Z" if QgsWkbTypes.isCurvedType(plat) else "25D")
