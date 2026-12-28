# SPDX-License-Identifier: GPL-2.0-or-later
"""Gebieden zoeken op naam (#4429): `GET /area-features?q=&type=` met scope `catalog:read`, dezelfde zoekroute als in
de web-app (`stack/apps/backend/src/area-features/area-features.controller.ts:63-72`). Een leesroute: geen
schrijfscope, geen toestemmingsvenster. De grens van een gebied ophalen (`/area-features/geometry`) kan een bearer
niet; de plugin vraagt hem dus niet. Importeert bewust niets uit qgis."""

from __future__ import annotations

import json
from dataclasses import dataclass
from urllib.parse import quote, urlencode

from .. import config
from .client import ApiClient
from .errors import ApiError, onverwacht_antwoord

# AREA_TYPES, stack/lib/dataset/src/base.ts:6, in de volgorde van de dienst (grof naar fijn).
SOORTEN = (
    "provincie",
    "gemeente",
    "wijk",
    "buurt",
    "corop",
    "veiligheidsregio",
    "landsdeel",
    "postcode_gebied",
    "postcode6_gebied",
    "woonplaats",
)
# De grenzen op een nieuw vlak in een project (AREA_REF_MAX_LENGTH enz., base.ts:30-32): een treffer daarbuiten kan
# niet in een project, dus de plugin toont hem niet.
REF_MAX = 64
LABEL_MAX = 200
CONTEXT_MAX = 200
# Een antwoord dat geen lijst met treffers is (een omleiding, een leeg of ander lichaam).
GEEN_BEVESTIGING = "GEEN_BEVESTIGING"


@dataclass(frozen=True)
class Treffer:
    """Een gebied zoals de dienst het noemt (`AreaFeature`, stack/lib/dataset/src/dto/areas.ts:3-9). `type` en `ref`
    gaan ongewijzigd terug in het project; `context` is de gemeente bij een wijk of buurt, de provincie bij een
    gemeente, anders None."""

    type: str
    ref: str
    label: str
    context: str | None
    # De jaargang van een vlak dat het project al heeft (core/gebied_aanpassen.py); een treffer van de zoekroute heeft
    # er nooit een.
    vintage: str | None = None

    @property
    def sleutel(self) -> tuple[str, str]:
        """Wat een gebied tot hetzelfde gebied maakt, zoals de dienst (`areaKey`, gebied.ts:16)."""
        return (self.type, self.ref)

    def als_ref(self) -> dict:
        """Het gebied in `{"kind": "areas", "areas": [...]}` (`areaRefSchema`, base.ts:40-46): zonder `context` als
        die er niet is (null neemt het schema niet aan). `vintage` vult de dienst zelf in; alleen een vlak dat het
        project al had, gaat terug met zijn jaargang, zoals de dienst het gaf."""
        ref = {"type": self.type, "ref": self.ref, "label": self.label}
        if self.context is not None:
            ref["context"] = self.context
        if self.vintage is not None:
            ref["vintage"] = self.vintage
        return ref


def zoek(client: ApiClient, term: str, soort: str | None = None) -> tuple[Treffer, ...]:
    """De treffers voor `term`, eventueel van één soort. Alleen een 200 met een lijst telt; een treffer met een
    onbekend type of een ontbrekend, leeg of te lang veld wordt overgeslagen. Elk ander antwoord is een ApiError (een
    status vanaf 400 via de client, met één stille verversing bij 401; anders code GEEN_BEVESTIGING)."""
    if soort is not None and soort not in SOORTEN:
        raise ValueError("onbekende soort gebied")
    params = {"q": term} if soort is None else {"q": term, "type": soort}
    url = f"{config.API_URL}/area-features?{urlencode(params, quote_via=quote)}"
    antwoord = client.get_bytes(url, headers={"Accept": "application/json"})
    treffers = _treffers(antwoord.body) if antwoord.status == 200 else None
    if treffers is None:
        raise ApiError(antwoord.status, GEEN_BEVESTIGING, onverwacht_antwoord(antwoord.status))
    return treffers


def _tekst(waarde: object, maximum: int) -> bool:
    return isinstance(waarde, str) and bool(waarde.strip()) and len(waarde.encode("utf-16-le")) // 2 <= maximum


def _treffer(rauw: object) -> Treffer | None:
    if not isinstance(rauw, dict):
        return None
    soort, ref, label, context = rauw.get("type"), rauw.get("ref"), rauw.get("label"), rauw.get("context")
    if soort not in SOORTEN or not _tekst(ref, REF_MAX) or not _tekst(label, LABEL_MAX):
        return None
    if context is not None and not isinstance(context, str):
        return None
    if isinstance(context, str) and not context.strip():
        context = None  # een lege context is er geen (en `min(1)` neemt hem niet aan)
    if context is not None and not _tekst(context, CONTEXT_MAX):
        return None
    return Treffer(str(soort), ref, label, context)  # type: ignore[arg-type]


def _treffers(body: bytes) -> tuple[Treffer, ...] | None:
    try:
        data = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(data, list):
        return None
    gezien: set[tuple[str, str]] = set()
    uitkomst = []
    for rauw in data:
        treffer = _treffer(rauw)
        if treffer is not None and treffer.sleutel not in gezien:
            gezien.add(treffer.sleutel)
            uitkomst.append(treffer)
    return tuple(uitkomst)
