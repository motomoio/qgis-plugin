# SPDX-License-Identifier: GPL-2.0-or-later
"""De offline map van een project: tabelnamen, paden, tijdstempels en kolomsoorten. Importeert bewust niets uit qgis."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

HOOFDGEOMETRIE = "geometrie"
OFFLINE_ACHTERVOEGSEL = " (offline kopie)"
MAP_ACHTERVOEGSEL = " offline"
STANDAARDNAAM = "motomo"

VERBODEN_IN_NAAM = re.compile(r'[\\/:*?"<>|]')
# Deze soorten komen als tekst in het GeoPackage terecht (docs/METING.md, "Offline kopie naar een GeoPackage").
TEKSTSOORTEN = ("json", "jsonb", "uuid")


@dataclass(frozen=True)
class Paden:
    map: str
    qgz: str
    gpkg: str
    part: str  # het GeoPackage in aanbouw


def gpkg_tabel(tabel: str, geometriekolom: str) -> str:
    """De tabel in het GeoPackage: een GeoPackage-tabel heeft één geometriekolom, dus elke andere kolom is een eigen
    tabel. Zonder geometrie is `geometriekolom` leeg."""
    if geometriekolom in ("", HOOFDGEOMETRIE):
        return tabel
    return f"{tabel}__{geometriekolom}"


def paden(ouder: str, projectnaam: str) -> Paden:
    naam = VERBODEN_IN_NAAM.sub("_", projectnaam).strip() or STANDAARDNAAM
    doelmap = f"{ouder}/{naam}{MAP_ACHTERVOEGSEL}"
    gpkg = f"{doelmap}/{naam}.gpkg"
    return Paden(map=doelmap, qgz=f"{doelmap}/{naam}.qgz", gpkg=gpkg, part=gpkg + ".part")


def _moment(tekst: str) -> datetime:
    # Python 3.9 kent de `Z` aan het eind niet.
    if tekst.endswith("Z"):
        tekst = tekst[:-1] + "+00:00"
    return datetime.fromisoformat(tekst)


def vroegste(voor: str | None, na: str | None) -> str | None:
    """Het vroegste van twee tijdstempels, als de oorspronkelijke tekst; ontbreekt er één, dan `None`."""
    if voor is None or na is None:
        return None
    return min(voor, na, key=_moment)


def wordt_tekst(postgres_type: str) -> bool:
    """Wordt een kolom van dit type tekst in het GeoPackage?"""
    if postgres_type.endswith("[]") or postgres_type in TEKSTSOORTEN:
        return True
    # "time without time zone" wel, "timestamp with time zone" niet.
    return re.split(r"[ (]", postgres_type, maxsplit=1)[0] in ("time", "interval")
