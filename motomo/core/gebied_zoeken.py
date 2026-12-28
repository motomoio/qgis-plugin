# SPDX-License-Identifier: GPL-2.0-or-later
"""Een gebied kiezen uit een lijst op naam (#4429): de zoekterm, de tekst per treffer, het `Gebied` van een keuze en
de zin na een mislukte zoekopdracht. Importeert bewust niets uit qgis; het widget staat in ui/gebied_zoeker.py.

Een keuze gaat als `{"kind": "areas", "areas": [...]}` naar de dienst, met `type` en `ref` zoals de zoekroute ze gaf
(api/gebieden.py). De dienst zoekt elke nieuwe ref zelf op en neemt het label uit zijn tabel
(`project-area-refs.service.ts:33-41`); een eigen vorm en refs samen kan niet (`boundsSchema` is een keuze tussen
soorten, `stack/lib/dataset/src/base.ts:49-60`).
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence

from ..api.errors import ApiError, NotLoggedIn
from ..api.gebieden import GEEN_BEVESTIGING, Treffer
from .nieuw_project import Gebied, GebiedFout
from .toevoegen import met_punt

MIN_TEKENS = 2  # zoals de web-app (MIN_CHARS, stack/apps/frontend/src/components/area/area-pick.tsx:19)
MAX_TEKENS = 100  # `q` hooguit 100 na trimmen (area-features.controller.ts:12), in UTF-16 geteld
MAX_GEBIEDEN = 500  # AREAS_MAX, stack/lib/dataset/src/base.ts:33
GENOEMD_MAX = 5  # zoveel gebieden noemt de regel "Gebied: …"; de rest telt hij
RUST_S = 5  # na een 429 zonder Retry-After zoveel seconden geen zoekopdracht
RUST_MAX_S = 30

# AREA_TYPE_LABELS (`one`), base.ts:11-22.
SOORTEN = {
    "provincie": "provincie",
    "gemeente": "gemeente",
    "wijk": "wijk",
    "buurt": "buurt",
    "corop": "COROP-gebied",
    "veiligheidsregio": "veiligheidsregio",
    "landsdeel": "landsdeel",
    "postcode_gebied": "postcodegebied PC4",
    "postcode6_gebied": "postcodegebied PC6",
    "woonplaats": "woonplaats",
}

NIETS_GEKOZEN = "nog geen gebied gekozen; zoek op naam en vink een of meer gebieden aan"
NIETS_GEKOZEN_MELDING = "Kies eerst een gebied uit de lijst: zoek op naam en vink het aan."
TE_VEEL_GEKOZEN = f"Een project heeft hoogstens {MAX_GEBIEDEN} gebieden. Haal er een weg om een ander te kiezen."
GEBIEDEN = "{aantal} gebieden: {lijst}"
EN_ANDERE = "en {aantal} andere"

TYP_VERDER = f"Typ minstens {MIN_TEKENS} tekens om te zoeken."
ZOEKEN = "Zoeken…"
NIETS_GEVONDEN = "Niets gevonden. Probeer een andere naam of een andere soort."
GEVONDEN = "{aantal} gevonden"
EEN_GEVONDEN = "1 gevonden"
EVEN_WACHTEN = "Even wachten: motomo krijgt nu te veel zoekopdrachten. Zoek over een paar seconden opnieuw."
GEEN_VERBINDING = "Zoeken lukt nu niet: er is geen verbinding met motomo. Probeer het straks opnieuw."
NIET_BESCHIKBAAR = "Gebieden zoeken is bij motomo tijdelijk niet beschikbaar. Probeer het straks opnieuw."
ZOEKVRAAG_ONGELDIG = "motomo nam deze zoekvraag niet aan. Probeer een andere naam."
GEEN_RECHT = "Je aanmelding mag geen gebieden zoeken. Log uit en weer in, en probeer het opnieuw."
NIET_INGELOGD = "Je bent niet meer ingelogd bij motomo. Log opnieuw in om te zoeken."
ONVERWACHT = "motomo gaf een onverwacht antwoord op de zoekvraag. Probeer het straks opnieuw."
MISLUKT_IN_PLUGIN = "Zoeken is mislukt door een fout in de plugin (zie het logboek)."


def _utf16_lengte(tekst: str) -> int:
    return len(tekst.encode("utf-16-le")) // 2


def zoekterm(tekst: str) -> str | None:
    """De term zoals hij naar de dienst gaat (getrimd), of None als er (nog) niet gezocht wordt: korter dan
    MIN_TEKENS, of langer dan de dienst aanneemt."""
    term = tekst.strip()
    if len(term) < MIN_TEKENS or _utf16_lengte(term) > MAX_TEKENS:
        return None
    return term


def soort_tekst(soort: str) -> str:
    return SOORTEN.get(soort, soort)


Sleutel = tuple[str, str]


def dubbele(treffers: Iterable[Treffer]) -> set[Sleutel]:
    """De gebieden die met naam, soort en context alleen niet te onderscheiden zijn (twee woonplaatsen Hengelo: de
    dienst geeft een woonplaats nooit een context, area-types.ts:171). Die krijgen hun code erbij."""
    per_tekst: dict[tuple[str, str, str | None], set[Sleutel]] = {}
    for t in treffers:
        per_tekst.setdefault((t.label, t.type, t.context), set()).add(t.sleutel)
    return {sleutel for sleutels in per_tekst.values() if len(sleutels) > 1 for sleutel in sleutels}


def treffer_tekst(treffer: Treffer, dubbel: Collection[Sleutel] = ()) -> str:
    """Naam, soort en context: "Centrum (wijk, Utrecht)"; voor een gebied in `dubbel` ook de code van de dienst:
    "Hengelo (woonplaats, 1735)". Zo zijn gelijknamige gebieden te onderscheiden."""
    delen = [soort_tekst(treffer.type)]
    if treffer.context:
        delen.append(treffer.context)
    if treffer.sleutel in dubbel and treffer.ref.strip() and treffer.ref != treffer.label:
        delen.append(treffer.ref)
    return f"{treffer.label} ({', '.join(delen)})"


def samenvatting(gekozen: Sequence[Treffer], dubbel: Collection[Sleutel] = ()) -> str:
    """Wat er bij Aanmaken weggaat, voor de regel "Gebied: …"."""
    if not gekozen:
        return NIETS_GEKOZEN
    if len(gekozen) == 1:
        return treffer_tekst(gekozen[0], dubbel)
    namen = [treffer_tekst(t, dubbel) for t in gekozen[:GENOEMD_MAX]]
    rest = len(gekozen) - len(namen)
    if rest > 0:
        lijst = ", ".join(namen) + " " + EN_ANDERE.format(aantal=rest)
    else:
        lijst = ", ".join(namen[:-1]) + " en " + namen[-1]
    return GEBIEDEN.format(aantal=len(gekozen), lijst=lijst)


def past(gekozen: Sequence[Treffer], opgeslagen: Collection[Sleutel] = ()) -> bool:
    """Neemt de dienst dit aantal aan? Hoogstens MAX_GEBIEDEN; meer alleen als het allemaal gebieden zijn die het
    project al had (`opgeslagen`, bij gebied aanpassen): de dienst weigert alleen groei boven de grens
    (`assertAreaLimits`, stack/lib/datacatalog/src/samenstellen/gebied.ts:41-50)."""
    if len(gekozen) <= MAX_GEBIEDEN:
        return True
    sleutels = {t.sleutel for t in gekozen}
    return len(sleutels) == len(gekozen) and sleutels <= set(opgeslagen)


def gebied(
    gekozen: Sequence[Treffer], dubbel: Collection[Sleutel] = (), opgeslagen: Collection[Sleutel] = ()
) -> Gebied:
    """Het gebied van een keuze, met de refs van de dienst ongewijzigd. Gooit GebiedFout zonder keuze of met meer
    gebieden dan de dienst aanneemt (zie `past`)."""
    if not gekozen:
        raise GebiedFout(NIETS_GEKOZEN_MELDING)
    if not past(gekozen, opgeslagen):
        raise GebiedFout(TE_VEEL_GEKOZEN)
    return Gebied({"kind": "areas", "areas": [t.als_ref() for t in gekozen]}, samenvatting(gekozen, dubbel))


def zoekfout_tekst(fout: BaseException) -> str:
    """Een Nederlandse zin na een mislukte zoekopdracht; met een `code` de tekst van de dienst, nooit de tekst van
    een onverwachte uitzondering."""
    if isinstance(fout, NotLoggedIn):
        return NIET_INGELOGD
    if not isinstance(fout, ApiError):
        return MISLUKT_IN_PLUGIN
    if fout.code == GEEN_BEVESTIGING:
        return ONVERWACHT
    if fout.status == 429:
        return EVEN_WACHTEN
    if fout.status == 0:
        return GEEN_VERBINDING
    if fout.status >= 500:
        return NIET_BESCHIKBAAR
    if fout.status == 403:
        return GEEN_RECHT
    tekst = fout.message.strip()
    if fout.code is not None and fout.code != "insufficient_scope" and tekst and not tekst.startswith(("{", "[")):
        return met_punt(tekst)
    if fout.status == 400:
        return ZOEKVRAAG_ONGELDIG
    return ONVERWACHT


def rust_s(fout: BaseException) -> int:
    """Na een 429 zoveel seconden geen zoekopdracht (Retry-After, anders RUST_S, nooit langer dan RUST_MAX_S);
    anders 0."""
    if not isinstance(fout, ApiError) or fout.status != 429:
        return 0
    wacht = fout.retry_after_s or RUST_S
    return min(max(wacht, 1), RUST_MAX_S)
