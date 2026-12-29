# SPDX-License-Identifier: GPL-2.0-or-later
"""Stijlen uit `public.layer_styles`: de herkomst van een rij en de standaard per laag.
Importeert bewust niets uit qgis."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal

# Alleen stijlen op tabellen in motomo_data: dat zijn de lagen die de plugin kent. De QML zit er
# bewust niet in; die wordt pas gelezen voor de rijen die nodig zijn. `update_time` komt als tekst
# van vaste breedte: QGIS geeft een timestamp als QDateTime, en die is als tekst niet te sorteren.
SCHEMA = "motomo_data"
STIJLEN_SQL = (
    "select id, f_table_name, f_geometry_column, stylename, useasdefault, owner, "
    "coalesce(to_char(update_time, 'YYYY-MM-DD HH24:MI:SS.US'), ''), "
    "owner = current_user from public.layer_styles where f_table_schema = 'motomo_data'"
)
_KOLOMMEN = 8
_MOTOMO_VOORVOEGSEL = "motomo: "

Herkomst = Literal["motomo", "eigen", "collega"]


@dataclass(frozen=True)
class Stijl:
    id: int
    tabel: str
    geometriekolom: str
    naam: str
    standaard: bool
    eigenaar: str
    bijgewerkt: str
    van_mij: bool


def uit_rijen(rijen: Iterable[Sequence[object]]) -> tuple[Stijl, ...]:
    """De rijen van `STIJLEN_SQL` als stijlen. Een rij met te weinig kolommen of een `id` dat
    geen geheel getal is, wordt overgeslagen. Een NULL is geen tekst (QGIS geeft een QVariant) en
    wordt een lege tekst."""
    stijlen = []
    for rij in rijen:
        if len(rij) < _KOLOMMEN:
            continue
        id_, tabel, kolom, naam, standaard, eigenaar, bijgewerkt, van_mij = rij[:_KOLOMMEN]
        if not isinstance(id_, int) or isinstance(id_, bool):
            continue
        stijlen.append(
            Stijl(
                id=id_,
                tabel=_tekst(tabel),
                geometriekolom=_tekst(kolom),
                naam=_tekst(naam),
                standaard=standaard is True,
                eigenaar=_tekst(eigenaar),
                bijgewerkt=str(bijgewerkt),
                van_mij=van_mij is True,
            )
        )
    return tuple(stijlen)


def _tekst(waarde: object) -> str:
    return waarde if isinstance(waarde, str) else ""


def herkomst(stijl: Stijl) -> Herkomst:
    if stijl.van_mij:
        return "eigen"
    if stijl.naam.startswith(_MOTOMO_VOORVOEGSEL):
        return "motomo"
    return "collega"


def eigen_standaarden(stijlen: Iterable[Stijl]) -> dict[tuple[str, str], Stijl]:
    """Per laag (tabel, geometriekolom) de eigen of collega-stijl die standaard is; bij meer dan
    één wint de laatst bijgewerkte, en bij gelijke stand het grootste id."""
    gekozen: dict[tuple[str, str], Stijl] = {}
    for stijl in stijlen:
        if not stijl.standaard or herkomst(stijl) == "motomo":
            continue
        sleutel = (stijl.tabel, stijl.geometriekolom)
        huidige = gekozen.get(sleutel)
        if huidige is None or (stijl.bijgewerkt, stijl.id) > (huidige.bijgewerkt, huidige.id):
            gekozen[sleutel] = stijl
    return gekozen
