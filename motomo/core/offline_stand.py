# SPDX-License-Identifier: GPL-2.0-or-later
"""Hoe oud is de kopie van een offline laag, vergeleken met de catalogus. Importeert bewust niets uit qgis.

Er worden alleen tijdstempels van core met elkaar vergeleken; bij twijfel is de stand nooit "actueel"."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, tzinfo

from ..api.catalog import Entity
from .offline_kopie import _moment

ACTUEEL = "actueel"
VEROUDERD = "verouderd"
ONBEKEND = "onbekend"
MOMENTOPNAME = "momentopname"  # met `gekopieerd_op` erachter
NIET_BESCHIKBAAR = "bron niet meer beschikbaar"

TIJD_VORM = "%d-%m-%Y %H:%M"


@dataclass(frozen=True)
class Kopie:
    """Eén rij van `motomo_kopie`."""

    brontabel: str
    geometriekolom: str
    gekopieerd_op: str
    bron_bijgewerkt: str | None
    rijen: int | None


@dataclass(frozen=True)
class OfflineLaag:
    laag_id: str
    naam: str
    kopie: Kopie | None  # None: geen rij gevonden


@dataclass(frozen=True)
class BronNu:
    bijgewerkt: str | None
    direct: bool
    uitsnedes: bool = False  # er laden ook uitsnedes in deze tabel, op een eigen ritme dat `bijgewerkt` niet meetelt


def bronnen_nu(entiteiten: Iterable[Entity]) -> dict[str, BronNu]:
    """Per tabel van de entiteiten en hun aspecten: hoe de catalogus er nu voor staat."""
    return {
        deel.table: BronNu(
            deel.state.updated_at if deel.state else None,
            deel.refresh == "direct",
            isinstance(deel, Entity) and deel.uitsnedes,  # een aspect heeft een eigen tabel, zonder uitsnedes
        )
        for entiteit in entiteiten
        for deel in (entiteit, *entiteit.aspects)
        if deel.table
    }


def _tijdstip(tekst: str | None) -> datetime | None:
    """Het moment, of None als het ontbreekt, niet te lezen is of geen tijdzone heeft."""
    if tekst is None:
        return None
    try:
        moment = _moment(tekst)
    except ValueError:
        return None
    return moment if moment.utcoffset() is not None else None


def vergelijk(kopie: Kopie | None, nu: BronNu | None, leesbaar: bool = True) -> str:
    """De stand van één kopie. `nu` is None als de catalogus de tabel niet meer kent."""
    if kopie is None:
        return ONBEKEND
    if nu is None or not leesbaar:
        return NIET_BESCHIKBAAR
    if nu.direct:
        return MOMENTOPNAME
    toen, thans = _tijdstip(kopie.bron_bijgewerkt), _tijdstip(nu.bijgewerkt)
    if toen is None or thans is None or thans < toen:
        return ONBEKEND
    if thans > toen:
        return VEROUDERD
    return ONBEKEND if nu.uitsnedes else ACTUEEL


def standen(
    lagen: Iterable[OfflineLaag], bronnen: Mapping[str, BronNu], onleesbaar: Collection[tuple[str, str]] = ()
) -> dict[str, str]:
    """De stand per laag-id; `onleesbaar` zijn paren (brontabel, geometriekolom)."""
    uit = {}
    for laag in lagen:
        kopie = laag.kopie
        if kopie is None:
            uit[laag.laag_id] = vergelijk(None, None)
        else:
            leesbaar = (kopie.brontabel, kopie.geometriekolom) not in onleesbaar
            uit[laag.laag_id] = vergelijk(kopie, bronnen.get(kopie.brontabel), leesbaar)
    return uit


def tijd_tekst(tijdstip: str, zone: tzinfo | None = None) -> str:
    """Het moment in `zone`; None is de tijdzone van de computer."""
    moment = _tijdstip(tijdstip)
    if moment is None:
        return ONBEKEND
    try:
        return moment.astimezone(zone).strftime(TIJD_VORM)
    except (OverflowError, ValueError, OSError):  # een moment aan de rand van de kalender
        return ONBEKEND


def oudste(lagen: Iterable[OfflineLaag]) -> str | None:
    """Het vroegste leesbare `gekopieerd_op`, als de oorspronkelijke tekst."""
    teksten = [laag.kopie.gekopieerd_op for laag in lagen if laag.kopie is not None]
    return min((t for t in teksten if _tijdstip(t) is not None), key=_moment, default=None)
