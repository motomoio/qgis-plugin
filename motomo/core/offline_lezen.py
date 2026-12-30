# SPDX-License-Identifier: GPL-2.0-or-later
"""Een offline project herkennen en teruglezen wat de kopie over zichzelf weet: per laag de rij uit `motomo_kopie`.

Leest alleen: het project, zijn lagen en het GeoPackage blijven zoals ze zijn. De stand van een laag komt uit
`motomo_kopie`, nooit uit eigenschappen op de laag of uit een laagnaam."""

from __future__ import annotations

import json

from osgeo import gdal
from qgis.core import QgsMapLayer, QgsProject, QgsProviderRegistry

from ..tasks.offline_kopie import MOTOMO_KOPIE, _gdal_stil, _GdalFout
from . import layers
from .offline_inventaris import _lagen
from .offline_kopie import gpkg_tabel
from .offline_project import EIGENSCHAP
from .offline_stand import Kopie, OfflineLaag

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
    gelezen: dict[str, dict[str, Kopie] | None] = {}
    uit = []
    for laag in _lagen(project):
        if not laag.customProperty(layers.PROJECT_PROPERTY) or laag.providerType() != "ogr":
            continue
        gpkg, tabel = _bron(laag)
        if gpkg not in gelezen:
            gelezen[gpkg] = lees_kopie(gpkg)
        uit.append(OfflineLaag(laag.id(), laag.name(), (gelezen[gpkg] or {}).get(tabel)))
    return tuple(uit)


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
