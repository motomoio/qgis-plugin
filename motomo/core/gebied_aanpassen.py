# SPDX-License-Identifier: GPL-2.0-or-later
"""Het gebied van een project aanpassen (Mijn projecten, "Gebied aanpassen…", #4427): het huidige gebied in woorden,
het lichaam, de gevolgen uit de proefstand, de bevestiging als er data verdwijnt, de controle vlak voor het opslaan
en de zinnen na een weigering. Importeert bewust niets uit qgis; het venster staat in ui/gebied_aanpassen_venster.py.

Proefstand en opslaan krijgen hetzelfde lichaam `{"area": ...}` (`CatalogProjectPatchDto`,
`project-area-preview.controller.ts:13`). De plugin legt het één keer vast, bij de proefstand, en stuurt bij het
opslaan precies die bytes. Het opslaan (`PATCH`) kent geen bevestigingsvlag en toetst niet opnieuw wat er verdwijnt
(`catalog-project-actions.ts:93-117`); alleen een gelijktijdige wijziging van een ongewijzigd gebied geeft 409
`AREA_CHANGED` (`catalog-projects.service.ts:224-228`). Daarom vraagt de plugin vlak voor het opslaan, in dezelfde
taak, de proefstand nog eens met dezelfde bytes: is die anders dan wat de gebruiker zag, dan slaat hij niet op.

Over de proefstand (`stack/lib/dataset/src/dto/area-preview.ts`): `loses` is voorzichtig (bij twijfel waar, zonder
kaart berekend). Een vlak dat met een andere jaargang terugkomt telt als verlies, en bij een gewijzigd gebied haalt
de dienst élk vlak opnieuw op in de nieuwste jaargang (motomoio/core#4443): ook wie alleen toevoegt, kan dus "kan
verdwijnen" zien. `fits` is onder `BILLING_MODE` `off` en `log` altijd waar.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from ..api import catalog
from ..api.catalog import GEEN_BEVESTIGING, Proefstand, Project
from ..api.client import ApiClient, json_lichaam
from ..api.errors import ApiError, NotLoggedIn, OngeldigVerzoek
from ..api.gebieden import SOORTEN, Treffer
from ..auth.schrijfrecht import ACTIE_AFGEBROKEN, NietUitgevoerd
from . import gebied_zoeken as gz
from .nieuw_project import MAX_BYTES, TE_GROOT, VOOR_DE_TRANSACTIE, Gebied, GebiedFout, km2_tekst
from .toevoegen import ABONNEMENT_CODES, NIETS_GEWIJZIGD, dienst_tekst, met_punt, projectlabel

MAX_IN_LIJST = 20
REF_VELDEN = frozenset({"type", "ref", "label", "context", "vintage"})  # areaRefSchema, base.ts:40-46

# -- het huidige gebied --
HEEL_NEDERLAND = "heel Nederland (geen grens)"
EIGEN_VORM = "een eigen vorm"
CIRKEL = "een cirkel van {afstand}"
CIRKEL_ROND = "een cirkel van {afstand} rond {punt}"
ONBEKEND = "een gebied dat de plugin niet kan lezen"
VLAKKEN_ONLEESBAAR = "{aantal} gebieden, die de plugin niet allemaal kan lezen"
LIJST_INGEVULD = (
    "De gebieden van het project staan hieronder in de lijst. Haal er weg of zoek er bij, en bekijk dan de gevolgen."
)
KIES_NIEUW = (
    "Dit gebied kan de plugin niet terugzetten als kaartbeeld, selectie of lijst. Kies hieronder een nieuw gebied; "
    "zonder nieuwe keuze verandert er niets."
)
NIET_GETROUW = (
    "De plugin kan de gebieden van dit project niet precies overnemen, dus staan ze niet in de lijst. Kies hieronder "
    "een nieuw gebied; zonder nieuwe keuze verandert er niets."
)

# -- de gevolgen --
GEEN_VERANDERING = "Dit is het gebied dat het project nu al heeft. Er verandert niets, dus opslaan is niet nodig."
PAST = "Volgens motomo past dit in de database van je abonnement."
PAST_NIET = "Dit gebied past niet: {reden} Opslaan kan daarom niet."
GEEN_ENTITEITEN = "Het project heeft geen entiteiten: er verandert geen data."
GERAAKT = "Dit raakt {aantal}:"
EEN_ENTITEIT = "1 entiteit"
ENTITEITEN = "{aantal} entiteiten"
VERLIEST_EN_KRIJGT = "er kan data verdwijnen en er kan data bijkomen"
VERLIEST = "er kan data verdwijnen"
KRIJGT = "er kan data bijkomen"
VERANDERT = "het geleverde gebied verandert"
EN_NOG = "en nog {aantal}"
NIETS_WEG = "Er verdwijnt geen data uit de database."
WAARSCHUWING = "Let op: van {lijst} kan data uit de database van je organisatie verdwijnen, ook voor je collega's."
TWIJFEL = (
    "motomo rekent dit uit zonder kaart en zegt bij twijfel dat er data kan verdwijnen. Dat geldt ook als je alleen "
    "gebieden toevoegt: motomo haalt dan de grenzen van alle gebieden opnieuw op, in de nieuwste jaargang."
)
BEKIJK_EERST = "Bekijk de gevolgen van dit gebied voordat je opslaat."
BEKIJKEN = "De gevolgen worden bekeken…"

# -- de bevestiging --
BEVESTIG = (
    "Gebied van {project} aanpassen?\n\n"
    "Daarbij kan data van deze entiteiten uit de database van je organisatie verdwijnen, ook voor je collega's:\n\n"
    "{lijst}\n\n"
    "Wil je het gebied toch opslaan?"
)

# -- na de proefstand of het opslaan --
ZONDER_PROEFSTAND = "Zonder de gevolgen kan de plugin het gebied niet opslaan."
PROEF_GEEN_VERBINDING = "De gevolgen bekijken lukt nu niet: er is geen verbinding met motomo."
PROEF_ONBRUIKBAAR = "De gevolgen bekijken is mislukt: motomo gaf geen bruikbaar antwoord."
PROEF_STORING = "motomo kon de gevolgen nu niet nagaan. Probeer het straks opnieuw."
PROEF_TE_VEEL = "motomo krijgt nu te veel verzoeken. Wacht even en bekijk de gevolgen opnieuw."
PROEF_IN_PLUGIN = "De gevolgen bekijken is mislukt door een fout in de plugin (zie het logboek)."
VERANDERD = (
    "Intussen is er iets veranderd in de catalogus of het gebied van het project: de gevolgen kloppen niet meer. Er "
    "is niets gewijzigd. Bekijk de gevolgen opnieuw."
)
CONTROLE_MISLUKT = (
    "Vlak voor het opslaan kon de plugin niet nagaan of de gevolgen nog kloppen: {reden} Er is niets gewijzigd. "
    "Bekijk de gevolgen opnieuw."
)
ONZEKER = (
    "Het is niet zeker of het gebied is aangepast: motomo gaf geen bruikbaar antwoord. Mijn projecten wordt "
    "ververst; kijk daar welk gebied het project nu heeft voordat je het opnieuw probeert."
)
AFGEBROKEN = "Afgebroken. Welk gebied het project nu heeft, zie je in Mijn projecten."
TE_VEEL = "motomo krijgt nu te veel verzoeken. Wacht even en probeer het opnieuw. " + NIETS_GEWIJZIGD
MISLUKT_IN_PLUGIN = "Gebied aanpassen is mislukt door een fout in de plugin (zie het logboek). " + NIETS_GEWIJZIGD
NA_VERSTUREN_MISLUKT = (
    "Er ging iets mis in de plugin (zie het logboek). Mijn projecten wordt ververst; kijk daar welk gebied het "
    "project nu heeft."
)
GELUKT = "Het gebied van {project} is nu {gebied}. Hoe ver de levering is, zie je in Mijn projecten."
EIGEN_ZIN = {
    400: "motomo nam dit gebied niet aan.",
    401: "motomo herkende je aanmelding niet.",
    402: "Je abonnement laat dit gebied niet toe.",
    403: "Je mag dit project niet wijzigen.",
    404: "Dit project bestaat niet (meer).",
    409: "motomo kon het gebied nu niet aanpassen.",
    413: "Het gebied is te groot voor motomo. Vereenvoudig de vorm eerst.",
    422: "motomo nam dit gebied niet aan.",
}
GEWEIGERD = "motomo weigerde het gebied (status {status})."


class StandVeranderd(Exception):
    """De controle vlak voor het opslaan gaf een andere proefstand dan de gebruiker zag; er is niets opgeslagen."""

    def __init__(self, nu: Proefstand | None = None):
        super().__init__("de proefstand is veranderd")
        self.nu = nu


class ControleMislukt(Exception):
    """De controle vlak voor het opslaan lukte niet; er is niets opgeslagen. `oorzaak` voor de zin; nooit in een log."""

    def __init__(self, oorzaak: BaseException):
        super().__init__("de controle vlak voor het opslaan is mislukt")
        self.oorzaak = oorzaak


@dataclass(frozen=True)
class Huidig:
    """Het gebied dat het project nu heeft: `tekst` in woorden, `refs` als de lijst het precies kan overnemen
    (anders None), en `uitleg` voor onder de tekst."""

    tekst: str
    refs: tuple[Treffer, ...] | None
    uitleg: str


@dataclass(frozen=True)
class Gevolgen:
    tekst: str
    waarschuwing: str  # leeg als er niets verdwijnt
    kan_opslaan: bool
    abonnement: bool  # toon de knop naar de abonnementspagina


@dataclass(frozen=True)
class Uitkomst:
    tekst: str
    onzeker: bool = False  # misschien is het gebied wel aangepast: venster dicht, Mijn projecten verversen
    abonnement: bool = False
    vervallen: bool = False  # de stand veranderde: de gevolgen moeten opnieuw bekeken worden


# -- het huidige gebied --------------------------------------------------------------------------------------------


def _tekst(waarde: object) -> bool:
    return isinstance(waarde, str) and bool(waarde)


def opgeslagen_ref(rauw: object) -> Treffer | None:
    """Een vlak van het opgeslagen gebied als treffer, alleen als het precies zo terug kan: geen veld dat de plugin niet
    kent, elk veld zoals het schema het eist. Zonder de grenzen op lengte: die gelden alleen voor nieuwe vlakken."""
    if not isinstance(rauw, dict) or not set(rauw) <= REF_VELDEN:
        return None
    if rauw.get("type") not in SOORTEN or not (_tekst(rauw.get("ref")) and _tekst(rauw.get("label"))):
        return None
    if any(veld in rauw and not _tekst(rauw[veld]) for veld in ("context", "vintage")):
        return None
    return Treffer(rauw["type"], rauw["ref"], rauw["label"], rauw.get("context"), rauw.get("vintage"))


def _afstand(meters: float) -> str:
    if meters >= 1000:
        km = meters / 1000
        return (f"{km:.0f}" if km == int(km) else f"{km:.1f}".replace(".", ",")) + " km"
    return f"{meters:.0f} m"


def huidig(project: Project) -> Huidig:
    gebied = project.area if isinstance(project.area, dict) else {}
    soort = gebied.get("kind")
    if soort == "none" or (soort == "areas" and gebied.get("areas") == []):
        return Huidig(HEEL_NEDERLAND, None, KIES_NIEUW)
    if soort == "shape":
        tekst = EIGEN_VORM if project.shape_km2 is None else f"{EIGEN_VORM} (ongeveer {km2_tekst(project.shape_km2)})"
        return Huidig(tekst, None, KIES_NIEUW)
    meters = gebied.get("meters")
    if soort == "radius" and isinstance(meters, (int, float)) and not isinstance(meters, bool) and meters > 0:
        punt = gebied.get("pointLabel")
        if _tekst(punt) and punt.strip():
            return Huidig(CIRKEL_ROND.format(afstand=_afstand(meters), punt=punt.strip()), None, KIES_NIEUW)
        return Huidig(CIRKEL.format(afstand=_afstand(meters)), None, KIES_NIEUW)
    rauw = gebied.get("areas")
    if soort != "areas" or not isinstance(rauw, list):
        return Huidig(ONBEKEND, None, KIES_NIEUW)
    refs = [opgeslagen_ref(r) for r in rauw]
    if any(r is None for r in refs) or len({r.sleutel for r in refs}) != len(refs):  # type: ignore[union-attr]
        return Huidig(VLAKKEN_ONLEESBAAR.format(aantal=len(rauw)), None, NIET_GETROUW)
    treffers = tuple(refs)  # type: ignore[arg-type]
    return Huidig(gz.samenvatting(treffers, gz.dubbele(treffers)), treffers, LIJST_INGEVULD)


# -- het lichaam -----------------------------------------------------------------------------------------------------


def lichaam(gebied: Gebied) -> bytes:
    """Het lichaam van proefstand en opslaan: alleen `area`, als compacte JSON. Eén keer gemaakt, bij de proefstand;
    het opslaan stuurt deze bytes. Gooit GebiedFout boven de grens op de grootte."""
    data = json_lichaam({"area": gebied.area})
    if len(data) > MAX_BYTES:
        raise GebiedFout(TE_GROOT)
    return data


# -- de gevolgen -----------------------------------------------------------------------------------------------------


def _naam(entiteit: str, titels: Mapping[str, str]) -> str:
    titel = titels.get(entiteit)
    return f"{titel} ({entiteit})" if titel and titel != entiteit else entiteit


def _regels(regels: list[str]) -> str:
    getoond = regels[:MAX_IN_LIJST]
    if len(regels) > MAX_IN_LIJST:
        getoond.append(EN_NOG.format(aantal=len(regels) - MAX_IN_LIJST))
    return "\n".join("• " + r for r in getoond)


def _wat(verlies: bool, winst: bool) -> str:
    if verlies and winst:
        return VERLIEST_EN_KRIJGT
    if verlies:
        return VERLIEST
    return KRIJGT if winst else VERANDERT


def gevolgen(stand: Proefstand, titels: Mapping[str, str]) -> Gevolgen:
    """Wat het venster na de proefstand toont. Namen zijn platte tekst: het venster zet ze nooit als HTML."""
    if not stand.changed:
        return Gevolgen(GEEN_VERANDERING, "", False, False)
    if not stand.fits:
        reden = met_punt((stand.refusal_message or "").strip())
        return Gevolgen(PAST_NIET.format(reden=reden), "", False, True)
    if not stand.entities:
        return Gevolgen(f"{GEEN_ENTITEITEN}\n\n{PAST}", "", True, False)
    aantal = EEN_ENTITEIT if len(stand.entities) == 1 else ENTITEITEN.format(aantal=len(stand.entities))
    regels = _regels([f"{_naam(g.entity, titels)}: {_wat(g.loses, g.gains)}" for g in stand.entities])
    delen = [GERAAKT.format(aantal=aantal), regels, "", PAST]
    if not stand.loses:
        return Gevolgen("\n".join([*delen, NIETS_WEG]), "", True, False)
    namen = [_naam(n, titels) for n in stand.verdwijnt]
    lijst = ", ".join(namen[:MAX_IN_LIJST]) + (
        f" {EN_NOG.format(aantal=len(namen) - MAX_IN_LIJST)}" if len(namen) > MAX_IN_LIJST else ""
    )
    return Gevolgen("\n".join(delen), WAARSCHUWING.format(lijst=lijst) + "\n\n" + TWIJFEL, True, False)


def bevestiging(project: Project, stand: Proefstand, titels: Mapping[str, str]) -> str:
    """De tekst van de bevestiging als er data verdwijnt: de entiteiten bij naam en wie het raakt. Platte tekst."""
    lijst = _regels([_naam(n, titels) for n in stand.verdwijnt])
    return BEVESTIG.format(project=projectlabel(project), lijst=lijst)


# -- de controle vlak voor het opslaan -------------------------------------------------------------------------------


def opslaan(client: ApiClient, project_id: str, data: bytes, getoond: Proefstand) -> Project:
    """In een werkthread: eerst de proefstand nog eens met dezelfde bytes; alleen als die gelijk is aan wat de
    gebruiker zag, het opslaan met diezelfde bytes. Anders StandVeranderd of ControleMislukt, en is er niets
    verstuurd dat iets wijzigt. Het venster tussen de twee aanroepen is niet dicht te krijgen zonder hulp van de dienst
    (zie de moduletekst), maar is zo klein als het kan."""
    try:
        nu = catalog.area_preview(client, project_id, data)
    except NotLoggedIn:
        raise
    except Exception as fout:
        raise ControleMislukt(fout) from None
    if nu != getoond:
        raise StandVeranderd(nu)
    return catalog.patch_area(client, project_id, data)


# -- de zinnen -------------------------------------------------------------------------------------------------------


def _proef_reden(fout: BaseException) -> str:
    if isinstance(fout, (NotLoggedIn, OngeldigVerzoek, GebiedFout)):
        return met_punt(fout.message)
    if not isinstance(fout, ApiError):
        return PROEF_IN_PLUGIN
    if fout.status == 0:
        return PROEF_GEEN_VERBINDING
    if fout.code == GEEN_BEVESTIGING or fout.status < 400:
        return PROEF_ONBRUIKBAAR
    if fout.status == 429:
        return PROEF_TE_VEEL
    if fout.status >= 500:
        return met_punt(dienst_tekst(fout, {}, PROEF_STORING)) if fout.code is not None else PROEF_STORING
    return met_punt(dienst_tekst(fout, EIGEN_ZIN, GEWEIGERD))


def proef_mislukt(fout: BaseException) -> str:
    """De zin als de proefstand niet lukte; dan kan er niet worden opgeslagen. De tekst van de dienst alleen met een
    vaste code; nooit de tekst van een onverwachte uitzondering."""
    return f"{_proef_reden(fout)} {ZONDER_PROEFSTAND}"


def weigering(fout: BaseException) -> Uitkomst:
    """De zin na een mislukt (of onbekend) opslaan. `onzeker`: misschien is het gebied wel aangepast; dan sluit het
    venster, ververst Mijn projecten en probeert de plugin het niet opnieuw. Zoals bij een nieuw project: een 5xx is
    onzeker, behalve de 503 van het voorbereiden van het gebied (vóór de transactie)."""
    if isinstance(fout, StandVeranderd):
        return Uitkomst(VERANDERD, vervallen=True)
    if isinstance(fout, ControleMislukt):
        return Uitkomst(CONTROLE_MISLUKT.format(reden=_proef_reden(fout.oorzaak)), vervallen=True)
    if isinstance(fout, NietUitgevoerd):
        if fout.message == ACTIE_AFGEBROKEN:
            return Uitkomst(AFGEBROKEN, onzeker=True)
        return Uitkomst(fout.message)
    if isinstance(fout, (NotLoggedIn, OngeldigVerzoek, GebiedFout)):
        return Uitkomst(fout.message)
    if not isinstance(fout, ApiError):
        return Uitkomst(ONZEKER, onzeker=True)
    voor_de_transactie = fout.status == 503 and fout.code in VOOR_DE_TRANSACTIE
    if fout.status == 0 or fout.status < 400 or fout.code == GEEN_BEVESTIGING:
        return Uitkomst(ONZEKER, onzeker=True)
    if fout.status >= 500 and not voor_de_transactie:
        return Uitkomst(ONZEKER, onzeker=True)
    if fout.status == 429:
        return Uitkomst(TE_VEEL)
    if fout.code == "AREA_CHANGED":
        return Uitkomst(VERANDERD, vervallen=True)
    abonnement = fout.code in ABONNEMENT_CODES or (fout.status == 402 and fout.code is None)
    return Uitkomst(met_punt(dienst_tekst(fout, EIGEN_ZIN, GEWEIGERD)) + " " + NIETS_GEWIJZIGD, abonnement=abonnement)


def bereikte_de_dienst(fout: BaseException | None) -> bool:
    """Kan het opslaan de stand hebben veranderd, of zegt de dienst dat de stand veranderde? Dan ververst Mijn
    projecten. Niet na Annuleren in het toestemmingsvenster, zonder sessie, of bij een verzoek dat niet wegging."""
    if fout is None or isinstance(fout, StandVeranderd):
        return True
    if isinstance(fout, NietUitgevoerd):
        return fout.message == ACTIE_AFGEBROKEN
    if isinstance(fout, (NotLoggedIn, OngeldigVerzoek, GebiedFout, ControleMislukt)):
        return False
    uitkomst = weigering(fout)
    return uitkomst.onzeker or uitkomst.vervallen


def gelukt_tekst(project: Project, gebied: Gebied) -> str:
    return GELUKT.format(project=projectlabel(project), gebied=gebied.tekst)
