# SPDX-License-Identifier: GPL-2.0-or-later
"""Wat van het open project in de offline map kan: de brontabellen die gekopieerd worden, de motomo-lagen die niet mee
kunnen en de andere lagen die zonder verbinding niet werken."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace

from qgis.core import QgsDataSourceUri, QgsMapLayer, QgsProject, QgsProviderRegistry

from ..api.catalog import Entity
from . import layers, stijlen
from .offline_kopie import HOOFDGEOMETRIE, gpkg_tabel

REDEN_ONGELDIG = "De laag is niet geladen."
REDEN_GEEN_TABEL = "De laag komt niet rechtstreeks uit een tabel."
REDEN_BESTAAT_NIET = "De tabel of de geometriekolom bestaat niet meer."
REDEN_GEEN_LEESRECHT = "Je mag deze tabel niet lezen."
REDEN_ANDERE_DATABASE = "De laag hoort bij een andere database of verbinding dan je login."
REDEN_FILTER = "Het filter van deze laag werkt niet in een offline kopie."
REDEN_LATER_TOEGEVOEGD = "De laag kwam erbij terwijl de offline map werd gemaakt."

# Van deze providers kan de bron een lokaal bestand zijn; die van de laatste twee zit in het project zelf.
BESTANDSPROVIDERS = ("ogr", "gdal", "delimitedtext")
IN_HET_PROJECT = ("memory", "virtual")


@dataclass(frozen=True)
class Brontabel:
    tabel: str
    geometriekolom: str  # leeg zonder geometrie
    gpkg_tabel: str
    rijen: int | None
    laag_ids: tuple[str, ...]
    # Per laag in `laag_ids` de naam en het motomo-project, voor `zonder`.
    laag_namen: tuple[str, ...] = field(default=(), compare=False)
    laag_projecten: tuple[str, ...] = field(default=(), compare=False)


@dataclass(frozen=True)
class NietMee:
    laag_id: str
    naam: str
    reden: str


@dataclass(frozen=True)
class Inventaris:
    mee: tuple[Brontabel, ...]
    niet_mee: tuple[NietMee, ...]
    verbinding_nodig: tuple[str, ...]  # laagnamen
    projecten: tuple[tuple[str, str], ...]  # (id, naam) van de motomo-projecten met een laag in `mee`


def inventaris(
    project: QgsProject,
    entiteiten: Sequence[Entity],
    projectnamen: Mapping[str, str],
    geldig: Callable[[QgsMapLayer], bool] | None = None,
    bij_login: Callable[[QgsMapLayer], bool] | None = None,
) -> Inventaris:
    """Zonder `geldig` telt `layers.is_valid`, opgezocht bij de aanroep zodat de tests hem kunnen vervangen.

    `bij_login` zegt of een laag op de database staat waaruit gekopieerd wordt (`layers.bij_login`). Zonder die vraag
    telt elke laag; wie daarna echt kopieert geeft hem mee, anders komt de data van een andere organisatie onder deze
    laag."""
    geldig = geldig or layers.is_valid
    gevonden: list[tuple[QgsMapLayer, tuple[str, str]]] = []
    bekend = set()  # ook de paren van lagen die niet mee kunnen
    niet_mee = []
    verbinding_nodig = []
    for laag in _lagen(project):
        uri = _motomo_bron(laag)
        if uri is None:
            if _heeft_verbinding_nodig(laag):
                verbinding_nodig.append(laag.name())
        elif uri.table().lstrip().startswith("("):  # een subquery
            niet_mee.append(NietMee(laag.id(), laag.name(), REDEN_GEEN_TABEL))
        elif bij_login is not None and not bij_login(laag):
            niet_mee.append(NietMee(laag.id(), laag.name(), REDEN_ANDERE_DATABASE))
        else:
            paar = (uri.table(), uri.geometryColumn())
            bekend.add(paar)
            if geldig(laag):
                gevonden.append((laag, paar))
            else:
                niet_mee.append(NietMee(laag.id(), laag.name(), REDEN_ONGELDIG))
    paren: dict[tuple[str, str], list[QgsMapLayer]] = {}
    for laag, (tabel, kolom) in gevonden:
        # Zonder geometrie en met de hoofdgeometrie heet de tabel in het GeoPackage hetzelfde: samen één paar.
        if not kolom and (tabel, HOOFDGEOMETRIE) in bekend:
            kolom = HOOFDGEOMETRIE
        paren.setdefault((tabel, kolom), []).append(laag)
    rijen = _rijen_per_tabel(entiteiten)
    mee = tuple(
        Brontabel(
            tabel,
            kolom,
            gpkg_tabel(tabel, kolom),
            rijen.get(tabel),
            tuple(la.id() for la in lagen),
            tuple(la.name() for la in lagen),
            tuple(la.customProperty(layers.PROJECT_PROPERTY) for la in lagen),
        )
        for (tabel, kolom), lagen in paren.items()
    )
    return Inventaris(mee, tuple(niet_mee), tuple(verbinding_nodig), _projecten(mee, projectnamen))


def heeft_motomo_lagen(project: QgsProject) -> bool:
    """Of er een laag van motomo uit de database in het project staat, ook als die nu niet laadt."""
    return any(_motomo_bron(laag) is not None for laag in project.mapLayers().values())


def zonder(inv: Inventaris, onleesbaar: Mapping[tuple[str, str], str]) -> Inventaris:
    """De inventaris zonder de paren in `onleesbaar` (met hun reden): hun lagen staan in `niet_mee`."""
    mee = []
    niet_mee = list(inv.niet_mee)
    for bron in inv.mee:
        reden = onleesbaar.get((bron.tabel, bron.geometriekolom))
        if reden is None and bron.geometriekolom == HOOFDGEOMETRIE:
            reden = onleesbaar.get((bron.tabel, ""))  # de lagen zonder geometrie zitten in dit paar
        if reden is None:
            mee.append(bron)
        else:
            niet_mee.extend(NietMee(laag_id, naam, reden) for laag_id, naam in zip(bron.laag_ids, bron.laag_namen))
    return replace(inv, mee=tuple(mee), niet_mee=tuple(niet_mee), projecten=_projecten(mee, dict(inv.projecten)))


def _lagen(project: QgsProject) -> list[QgsMapLayer]:
    """Alle lagen: eerst die in de lagenboom, in die volgorde, dan de rest (een opzoektabel van een relatie)."""
    in_boom = [knoop.layer() for knoop in project.layerTreeRoot().findLayers() if knoop.layer() is not None]
    gezien = {laag.id(): laag for laag in in_boom}
    for laag_id, laag in project.mapLayers().items():
        gezien.setdefault(laag_id, laag)
    return list(gezien.values())


def _motomo_bron(laag: QgsMapLayer) -> QgsDataSourceUri | None:
    """De bron van een laag van motomo in `motomo_data`; None voor elke andere laag."""
    if not laag.customProperty(layers.PROJECT_PROPERTY) or laag.providerType() != "postgres":
        return None
    uri = QgsDataSourceUri(laag.source())
    return uri if uri.schema() in ("", stijlen.SCHEMA) else None


def _heeft_verbinding_nodig(laag: QgsMapLayer) -> bool:
    provider = laag.providerType()
    if provider in IN_HET_PROJECT:
        return False
    if provider not in BESTANDSPROVIDERS:
        return True
    pad = QgsProviderRegistry.instance().decodeUri(provider, laag.source()).get("path")
    return not (pad and os.path.exists(pad))


def _rijen_per_tabel(entiteiten: Sequence[Entity]) -> dict[str, int | None]:
    delen = [deel for entiteit in entiteiten for deel in (entiteit, *entiteit.aspects)]
    return {deel.table: deel.state.rows for deel in delen if deel.table and deel.state}


def _projecten(mee: Sequence[Brontabel], namen: Mapping[str, str]) -> tuple[tuple[str, str], ...]:
    ids = dict.fromkeys(pid for bron in mee for pid in bron.laag_projecten)
    return tuple((pid, namen.get(pid, pid)) for pid in ids)
