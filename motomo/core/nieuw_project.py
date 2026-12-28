# SPDX-License-Identifier: GPL-2.0-or-later
"""Een nieuw project maken (Mijn projecten, "Nieuw project…", #4426): de controle van naam, omschrijving en gebied
vóór het verzoek, het lichaam van `POST /org-catalog/projects` en de zin na de aanroep. Importeert bewust niets uit
qgis; de vorm uit QGIS (kaartbeeld, geselecteerde vlakken) maakt core/vorm_uit_qgis.py, en geeft die hier aan `vorm`.

Een gebied is een `Gebied`: het veld `area` zoals de dienst het aanneemt (`Bounds`, stack/lib/dataset/src/base.ts:49-61)
met een korte beschrijving voor de gebruiker. Een eigen vorm (`kind: "shape"`) maakt `vorm`; een gebied uit een lijst
(#4429) wordt een `Gebied` met `kind: "areas"` en gaat langs dezelfde `invoer` en `lichaam`.

De grenzen zijn die van de dienst, nooit ruimer: hooguit 40.000 posities (`SHAPE_MAX_PASTE_POSITIONS`,
stack/lib/dataset/src/org-catalog.ts:57-60), en een lichaam van hooguit 900 kB, de plakgrens van de web-app
(`SHAPE_MAX_TEXT_BYTES`, shape.ts:7-12) onder de JSON-limiet van 1 MB van de backend (main.ts:61). Een vorm daarboven
vereenvoudigt de gebruiker zelf: de plugin verandert het gebied niet stil.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from ..api.catalog import GEEN_BEVESTIGING
from ..api.client import json_lichaam
from ..api.errors import ApiError, NotLoggedIn, OngeldigVerzoek
from ..auth.schrijfrecht import ACTIE_AFGEBROKEN, NietUitgevoerd
from .toevoegen import ABONNEMENT_CODES, ANDERE_CODES, Weigering, dienst_tekst, met_punt

NAAM_MAX = 120  # PROJECT_NAME_MAX, stack/lib/datacatalog/src/samenstellen/project.ts:7
OMSCHRIJVING_MAX = 500  # PROJECT_DESCRIPTION_MAX, project.ts:10
MAX_PUNTEN = 40_000  # SHAPE_MAX_PASTE_POSITIONS, stack/lib/dataset/src/shape.ts:12
MAX_BYTES = 900_000  # SHAPE_MAX_TEXT_BYTES, shape.ts:10
DECIMALEN = 6  # zo slaat de dienst de vorm op (`normalizeShape`, shape.ts:103-111)
MIN_RING = 4  # MIN_RING_POSITIONS, shape.ts:33

NAAM_ONTBREEKT = "Geef het project een naam."
NAAM_TE_LANG = f"De naam is te lang: hooguit {NAAM_MAX} tekens."
OMSCHRIJVING_TE_LANG = f"De omschrijving is te lang: hooguit {OMSCHRIJVING_MAX} tekens."
GEEN_VLAK = "Dit gebied is geen vlak. Alleen vlakken (polygonen) kunnen het gebied van een project zijn."
LEEG = "Dit gebied is leeg: er blijft geen vlak over. Kies een ander gebied."
GEEN_OPPERVLAK = "Dit gebied heeft geen oppervlak. Kies een ander gebied."
BUITEN_WGS84 = (
    "Dit gebied ligt (deels) buiten het bereik van WGS84 (lengte -180 tot 180, breedte -90 tot 90) en kan dus geen "
    "gebied van een project zijn. Kies een kleiner gebied."
)
TE_VEEL_PUNTEN = (
    "Deze vorm heeft {punten} punten; motomo neemt er hooguit {max} aan. Vereenvoudig de vlakken eerst (minder "
    "punten), of kies minder vlakken."
)
TE_GROOT = (
    "Deze vorm is te groot om te versturen (meer dan 900 kB). Vereenvoudig de vlakken eerst (minder punten), of kies "
    "minder vlakken."
)

NIETS_AANGEMAAKT = "Er is geen project aangemaakt."
ONZEKER = (
    "Het is niet zeker of het project is aangemaakt: motomo gaf geen bruikbaar antwoord. Kijk eerst in Mijn projecten "
    "of het er staat (staat het er nog niet, klik dan over een paar seconden op Vernieuwen) voordat je het opnieuw "
    "probeert; anders kan het project er twee keer komen."
)
AFGEBROKEN = "Afgebroken. Of het project is aangemaakt, zie je in Mijn projecten."
TE_VEEL = "motomo krijgt nu te veel verzoeken. Wacht even en probeer het opnieuw. " + NIETS_AANGEMAAKT
MISLUKT_IN_PLUGIN = "Het project maken is mislukt door een fout in de plugin (zie het logboek). " + NIETS_AANGEMAAKT
GELUKT = "Project {naam} is aangemaakt, met als gebied {gebied}. Voeg er entiteiten aan toe vanuit het Register."
EIGEN_ZIN = {
    400: "motomo nam de naam, de omschrijving of het gebied niet aan.",
    401: "motomo herkende je aanmelding niet.",
    402: "Je abonnement laat dit project niet toe.",
    403: "Je mag in deze organisatie geen project maken.",
    409: "motomo kon het project nu niet maken.",
    413: "Het gebied is te groot voor motomo. Vereenvoudig de vorm eerst.",
    422: "motomo nam dit gebied niet aan.",
}
GEWEIGERD = "motomo weigerde het project (status {status})."
# Een 503 met deze codes komt uit het voorbereiden van het gebied, vóór de transactie van het project: er is zeker
# niets gemaakt (`project-area-refs.service.ts:50` en `project-shape-capture.ts:61`, via `prepareArea` in
# catalog-projects.service.ts). Elke andere 5xx is onzeker.
VOOR_DE_TRANSACTIE = frozenset({"AREA_UNAVAILABLE", "shape_unavailable"})


class GebiedFout(Exception):
    """Het verzoek gaat niet de deur uit: naam, omschrijving of gebied neemt de dienst niet aan. De tekst is voor de
    gebruiker; er is niets verstuurd."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message

    def __str__(self) -> str:
        return self.message


@dataclass(frozen=True)
class Gebied:
    area: dict  # het veld `area` van het verzoek
    beschrijving: str  # "het kaartbeeld", "3 vlakken uit Gemeenten"
    km2: float | None = None
    punten: int | None = None

    @property
    def tekst(self) -> str:
        return self.beschrijving if self.km2 is None else f"{self.beschrijving} (ongeveer {km2_tekst(self.km2)})"


@dataclass(frozen=True)
class Invoer:
    naam: str
    omschrijving: str | None
    gebied: Gebied


def km2_tekst(km2: float) -> str:
    """Het oppervlak in de Nederlandse notatie, met meer cijfers naarmate het kleiner is."""
    if km2 >= 100:
        tekst = f"{round(km2):,}".replace(",", ".")
    elif km2 >= 1:
        tekst = f"{km2:.1f}".replace(".", ",")
    elif km2 >= 0.01:
        tekst = f"{km2:.2f}".replace(".", ",")
    else:
        tekst = f"{km2:.3f}".replace(".", ",")
    return tekst + " km²"


def _getal(waarde: Any) -> bool:
    return isinstance(waarde, (int, float)) and not isinstance(waarde, bool) and math.isfinite(waarde)


def _ring(punten: Any) -> list[list[float]] | None:
    """De ring op zes decimalen, zonder hoogte en zonder herhaalde punten; None als hij te klein wordt. Gooit
    GebiedFout bij een positie die geen getallenpaar is of buiten WGS84 ligt."""
    if not isinstance(punten, list):
        raise GebiedFout(GEEN_VLAK)
    ring: list[list[float]] = []
    for punt in punten:
        if not isinstance(punt, (list, tuple)) or len(punt) < 2 or not (_getal(punt[0]) and _getal(punt[1])):
            raise GebiedFout(GEEN_VLAK)
        lon, lat = round(float(punt[0]), DECIMALEN), round(float(punt[1]), DECIMALEN)
        if abs(lon) > 180 or abs(lat) > 90:
            raise GebiedFout(BUITEN_WGS84)
        if ring and abs(lon - ring[-1][0]) > 180:
            # Over de datumgrens, of een kaartbeeld breder dan de wereld dat bij het omrekenen omsloeg.
            raise GebiedFout(BUITEN_WGS84)
        if not ring or ring[-1] != [lon, lat]:
            ring.append([lon, lat])
    if ring and ring[0] != ring[-1]:
        ring.append(list(ring[0]))
    return ring if len(ring) >= MIN_RING else None


def _polygoon(ringen: Any) -> list[list[list[float]]] | None:
    if not isinstance(ringen, list) or not ringen:
        raise GebiedFout(GEEN_VLAK)
    buiten = _ring(ringen[0])
    if buiten is None:
        return None  # het hele vlak valt weg; zijn gaten dan ook
    gaten = [r for r in (_ring(g) for g in ringen[1:]) if r is not None]
    return [buiten, *gaten]


def vorm(geometrie: Any, beschrijving: str, km2: float) -> Gebied:
    """Een GeoJSON-Polygon of -MultiPolygon in WGS84 als eigen vorm, zoals de dienst hem opslaat. `km2` is het
    oppervlak, ellipsoïdisch gemeten door de aanroeper. Gooit GebiedFout als de dienst hem niet zou aannemen."""
    soort = geometrie.get("type") if isinstance(geometrie, dict) else None
    coordinaten = geometrie.get("coordinates") if isinstance(geometrie, dict) else None
    if soort == "Polygon":
        delen = [coordinaten]
    elif soort == "MultiPolygon" and isinstance(coordinaten, list):
        delen = coordinaten
    else:
        raise GebiedFout(GEEN_VLAK)
    polygonen = [p for p in (_polygoon(d) for d in delen) if p is not None]
    if not polygonen:
        raise GebiedFout(LEEG)
    if not _getal(km2) or km2 <= 0:
        raise GebiedFout(GEEN_OPPERVLAK)
    punten = sum(len(ring) for polygoon in polygonen for ring in polygoon)
    if punten > MAX_PUNTEN:
        raise GebiedFout(TE_VEEL_PUNTEN.format(punten=_duizendtal(punten), max=_duizendtal(MAX_PUNTEN)))
    if len(polygonen) == 1:
        uit: dict = {"type": "Polygon", "coordinates": polygonen[0]}
    else:
        uit = {"type": "MultiPolygon", "coordinates": polygonen}
    return Gebied({"kind": "shape", "geometry": uit}, beschrijving, km2, punten)


def _duizendtal(n: int) -> str:
    return f"{n:,}".replace(",", ".")


def _utf16_lengte(tekst: str) -> int:
    """De lengte zoals de dienst (JavaScript) hem telt: in UTF-16-eenheden."""
    return len(tekst.encode("utf-16-le")) // 2


def invoer(naam: str, omschrijving: str, gebied: Gebied) -> Invoer:
    """Naam en omschrijving getrimd en getoetst zoals de dienst (`parseProjectInput`), en het hele lichaam onder de
    grens op de grootte. Een lege omschrijving gaat niet mee. Gooit GebiedFout."""
    naam = naam.strip()
    if not naam:
        raise GebiedFout(NAAM_ONTBREEKT)
    if _utf16_lengte(naam) > NAAM_MAX:
        raise GebiedFout(NAAM_TE_LANG)
    tekst = omschrijving.strip()
    if _utf16_lengte(tekst) > OMSCHRIJVING_MAX:
        raise GebiedFout(OMSCHRIJVING_TE_LANG)
    uitkomst = Invoer(naam, tekst or None, gebied)
    if len(json_lichaam(lichaam(uitkomst))) > MAX_BYTES:
        raise GebiedFout(TE_GROOT)
    return uitkomst


def lichaam(invoer: Invoer) -> dict:
    """Het lichaam van `POST /org-catalog/projects`: alleen de velden die de route kent."""
    data: dict = {"name": invoer.naam, "area": invoer.gebied.area}
    if invoer.omschrijving is not None:
        data["description"] = invoer.omschrijving
    return data


def gelukt_tekst(naam: str, gebied: Gebied) -> str:
    return GELUKT.format(naam=naam, gebied=gebied.tekst)


def weigering(fout: BaseException) -> Weigering:
    """De zin na een mislukt (of onbekend) aanmaken. `onzeker`: misschien is het project er wel; dan ververst Mijn
    projecten en probeert de plugin het niet opnieuw. Zoals bij toevoegen: de tekst van de dienst alleen met een vaste
    code, anders een eigen zin per status; nooit de tekst van een onverwachte uitzondering."""
    if isinstance(fout, NietUitgevoerd):
        if fout.message == ACTIE_AFGEBROKEN:
            return Weigering(AFGEBROKEN, onzeker=True)
        return Weigering(fout.message)
    if isinstance(fout, (NotLoggedIn, OngeldigVerzoek, GebiedFout)):
        return Weigering(fout.message)
    if not isinstance(fout, ApiError):
        return Weigering(ONZEKER, onzeker=True)
    voor_de_transactie = fout.status == 503 and fout.code in VOOR_DE_TRANSACTIE
    if fout.status == 0 or (fout.status >= 500 and not voor_de_transactie) or fout.status < 400:
        return Weigering(ONZEKER, onzeker=True)
    if fout.code == GEEN_BEVESTIGING:
        return Weigering(ONZEKER, onzeker=True)
    if fout.status == 429:
        return Weigering(TE_VEEL)
    if fout.code in ABONNEMENT_CODES:
        abonnement = True
    elif fout.code in ANDERE_CODES:
        abonnement = False
    else:
        abonnement = fout.status == 402
    return Weigering(met_punt(dienst_tekst(fout, EIGEN_ZIN, GEWEIGERD)) + " " + NIETS_AANGEMAAKT, abonnement=abonnement)


def bereikte_de_dienst(fout: BaseException | None) -> bool:
    """Kan het aanmaken de stand hebben veranderd? Dan ververst Mijn projecten. Niet na Annuleren in het
    toestemmingsvenster, zonder sessie, of bij een verzoek dat de plugin niet verstuurde."""
    if isinstance(fout, NietUitgevoerd):
        return fout.message == ACTIE_AFGEBROKEN
    if fout is None:
        return True
    if isinstance(fout, (NotLoggedIn, OngeldigVerzoek, GebiedFout)):
        return False
    return weigering(fout).onzeker
