# SPDX-License-Identifier: GPL-2.0-or-later
"""Een offline project herkennen en teruglezen wat de kopie over zichzelf weet: per laag de rij uit `motomo_kopie`.

Het lezen verandert niets aan het project, zijn lagen en het GeoPackage; `herlaad` herlaadt alleen lagen. De stand van
een laag komt uit `motomo_kopie`, nooit uit eigenschappen op de laag of uit een laagnaam."""

from __future__ import annotations

import json
import os
from collections.abc import Collection, Iterator

from osgeo import gdal
from qgis.core import QgsMapLayer, QgsProject, QgsProviderRegistry

from ..tasks.offline_kopie import MOTOMO_KOPIE, _gdal_stil, _GdalFout
from . import layers
from .offline_inventaris import _lagen
from .offline_kopie import gpkg_tabel
from .offline_project import EIGENSCHAP, KOPIE_PROPERTY
from .offline_stand import Kopie, OfflineLaag
from .offline_verversen import Kandidaat

KOLOMMEN = ("brontabel", "geometriekolom", "gekopieerd_op", "bron_bijgewerkt", "rijen")


def offline_projecten(project: QgsProject) -> tuple[tuple[str, str], ...] | None:
    """(id, naam) van de motomo-projecten in deze offline kopie; None als het geen offline kopie is. Een eigenschap die
    niet te lezen is geeft een lege tuple: het blijft een offline kopie. Een naam die ontbreekt is leeg."""
    waarde, _gevonden = project.readEntry(*EIGENSCHAP)
    if not waarde:
        return None
    try:
        inhoud = json.loads(waarde)
    except ValueError:
        return ()
    projecten = inhoud.get("projecten") if isinstance(inhoud, dict) else None
    if not isinstance(projecten, list):
        return ()
    return tuple(
        (p["id"], str(p.get("naam") or ""))
        for p in projecten
        if isinstance(p, dict) and isinstance(p.get("id"), str) and p["id"]
    )


def is_offline(project: QgsProject) -> bool:
    return offline_projecten(project) is not None


def offline_lagen(project: QgsProject) -> tuple[OfflineLaag, ...]:
    """Op de hoofdthread: de motomo-lagen op een GeoPackage, in de volgorde van de lagenboom. `kopie` is None als het
    bestand of de rij er niet (meer) is."""
    return tuple(OfflineLaag(laag.id(), laag.name(), kopie) for laag, _gpkg, kopie in _offline(project))


def kandidaten(project: QgsProject) -> tuple[Kandidaat, ...]:
    """Op de hoofdthread: de lagen van `offline_lagen` met wat `verversplan` ervan wil weten. `gpkg` is genormaliseerd,
    zodat alle lagen van één bestand dezelfde tekst hebben."""
    return tuple(
        Kandidaat(
            laag_id=laag.id(),
            naam=laag.name(),
            project_id=str(laag.customProperty(layers.PROJECT_PROPERTY)),
            sleutel=str(laag.customProperty(layers.KEY_PROPERTY) or ""),
            gpkg=_zelfde_pad(gpkg),
            filter=laag.subsetString(),
            kopie=kopie,
            in_bewerking=laag.isEditable(),
        )
        for laag, gpkg, kopie in _offline(project)
    )


def herlaad(project: QgsProject, gpkg: str, gpkg_tabel: str) -> None:
    """Op de hoofdthread, direct na de wissel van `gpkg_tabel`: herlaadt elke `ogr`-laag op die tabel en op
    `motomo_kopie`, ook een die niet van motomo is. `reload()` is de enige manier die aantal, kolommen en uitsnede
    alle drie bijwerkt (docs/METING.md, "Een tabel verversen in een open GeoPackage")."""
    for laag in lagen_op(project, gpkg, (gpkg_tabel, MOTOMO_KOPIE)):
        laag.reload()
        laag.triggerRepaint()


def herteken(project: QgsProject, gpkg: str, gpkg_tabellen: Collection[str]) -> None:
    """Op de hoofdthread: tekent de lagen op deze tabellen opnieuw, zonder ze te herladen."""
    for laag in lagen_op(project, gpkg, gpkg_tabellen):
        laag.triggerRepaint()


def in_bewerking(project: QgsProject, gpkg: str, gpkg_tabel: str) -> bool:
    """Op de hoofdthread: staat er een laag op deze tabel in bewerking, ook een die niet van motomo is? Opslaan zou
    dan een oude wijziging in de nieuwe inhoud zetten (docs/METING.md, "Een tabel verversen in een open
    GeoPackage")."""
    return any(laag.isEditable() for laag in lagen_op(project, gpkg, (gpkg_tabel,)))


def kopie_bestand(project: QgsProject) -> str | None:
    """Het GeoPackage van de kopie, geschreven als `Kandidaat.gpkg`: dat van de laag op `motomo_kopie` die bij het
    maken in het project kwam. None als die laag weg is."""
    for laag in project.mapLayers().values():
        if laag.customProperty(KOPIE_PROPERTY) and laag.providerType() == "ogr":
            return _zelfde_pad(_bron(laag)[0])
    return None


def gebruikt(project: QgsProject, gpkg: str) -> bool:
    """Staat er een laag op dit GeoPackage in het project? Leest het bestand niet."""
    bestand = _zelfde_pad(gpkg)
    lagen = project.mapLayers().values()
    return any(laag.providerType() == "ogr" and _zelfde_pad(_bron(laag)[0]) == bestand for laag in lagen)


def lagen_op(project: QgsProject, gpkg: str, gpkg_tabellen: Collection[str]) -> Iterator[QgsMapLayer]:
    """Elke geldige `ogr`-laag op een van deze tabellen in `gpkg`, ook een die niet van motomo is."""
    bestand = _zelfde_pad(gpkg)
    for laag in project.mapLayers().values():
        if laag.providerType() != "ogr" or not laag.isValid():
            continue
        pad, tabel = _bron(laag)
        if _zelfde_pad(pad) == bestand and tabel in gpkg_tabellen:
            yield laag


def _offline(project: QgsProject) -> Iterator[tuple[QgsMapLayer, str, Kopie | None]]:
    """(laag, pad, rij uit `motomo_kopie`) van de motomo-lagen op een GeoPackage; elk bestand wordt één keer
    gelezen."""
    gelezen: dict[str, dict[str, Kopie] | None] = {}
    for laag in _lagen(project):
        if not laag.customProperty(layers.PROJECT_PROPERTY) or laag.providerType() != "ogr":
            continue
        gpkg, tabel = _bron(laag)
        if gpkg not in gelezen:
            gelezen[gpkg] = lees_kopie(gpkg)
        yield laag, gpkg, (gelezen[gpkg] or {}).get(tabel)


def _zelfde_pad(pad: str) -> str:
    """Eén schrijfwijze per bestand, om paden als tekst te vergelijken."""
    return os.path.normcase(os.path.abspath(pad))


def lees_kopie(gpkg: str) -> dict[str, Kopie] | None:
    """`motomo_kopie` per tabel in het GeoPackage; None als het bestand of de tabel niet (helemaal) te lezen is."""
    try:
        with _gdal_stil():
            return _lees_rijen(gpkg)
    except _GdalFout:
        return None


def _bron(laag: QgsMapLayer) -> tuple[str, str]:
    """(pad, tabel) van een laag op een GeoPackage, ook als het bestand weg is."""
    delen = QgsProviderRegistry.instance().decodeUri("ogr", laag.source())
    return delen.get("path") or "", delen.get("layerName") or ""


def _lees_rijen(gpkg: str) -> dict[str, Kopie] | None:
    """Onder `_gdal_stil`. Gooit zelf niets: een uitzondering zou het bestand openhouden tot na de foutafhandelaar."""
    bestand = gdal.OpenEx(gpkg, gdal.OF_VECTOR, allowed_drivers=["GPKG"])
    laag = None if bestand is None else bestand.GetLayerByName(MOTOMO_KOPIE)
    uit = None
    if laag is not None and all(laag.GetLayerDefn().GetFieldIndex(kolom) >= 0 for kolom in KOLOMMEN):
        uit = {}
        rij = laag.GetNextFeature()
        while rij is not None:
            brontabel, geometriekolom, gekopieerd_op, bron_bijgewerkt, rijen = (rij[kolom] for kolom in KOLOMMEN)
            kopie = Kopie(brontabel or "", geometriekolom or "", gekopieerd_op or "", bron_bijgewerkt, rijen)
            uit[gpkg_tabel(kopie.brontabel, kopie.geometriekolom)] = kopie
            rij = laag.GetNextFeature()
    laag = bestand = None  # laat het bestand hier los: op Windows blijft het anders open
    return uit
