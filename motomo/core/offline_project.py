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
from . import layers
from .offline_inventaris import REDEN_FILTER, REDEN_LATER_TOEGEVOEGD, Inventaris, NietMee, _motomo_bron
from .offline_kopie import OFFLINE_ACHTERVOEGSEL, Paden

GROEP_OVER = "Over deze kopie"
LAAG_OVER = "Gekopieerde tabellen"
MISLUKT = "Het offline project kon niet worden geschreven."

EIGENSCHAP = ("motomo", "offline")
# Op de laag met de tabel `motomo_kopie`, met de waarde "1": de gebruiker kan de laag en de groep hernoemen.
KOPIE_PROPERTY = "motomo/kopie"
TIJDELIJK = "open-project.tijdelijk.qgz"
# De groepen projecteigenschappen waarin `QgsProject.write()` zelf sleutels zet, met de instellingen van dat moment.
OPSLAGGROEPEN = ("Digitizing", "Gui", "Measurement", "PAL", "PositionPrecision")


def schrijf_offline_project(
    project: QgsProject, paden: Paden, gekopieerd: Sequence[Gekopieerd], inventaris: Inventaris
) -> tuple[NietMee, ...]:
    """Schrijft `paden.qgz` naast het gevulde GeoPackage en geeft de motomo-lagen die er alsnog niet in staan, naast
    die in `inventaris.niet_mee`: hun filter werkt offline niet, of ze kwamen er tijdens het kopiëren bij.

    `KopieFout` als het niet lukt; `paden.map` opruimen is dan aan de aanroeper."""
    tijdelijk = os.path.join(paden.map, TIJDELIJK)
    offline = QgsProject()
    try:
        with _onveranderd(project):
            geschreven = project.write(tijdelijk)
        if not geschreven or not offline.read(tijdelijk, Qgis.ProjectReadFlag.DontResolveLayers):
            raise KopieFout(MISLUKT)
        niet_mee = _zet_om(project, offline, paden, gekopieerd, inventaris)
        if not offline.write(paden.qgz):
            raise KopieFout(MISLUKT)
        return niet_mee
    finally:
        offline.clear()  # laat het GeoPackage los
        if os.path.exists(tijdelijk):
            os.remove(tijdelijk)


@contextmanager
def _onveranderd(project: QgsProject) -> Iterator[None]:
    """Zet na een `write()` naar een ander bestand de bestandsnaam, de gewijzigd-vlag en de eigenschappen terug: wat er
    bij kwam gaat weg, wat een andere waarde kreeg krijgt de oude."""
    bestand, gewijzigd = project.fileName(), project.isDirty()
    voor = {(groep, sleutel): _lees(project, groep, sleutel) for groep, sleutel in _sleutels(project)}
    try:
        yield
    finally:
        for groep, sleutel in _sleutels(project) - voor.keys():
            project.removeEntry(groep, sleutel)
        for (groep, sleutel), waarde in voor.items():
            _herstel(project, groep, sleutel, waarde)
        project.setFileName(bestand)
        project.setDirty(gewijzigd)  # als laatste: de regels hierboven zetten hem aan


def _sleutels(project: QgsProject) -> set[tuple[str, str]]:
    def onder(groep: str, pad: str) -> Iterator[tuple[str, str]]:
        for sleutel in project.entryList(groep, pad):
            yield groep, f"{pad}/{sleutel}"
        for sub in project.subkeyList(groep, pad):
            yield from onder(groep, f"{pad}/{sub}")

    return {paar for groep in OPSLAGGROEPEN for paar in onder(groep, "")}


def _lees(project: QgsProject, groep: str, sleutel: str) -> tuple[tuple[object, bool], ...]:
    """De eigenschap zoals elke lezer van `QgsProject` hem geeft; QGIS vertelt niet welke soort waarde het is."""
    lezers = (
        project.readBoolEntry,
        project.readNumEntry,
        project.readDoubleEntry,
        project.readEntry,
        project.readListEntry,
    )
    return tuple(lees(groep, sleutel) for lees in lezers)


def _herstel(project: QgsProject, groep: str, sleutel: str, waarde: tuple[tuple[object, bool], ...]) -> None:
    """Zet de eigenschap terug als de soort waarbij elke lezer weer hetzelfde geeft als ervoor."""
    schrijvers = (
        project.writeEntryBool,
        project.writeEntry,
        project.writeEntryDouble,
        project.writeEntry,
        project.writeEntry,
    )
    for schrijf, (oud, _gelukt) in zip(schrijvers, waarde):
        if _lees(project, groep, sleutel) == waarde:
            return
        project.removeEntry(groep, sleutel)  # QGIS slaat het schrijven anders over als `0` op `False` volgt
        schrijf(groep, sleutel, oud)


def _zet_om(
    project: QgsProject, offline: QgsProject, paden: Paden, gekopieerd: Sequence[Gekopieerd], inventaris: Inventaris
) -> tuple[NietMee, ...]:
    niet_mee = []
    aanwezig = {kopie.gpkg_tabel for kopie in gekopieerd}
    for bron in inventaris.mee:
        if bron.gpkg_tabel not in aanwezig:
            raise KopieFout(MISLUKT)
        for laag_id in bron.laag_ids:
            laag = offline.mapLayer(laag_id)
            if laag is None:  # tijdens het kopiëren uit het open project gehaald
                continue
            if not _zet_op_kopie(laag, project.mapLayer(laag_id).wkbType(), paden.gpkg, bron.gpkg_tabel):
                niet_mee.append(NietMee(laag_id, laag.name(), REDEN_FILTER))
                continue
            # Met de hand verplaatste labels: `DontResolveLayers` koppelt die niet.
            laag.loadAuxiliaryLayer(offline.auxiliaryStorage())
    bekend = {laag.laag_id for laag in (*inventaris.niet_mee, *niet_mee)}
    for laag_id, laag in offline.mapLayers().items():
        if laag_id not in bekend and _motomo_bron(laag) is not None:  # staat nog op de database
            niet_mee.append(NietMee(laag_id, laag.name(), REDEN_LATER_TOEGEVOEGD))
    weg = {laag.laag_id for laag in (*inventaris.niet_mee, *niet_mee)}
    offline.removeMapLayers([laag_id for laag_id in offline.mapLayers() if laag_id in weg])

    over = QgsVectorLayer(f"{paden.gpkg}|layername={MOTOMO_KOPIE}", LAAG_OVER, "ogr")
    if not over.isValid():
        raise KopieFout(MISLUKT)
    over.setReadOnly(True)
    over.setCustomProperty(KOPIE_PROPERTY, "1")
    offline.addMapLayer(over, False)
    offline.layerTreeRoot().insertGroup(0, GROEP_OVER).addLayer(over)

    titel = offline.title() or os.path.splitext(os.path.basename(paden.qgz))[0]
    offline.setTitle(titel + OFFLINE_ACHTERVOEGSEL)
    met_laag = {laag.customProperty(layers.PROJECT_PROPERTY) for laag in offline.mapLayers().values()}
    projecten = [{"id": pid, "naam": naam} for pid, naam in inventaris.projecten if pid in met_laag]
    offline.writeEntry(*EIGENSCHAP, json.dumps({"projecten": projecten}, ensure_ascii=False))
    offline.writeEntryBool("Paths", "/Absolute", False)
    return tuple(niet_mee)


def _zet_op_kopie(laag: QgsVectorLayer, soort: Qgis.WkbType, gpkg: str, tabel: str) -> bool:
    """Zet de bron op de tabel in het GeoPackage; laag-id, stijl, eigenschappen en filter blijven. False als het
    filter daar niet werkt of als QGIS het anders terugleest; de laag kan er dan niet in blijven.

    Het filter gaat in één keer mee in de bron. `setSubsetString` erna geeft dezelfde bron, maar opent het bestand
    opnieuw terwijl andere lagen het open hebben; gemeten in 3.44 en 4.4: de volgende lagen kunnen het dan soms niet
    lezen ("unable to open database file")."""
    uri = QgsDataSourceUri(laag.source())
    bron = f"{gpkg}|layername={tabel}"
    if uri.geometryColumn():
        bron += f"|geometrytype={_ogr_soort(soort)}"
    if uri.sql():
        if not _filter_werkt(gpkg, tabel, uri.sql()):
            return False
        bron += f"|subset={uri.sql()}"  # altijd als laatste
    laag.setDataSource(bron, laag.name(), "ogr", QgsDataProvider.ProviderOptions(), False)
    if not laag.isValid():
        raise KopieFout(MISLUKT)
    if laag.subsetString() != uri.sql():  # QGIS haalt bijvoorbeeld `|layerid=0` uit een tekst in het filter
        return False
    laag.setReadOnly(True)
    return True


def _filter_werkt(gpkg: str, tabel: str, filter_: str) -> bool:
    """QGIS neemt ook een filter aan dat SQLite niet kent (`ILIKE`, `~`, `::text`); de laag is dan geldig
    en stil leeg. Eén rij lezen met GDAL laat de fout wel zien. `KopieFout` als de tabel ook zonder filter niet te
    lezen is."""
    laag = None
    try:
        with _gdal_stil():
            bestand = gdal.OpenEx(gpkg, gdal.OF_VECTOR)
            laag = None if bestand is None else bestand.GetLayerByName(tabel)
            if laag is not None:
                laag.GetNextFeature()
    except _GdalFout:
        laag = None
    if laag is None:
        raise KopieFout(MISLUKT)
    try:
        with _gdal_stil():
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
