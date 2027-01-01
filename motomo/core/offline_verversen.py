# SPDX-License-Identifier: GPL-2.0-or-later
"""Welke lagen van een offline kopie ververst worden, en waarom de andere niet. Importeert bewust niets uit qgis."""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass

from .offline_stand import NIET_BESCHIKBAAR, VEROUDERD, Kopie

AANBOUW = "__motomo_nieuw"  # achtervoegsel van de tabel in aanbouw

REDEN_GEEN_RIJ = "De kopie weet niet waar deze laag vandaan komt."
REDEN_ANDER_BESTAND = "De laag staat in een ander bestand dan de rest van de kopie."
REDEN_NIET_BESCHIKBAAR = "De bron is niet meer beschikbaar."
REDEN_PROJECT_WEG = "Het motomo-project is niet op te halen."
REDEN_UIT_PROJECT = "De laag staat zo niet meer in het motomo-project."
REDEN_IN_BEWERKING = "De laag, of een andere laag op dezelfde tabel, is in bewerking. Sla op of draai terug."
# Niet `REDEN_FILTER`: die naam staat in offline_inventaris voor het filter bij het maken van de kopie.
REDEN_NIEUW_FILTER = "Het filter van de laag werkt niet op de nieuwe inhoud."

# Een tekst tussen enkele aanhalingstekens (overslaan) of een naam tussen dubbele (de groep).
_GENOEMD = re.compile(r"""'(?:[^']|'')*'|"((?:[^"]|"")*)\"""")


@dataclass(frozen=True)
class Kandidaat:
    laag_id: str
    naam: str
    project_id: str
    sleutel: str  # motomo/key
    gpkg: str  # pad van het bestand
    filter: str  # subsetString, leeg zonder filter
    kopie: Kopie | None
    in_bewerking: bool


@dataclass(frozen=True)
class Overgeslagen:
    laag_id: str
    naam: str
    reden: str


@dataclass(frozen=True)
class Verversplan:
    laag_ids: tuple[str, ...]  # te verversen, in de volgorde van `kandidaten`
    overgeslagen: tuple[Overgeslagen, ...]
    niet_in_kopie: tuple[str, ...]  # laagnamen uit het .qgz van core zonder laag in de kopie


def verversplan(
    kandidaten: Sequence[Kandidaat],
    standen: Mapping[str, str],
    bronlagen: Mapping[str, Sequence[tuple[str, str]] | None],
    weggehaald: Mapping[str, Collection[str]],
    alleen: Collection[str] | None = None,
) -> Verversplan:
    """`standen` is per laag-id; `bronlagen` per project-id de (sleutel, naam) van het motomo-project, None als het niet
    op te halen is; `weggehaald` per project-id de sleutels die de gebruiker weghaalde. `alleen` zijn de laag-id's van
    "Ververs deze laag", die in elke stand meedoen; zonder (de knop) doet alleen wat verouderd is mee.

    Het bestand van de eerste kandidaat geldt als dat van de kopie."""
    in_bewerking = {_tabel(k.kopie) for k in kandidaten if k.kopie is not None and k.in_bewerking}
    te_verversen = []
    overgeslagen = []
    for k in kandidaten:
        meedoet = standen.get(k.laag_id) == VEROUDERD if alleen is None else k.laag_id in alleen
        if not meedoet:
            continue
        reden = _reden(k, kandidaten[0].gpkg, standen.get(k.laag_id), bronlagen.get(k.project_id), in_bewerking)
        if reden is None:
            te_verversen.append(k.laag_id)
        else:
            overgeslagen.append(Overgeslagen(k.laag_id, k.naam, reden))
    genoemd = {laag.laag_id for laag in overgeslagen}
    niet_in_kopie = _niet_in_kopie(kandidaten, bronlagen, weggehaald, genoemd) if alleen is None else ()
    return Verversplan(tuple(te_verversen), tuple(overgeslagen), niet_in_kopie)


def aanbouw_tabel(gpkg_tabel: str) -> str:
    return gpkg_tabel + AANBOUW


def verdwenen_kolom(filter_: str, oud: Collection[str], nieuw: Collection[str]) -> bool:
    """Noemt `filter_` tussen dubbele aanhalingstekens een kolom die wel in `oud` en niet in `nieuw` staat? SQLite
    meldt dat niet: zonder zo'n kolom leest het `"soort"` als de tekst 'soort', en dan is de laag stil leeg."""
    genoemd = {naam.replace('""', '"').lower() for naam in _GENOEMD.findall(filter_) if naam}
    return bool(genoemd & {naam.lower() for naam in oud} - {naam.lower() for naam in nieuw})


def _tabel(kopie: Kopie) -> tuple[str, str]:
    return kopie.brontabel, kopie.geometriekolom


def _reden(
    k: Kandidaat,
    gpkg: str,
    stand: str | None,
    lagen: Sequence[tuple[str, str]] | None,
    in_bewerking: Collection[tuple[str, str]],
) -> str | None:
    """De eerste reden om deze kandidaat over te slaan; None als hij ververst kan worden."""
    if k.kopie is None:
        return REDEN_GEEN_RIJ
    if k.gpkg != gpkg:
        return REDEN_ANDER_BESTAND
    if stand == NIET_BESCHIKBAAR:
        return REDEN_NIET_BESCHIKBAAR
    if lagen is None:
        return REDEN_PROJECT_WEG
    if k.sleutel not in {sleutel for sleutel, _naam in lagen}:
        return REDEN_UIT_PROJECT
    if _tabel(k.kopie) in in_bewerking:
        return REDEN_IN_BEWERKING
    return None


def _niet_in_kopie(
    kandidaten: Sequence[Kandidaat],
    bronlagen: Mapping[str, Sequence[tuple[str, str]] | None],
    weggehaald: Mapping[str, Collection[str]],
    genoemd: Collection[str],
) -> tuple[str, ...]:
    """Kreeg een laag in motomo een ander filter, dan heeft ze daar een andere sleutel (`<tabel>|<kolom>|<filter>`).
    Staat ze al in `genoemd` (laag-id's), dan is ze niet ook nog "niet in de kopie". Dat geldt niet als motomo haar
    eigen sleutel nog kent: dan is de laag in motomo een andere, met toevallig dezelfde naam."""
    in_motomo = {(project_id, sleutel) for project_id, lagen in bronlagen.items() for sleutel, _naam in lagen or ()}
    ander_filter = {
        (k.project_id, f"{k.kopie.brontabel}|{k.kopie.geometriekolom}|", k.naam)
        for k in kandidaten
        if k.laag_id in genoemd and k.kopie is not None and (k.project_id, k.sleutel) not in in_motomo
    }

    def al_genoemd(project_id: str, sleutel: str, naam: str) -> bool:
        return any(p == project_id and n == naam and sleutel.startswith(begin) for p, begin, n in ander_filter)

    aanwezig = {(k.project_id, k.sleutel) for k in kandidaten}
    return tuple(
        naam
        for project_id, lagen in bronlagen.items()
        for sleutel, naam in lagen or ()
        if (project_id, sleutel) not in aanwezig
        and sleutel not in weggehaald.get(project_id, ())
        and not al_genoemd(project_id, sleutel, naam)
    )
