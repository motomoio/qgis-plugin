# SPDX-License-Identifier: GPL-2.0-or-later
"""Stijlen uit `public.layer_styles`: de herkomst van een rij en de standaard per laag.
Importeert bewust niets uit qgis."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from typing import Literal, TypeVar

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
_VOLGORDE: dict[Herkomst, int] = {"motomo": 0, "eigen": 1, "collega": 2}
Naamoordeel = Literal["leeg", "motomo", "collega", "overschrijven", "nieuw"]
T = TypeVar("T")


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
    return _nieuwste_per_laag(s for s in stijlen if s.standaard and herkomst(s) != "motomo")


def standaard_per_laag(stijlen: Iterable[Stijl]) -> dict[tuple[str, str], Stijl]:
    """Per laag (tabel, geometriekolom) de stijl die een nieuwe laag krijgt: die uit
    `eigen_standaarden`, en anders de standaard van motomo (bij meer dan één de laatst
    bijgewerkte, bij gelijke stand het grootste id). Een laag zonder standaard staat er niet in."""
    alle = tuple(stijlen)
    motomo = _nieuwste_per_laag(s for s in alle if s.standaard and herkomst(s) == "motomo")
    return {**motomo, **eigen_standaarden(alle)}


def _nieuwste_per_laag(stijlen: Iterable[Stijl]) -> dict[tuple[str, str], Stijl]:
    gekozen: dict[tuple[str, str], Stijl] = {}
    for stijl in stijlen:
        sleutel = (stijl.tabel, stijl.geometriekolom)
        huidige = gekozen.get(sleutel)
        if huidige is None or (stijl.bijgewerkt, stijl.id) > (huidige.bijgewerkt, huidige.id):
            gekozen[sleutel] = stijl
    return gekozen


@dataclass(frozen=True)
class Laag:
    tabel: str
    geometriekolom: str
    titel: str
    stijlen: tuple[Stijl, ...]
    standaard: Stijl | None


def per_laag(stijlen: Iterable[Stijl], ook: Iterable[tuple[str, str]] = ()) -> tuple[Laag, ...]:
    """De stijlen per laag (tabel, geometriekolom), op die sleutel gesorteerd. Binnen een laag:
    eerst motomo, dan eigen, dan collega, en daarbinnen op naam en id. De titel noemt de
    geometriekolom alleen als de tabel er met meer dan één in staat. De lagen in `ook` (tabel,
    geometriekolom) staan er ook in als ze geen stijl hebben."""
    alle = tuple(stijlen)
    standaarden = standaard_per_laag(alle)
    groepen: dict[tuple[str, str], list[Stijl]] = {}
    for stijl in alle:
        groepen.setdefault((stijl.tabel, stijl.geometriekolom), []).append(stijl)
    for sleutel in ook:
        groepen.setdefault(sleutel, [])
    tabellen = [tabel for tabel, _ in groepen]
    return tuple(
        Laag(
            tabel=tabel,
            geometriekolom=kolom,
            titel=f"{tabel} ({kolom})" if tabellen.count(tabel) > 1 else tabel,
            stijlen=tuple(sorted(groep, key=lambda s: (_VOLGORDE[herkomst(s)], s.naam.casefold(), s.id))),
            standaard=standaarden.get((tabel, kolom)),
        )
        for (tabel, kolom), groep in sorted(groepen.items())
    )


def naam_oordeel(naam: str, laag: Laag) -> Naamoordeel:
    """Wat opslaan onder deze naam (zonder witruimte aan de randen) op de laag zou betekenen. Het
    voorvoegsel van motomo telt ook met andere hoofdletters of spaties; verder vergelijkt dit
    namen exact, net als de database."""
    if not naam:
        return "leeg"
    if naam.replace(" ", "").lower().startswith(_MOTOMO_VOORVOEGSEL.strip()):
        return "motomo"
    if any(s.naam == naam and herkomst(s) != "eigen" for s in laag.stijlen):
        return "collega"
    if eigen_met_naam(laag, naam) is not None:
        return "overschrijven"
    return "nieuw"


def eigen_met_naam(laag: Laag, naam: str) -> Stijl | None:
    """De eigen stijl van de laag met deze naam; bij meer dan één die met het grootste id."""
    eigen = (s for s in laag.stijlen if s.naam == naam and herkomst(s) == "eigen")
    return max(eigen, key=lambda s: s.id, default=None)


def kies_laag(kandidaten: Sequence[T], geselecteerd: Collection[T]) -> T | None:
    """De eerste kandidaat die geselecteerd is, anders de eerste kandidaat."""
    for kandidaat in kandidaten:
        if kandidaat in geselecteerd:
            return kandidaat
    return kandidaten[0] if kandidaten else None
