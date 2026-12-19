# SPDX-License-Identifier: GPL-2.0-or-later
"""Een entiteit uit een project loskoppelen (Mijn projecten, "Loskoppelen…"): de bevestiging met wat de catalogus
verlaat, en de zin na de voorvertoning en na het loskoppelen. Importeert bewust niets uit qgis.

Eerst de voorvertoning (`catalog.leaving`); lukt die niet, dan koppelt de plugin niet los. De bevestiging toont wat
de voorvertoning gaf. Verlaat er iets de catalogus, dan zegt ze dat die data ook voor collega's verdwijnt, en gaat
het loskoppelen met `confirmed`; verlaat er niets, dan zonder, zodat de dienst 409 `ENTITY_LEAVES_CATALOG` geeft als
de stand intussen veranderde in plaats van iets weg te halen dat de gebruiker niet zag.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from ..api.catalog import GEEN_BEVESTIGING, Project, kan_entiteit_zijn
from ..api.errors import ApiError, NotLoggedIn, OngeldigVerzoek
from ..auth.schrijfrecht import ACTIE_AFGEBROKEN, NietUitgevoerd
from .toevoegen import NIETS_GEWIJZIGD, Weigering, dienst_tekst, met_punt, projectlabel

ENTITY_LEAVES_CATALOG = "ENTITY_LEAVES_CATALOG"  # CATALOG_REFUSAL, stack/lib/dataset/src/dto/catalog-refusals.ts:38
MAX_IN_LIJST = 20

VRAAG = "{entiteit} loskoppelen van {project}?"
VERLAAT = (
    "Daarmee verlaat dit de catalogus van je organisatie:\n\n{lijst}\n\n"
    "Die data verdwijnt uit de database van je organisatie, ook voor je collega's, met de tabel."
)
# Leeg betekent: een ander project houdt haar, of ze hangt al niet (meer) aan dit project. Dus neutraal.
BLIJFT = (
    "Er verlaat niets de catalogus van je organisatie: er verdwijnt geen data uit de database. De entiteit gaat "
    "alleen uit dit project."
)
EN_NOG = "en nog {aantal}"
GELUKT = "{entiteit} is losgekoppeld van {project}."

NIETS_LOSGEKOPPELD = "Er is niets losgekoppeld."
VOORVERTONING_ONBRUIKBAAR = (
    "De plugin kon niet nagaan wat de catalogus verlaat: motomo gaf geen bruikbaar antwoord. " + NIETS_LOSGEKOPPELD
)
TE_VEEL = "motomo krijgt nu te veel verzoeken. Wacht even en probeer het opnieuw. " + NIETS_LOSGEKOPPELD
TE_VEEL_SCHRIJVEN = "motomo krijgt nu te veel verzoeken. Wacht even en probeer het opnieuw. " + NIETS_GEWIJZIGD
MISLUKT_IN_PLUGIN = "Loskoppelen is mislukt door een fout in de plugin (zie het logboek). " + NIETS_LOSGEKOPPELD
ONZEKER = (
    "Het is niet zeker of de entiteit is losgekoppeld: motomo gaf geen bruikbaar antwoord. Mijn projecten wordt "
    "ververst; kijk daar of ze er nog bij staat."
)
AFGEBROKEN = "Afgebroken. Of de entiteit is losgekoppeld, zie je in Mijn projecten."
VERANDERD = (
    "Intussen is er iets veranderd: nu zou dit de catalogus verlaten: {lijst}. Er is niets gewijzigd. Mijn projecten "
    "wordt ververst; probeer het opnieuw om te zien wat er verdwijnt."
)
VERANDERD_ZONDER_LIJST = (
    "Intussen is er iets veranderd: nu zou er data de catalogus verlaten. Er is niets gewijzigd. Mijn projecten wordt "
    "ververst; probeer het opnieuw om te zien wat er verdwijnt."
)
EIGEN_ZIN = {
    401: "motomo herkende je aanmelding niet.",
    403: "Je mag dit project niet wijzigen.",
    404: "Dit project of deze entiteit bestaat niet (meer).",
    409: "motomo kon de entiteit nu niet loskoppelen.",
}
GEWEIGERD = "motomo weigerde het loskoppelen (status {status})."


@dataclass(frozen=True)
class Bevestiging:
    vraag: str
    uitleg: str
    verlaat: bool  # er verlaat iets de catalogus: loskoppelen met `confirmed`


def _naam(entiteit: str, titels: Mapping[str, str]) -> str:
    return titels.get(entiteit) or entiteit


def _lijst(namen: tuple[str, ...], titels: Mapping[str, str]) -> str:
    regels = [f"• {titels[n]} ({n})" if titels.get(n) and titels[n] != n else f"• {n}" for n in namen[:MAX_IN_LIJST]]
    if len(namen) > MAX_IN_LIJST:
        regels.append("• " + EN_NOG.format(aantal=len(namen) - MAX_IN_LIJST))
    return "\n".join(regels)


def bevestiging(project: Project, entiteit: str, verlaat: tuple[str, ...], titels: Mapping[str, str]) -> Bevestiging:
    """De tekst van het bevestigingsvenster, uit wat de voorvertoning gaf. Platte tekst: titels komen van de dienst."""
    vraag = VRAAG.format(entiteit=_naam(entiteit, titels), project=projectlabel(project))
    if not verlaat:
        return Bevestiging(vraag, BLIJFT, False)
    return Bevestiging(vraag, VERLAAT.format(lijst=_lijst(verlaat, titels)), True)


def gelukt_tekst(project: Project, entiteit: str, titels: Mapping[str, str]) -> str:
    return GELUKT.format(entiteit=_naam(entiteit, titels), project=projectlabel(project))


def voorvertoning_mislukt(fout: BaseException) -> str:
    """De zin als de voorvertoning niet lukte; dan is er niets losgekoppeld. Zoals bij toevoegen: de tekst van de
    dienst alleen met een vaste code, anders een eigen zin; nooit de tekst van een onverwachte uitzondering."""
    if isinstance(fout, (NotLoggedIn, OngeldigVerzoek)):
        return fout.message
    if not isinstance(fout, ApiError) or fout.status == 0 or fout.status >= 500 or fout.status < 400:
        return VOORVERTONING_ONBRUIKBAAR
    if fout.status == 429:
        return TE_VEEL
    return met_punt(dienst_tekst(fout, EIGEN_ZIN, GEWEIGERD)) + " " + NIETS_LOSGEKOPPELD


def weigering(fout: BaseException) -> Weigering:
    """De zin na een mislukt (of onbekend) loskoppelen. `onzeker`: misschien is ze wel losgekoppeld."""
    if isinstance(fout, NietUitgevoerd):
        if fout.message == ACTIE_AFGEBROKEN:
            return Weigering(AFGEBROKEN, onzeker=True)
        return Weigering(fout.message)
    if isinstance(fout, (NotLoggedIn, OngeldigVerzoek)):
        return Weigering(fout.message)
    if not isinstance(fout, ApiError):
        return Weigering(ONZEKER, onzeker=True)
    if fout.status == 0 or fout.status >= 500 or fout.status < 400 or fout.code == GEEN_BEVESTIGING:
        return Weigering(ONZEKER, onzeker=True)
    if fout.status == 429:
        return Weigering(TE_VEEL_SCHRIJVEN)
    if fout.code == ENTITY_LEAVES_CATALOG:
        namen = fout.details.get("entities")
        if isinstance(namen, list) and namen and all(isinstance(n, str) and kan_entiteit_zijn(n) for n in namen):
            return Weigering(VERANDERD.format(lijst=", ".join(namen[:MAX_IN_LIJST])))
        return Weigering(VERANDERD_ZONDER_LIJST)
    return Weigering(met_punt(dienst_tekst(fout, EIGEN_ZIN, GEWEIGERD)) + " " + NIETS_GEWIJZIGD)


def bereikte_de_dienst(fout: BaseException | None) -> bool:
    """Kan het loskoppelen de stand hebben veranderd, of zegt de dienst iets over de stand? Dan ververst Mijn projecten.
    Niet na Annuleren in het toestemmingsvenster, zonder sessie of bij een id dat de plugin niet stuurt."""
    if isinstance(fout, NietUitgevoerd):
        return fout.message == ACTIE_AFGEBROKEN
    return not isinstance(fout, (NotLoggedIn, OngeldigVerzoek))
