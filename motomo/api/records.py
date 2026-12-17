# SPDX-License-Identifier: GPL-2.0-or-later
"""Het openbare register: de records van bronnen en entiteiten (OGC API Records). Importeert bewust niets uit qgis."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import parse_qs, quote, unquote, urlparse

from .. import config
from .client import ApiClient
from .errors import ApiError, NotLoggedIn, onverwacht_antwoord
from .links import veilige_link

Bbox = tuple[float, float, float, float]
VERZAMELINGEN = ("entiteiten", "bronnen")


@dataclass(frozen=True)
class Contact:
    organization: str
    roles: tuple[str, ...]  # `custodian`, `owner`, `distributor`


@dataclass(frozen=True)
class Verwant:
    collection: str | None  # `entiteiten` of `bronnen`; None als de link geen van beide noemt
    id: str
    title: str


@dataclass(frozen=True)
class Record:
    id: str
    title: str
    description: str
    keywords: tuple[str, ...]
    update_frequency: str | None  # ISO 8601-duur, zoals `P1M`
    web_url: str | None
    related_ids: tuple[str, ...]
    bbox: Bbox | None
    # Metadata uit hetzelfde zoekantwoord (`recordProperties` en `recordLinks` in de registerdienst).
    license: str | None = None  # SPDX-code, of `other` met de tekst in `rights`
    rights: str | None = None
    contacts: tuple[Contact, ...] = ()
    themes: tuple[str, ...] = ()
    actuality: str | None = None  # hoe actueel de data bij motomo is; `update_frequency` is het ritme van de bron
    history: str | None = None
    history_since: str | None = None
    coverage: str | None = None  # alleen als de dekking afwijkt van heel Nederland
    related: tuple[Verwant, ...] = ()


@dataclass(frozen=True)
class RecordPage:
    items: tuple[Record, ...]
    matched: int
    next_offset: int | None


def search(
    client: ApiClient,
    collection: Literal["entiteiten", "bronnen"],
    q: str = "",
    bbox: Bbox | None = None,
    offset: int = 0,
    limit: int = 50,
    ids: tuple[str, ...] = (),
) -> RecordPage:
    """Zoekt in het register. Met een sessie gaat het token mee; zonder (of bij een verlopen sessie) is het
    openbare deel genoeg en gaat de aanroep zonder token."""
    delen = [f"limit={limit}", f"offset={offset}"]
    if q.strip():
        # De komma blijft staan: in `q` betekent die OF.
        delen.append("q=" + quote(q.strip(), safe=","))
    if bbox is not None:
        delen.append("bbox=" + ",".join(str(float(waarde)) for waarde in bbox))
    if ids:
        delen.append("ids=" + ",".join(quote(i, safe="") for i in ids))
    url = f"{config.API_URL}/records/collections/{collection}/items?" + "&".join(delen)
    try:
        data = client.get_json(url)
    except NotLoggedIn:
        data = client.get_json(url, auth=False)
    return _page(data, offset, limit)


def _page(data: Any, offset: int, limit: int) -> RecordPage:
    if not isinstance(data, dict) or not isinstance(data.get("features"), list):
        raise ApiError(200, None, onverwacht_antwoord(200))
    items = tuple(record for record in (_record(f) for f in data["features"]) if record is not None)
    matched = data.get("numberMatched")
    links = [link for link in data.get("links") or [] if isinstance(link, dict)]
    volgende = next((link for link in links if link.get("rel") == "next"), None)
    return RecordPage(
        items=items,
        matched=matched if isinstance(matched, int) else len(items),
        next_offset=None if volgende is None else _next_offset(volgende.get("href"), offset + limit),
    )


def _next_offset(href: Any, standaard: int) -> int:
    if isinstance(href, str):
        waarden = parse_qs(urlparse(href).query).get("offset", [])
        if waarden and waarden[0].isdigit():
            return int(waarden[0])
    return standaard


def _record(feature: Any) -> Record | None:
    if not isinstance(feature, dict) or not isinstance(feature.get("id"), str):
        return None
    eigenschappen = feature.get("properties")
    eigenschappen = eigenschappen if isinstance(eigenschappen, dict) else {}
    links = [link for link in feature.get("links") or [] if isinstance(link, dict)]
    id = feature["id"]
    titel = eigenschappen.get("title")
    omschrijving = eigenschappen.get("description")
    frequentie = eigenschappen.get("updateFrequency")
    trefwoorden = eigenschappen.get("keywords")
    verwant = tuple(v for v in (_verwant(link) for link in links if link.get("rel") == "related") if v is not None)
    return Record(
        id=id,
        title=titel if isinstance(titel, str) and titel else id,
        description=omschrijving if isinstance(omschrijving, str) else "",
        keywords=tuple(k for k in trefwoorden if isinstance(k, str)) if isinstance(trefwoorden, list) else (),
        update_frequency=frequentie if isinstance(frequentie, str) and frequentie else None,
        web_url=next(
            (href for link in links if link.get("rel") == "alternate" and (href := _href(link)) and veilige_link(href)),
            None,
        ),
        related_ids=tuple(v.id for v in verwant),
        bbox=_bbox(feature.get("geometry")),
        license=_tekst(eigenschappen.get("license")),
        rights=_tekst(eigenschappen.get("rights")),
        contacts=_contacten(eigenschappen.get("contacts")),
        themes=_themas(eigenschappen.get("themes")),
        actuality=_tekst(eigenschappen.get("actuality")),
        history=_tekst(eigenschappen.get("history")),
        history_since=_tekst(eigenschappen.get("historySince")),
        coverage=_tekst(eigenschappen.get("coverage")),
        related=verwant,
    )


def _tekst(waarde: Any) -> str | None:
    """Een tekst met inhoud, anders None: een leeg of verkeerd veld wordt niet getoond."""
    return waarde.strip() if isinstance(waarde, str) and waarde.strip() else None


def _contacten(waarde: Any) -> tuple[Contact, ...]:
    if not isinstance(waarde, list):
        return ()
    contacten = []
    for contact in waarde:
        if not isinstance(contact, dict) or (organisatie := _tekst(contact.get("organization"))) is None:
            continue
        rollen = contact.get("roles")
        rollen = tuple(r for r in rollen if isinstance(r, str) and r) if isinstance(rollen, list) else ()
        contacten.append(Contact(organisatie, rollen))
    return tuple(contacten)


def _themas(waarde: Any) -> tuple[str, ...]:
    """De titels van de concepten in `themes`, zonder titel het id; elke titel één keer."""
    if not isinstance(waarde, list):
        return ()
    titels: list[str] = []
    for thema in waarde:
        concepten = thema.get("concepts") if isinstance(thema, dict) else None
        for concept in concepten if isinstance(concepten, list) else ():
            if not isinstance(concept, dict):
                continue
            titel = _tekst(concept.get("title")) or _tekst(concept.get("id"))
            if titel is not None and titel not in titels:
                titels.append(titel)
    return tuple(titels)


def _verwant(link: dict) -> Verwant | None:
    """`…/collections/<verzameling>/items/<id>` met de titel uit de link; zonder titel het id."""
    href = _href(link)
    if href is None:
        return None
    try:
        pad = urlparse(href).path
    except ValueError:  # een kapotte href (`http://[`) kost alleen dit verwante item
        return None
    delen = [unquote(deel) for deel in pad.rstrip("/").split("/")]
    id = delen[-1] if delen else ""
    if not id:
        return None
    verzameling = delen[-3] if len(delen) >= 3 and delen[-2] == "items" and delen[-3] in VERZAMELINGEN else None
    return Verwant(verzameling, id, _tekst(link.get("title")) or id)


def _href(link: dict) -> str | None:
    href = link.get("href")
    return href if isinstance(href, str) and href else None


def _bbox(geometry: Any) -> Bbox | None:
    """De omhullende van de geometrie. Het antwoord zelf heeft geen `bbox`-veld."""
    if not isinstance(geometry, dict):
        return None
    punten: list[tuple[float, float]] = []

    def loop(deel: Any) -> None:
        if isinstance(deel, list) and len(deel) >= 2 and all(isinstance(n, (int, float)) for n in deel[:2]):
            punten.append((float(deel[0]), float(deel[1])))
        elif isinstance(deel, list):
            for kind in deel:
                loop(kind)

    loop(geometry.get("coordinates"))
    if not punten:
        return None
    lengtes = [p[0] for p in punten]
    breedtes = [p[1] for p in punten]
    return (min(lengtes), min(breedtes), max(lengtes), max(breedtes))
