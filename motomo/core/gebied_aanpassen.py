# SPDX-License-Identifier: GPL-2.0-or-later
"""Het gebied van een project aanpassen (Mijn projecten, "Gebied aanpassen…", #4427): het huidige gebied in woorden,
het lichaam, de gevolgen uit de proefstand, de bevestiging als er data verdwijnt, de controle vlak voor het opslaan
en de zinnen na een weigering. Importeert bewust niets uit qgis; het venster staat in ui/gebied_aanpassen_venster.py.

Het huidige gebied komt niet uit de lijst van Mijn projecten (die uren oud kan zijn), maar uit een verse
`GET /org-catalog/projects/:id` bij het openen (`haal_basis`); `area` en `updatedAt` liggen vast in `Basis`.

De proefstand krijgt het lichaam `{"area": ...}` (`CatalogProjectPatchDto`, `project-area-preview.controller.ts:13`).
De plugin legt het één keer vast, bij de proefstand; het opslaan (`PATCH`) stuurt precies die bytes voor `area`, met
twee velden erbij (`opslaan_lichaam`, motomoio/core#4698): `expectedUpdatedAt`, de `updatedAt` van de laatste verse
lezing, en `confirmedLoss`, de entiteiten die in de getoonde proefstand data verliezen (`[]` als er geen is). De
dienst toetst beide onder het slot van het schrijven: is het project intussen gewijzigd, dan 409 `PROJECT_CHANGED`;
verliest er een entiteit die niet in de lijst staat, dan 409 `AREA_LOSES_DATA`. In beide gevallen is er niets
opgeslagen. Een dienst van vóór backend v0.259.4 kent de velden niet en weigert het opslaan met 400.

De plugin haalt daarnaast vlak voor het opslaan, in dezelfde taak, het project nog eens op (wijkt `area` of
`updatedAt` af, dan slaat hij niet op) en vraagt hij de proefstand nog eens met dezelfde bytes (is die anders dan wat
de gebruiker zag, dan slaat hij niet op). Die controle vangt ook wat de dienst niet toetst: een proefstand die anders
is zonder dat er meer verdwijnt. Wat er tussen de controle en het schrijven nog verandert, vangt de dienst.

Over de proefstand (`stack/lib/dataset/src/dto/area-preview.ts`): `loses` is per entiteit en zonder kaart berekend.
Een vlak dat met een andere jaargang terugkomt telt als verlies, en bij een gewijzigd gebied haalt de dienst élk vlak
opnieuw op in de nieuwste jaargang (motomoio/core#4443). Verandert bij de bron de grens van een gemeente of provincie
(zonder jaargang), dan meldt de dienst géén verlies terwijl er wel data kan verdwijnen. Wat de gebruiker zelf
weghaalt of vervangt, weet de plugin zelf (`wijziging`) en noemt hij bij naam. `fits` is onder `BILLING_MODE` `off`
en `log` altijd waar: het zegt alleen dat het abonnement het opslaan niet tegenhoudt.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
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
PAST = "Je abonnement houdt dit opslaan niet tegen."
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
NIETS_WEG = (
    "Volgens motomo verdwijnt er geen data uit de database. Dat is een berekening, geen garantie: verandert bij de "
    "bron de grens van een gemeente of provincie, dan kan er bij het opslaan toch data aan de rand verdwijnen."
)
WEG = "Je haalt deze gebieden weg: {lijst}."
VERVANGT = "Je vervangt het hele huidige gebied ({huidig}) door {nieuw}."
WAARSCHUWING = "Let op: van {lijst} kan data uit de database van je organisatie verdwijnen, ook voor je collega's."
JAARGANG = (
    "Je haalt geen gebieden weg, maar motomo meldt toch dat er data verdwijnt. Bij het opslaan haalt motomo de "
    "grenzen van alle gebieden opnieuw op, in de nieuwste jaargang. Daardoor kan data verdwijnen die buiten de nieuwe "
    "grens valt."
)
BEKIJK_EERST = "Bekijk de gevolgen van dit gebied voordat je opslaat."
BEKIJKEN = "De gevolgen worden bekeken…"

# -- de bevestiging --
BEVESTIG_VRAAG = "Gebied van {project} aanpassen?"
BEVESTIG_LIJST = (
    "Daarbij kan data van deze entiteiten uit de database van je organisatie verdwijnen, ook voor je collega's:"
)
BEVESTIG_SLOT = "Wil je het gebied toch opslaan?"

# -- na de proefstand of het opslaan --
ZONDER_PROEFSTAND = "Zonder de gevolgen kan de plugin het gebied niet opslaan."
PROEF_GEEN_VERBINDING = "De gevolgen bekijken lukt nu niet: er is geen verbinding met motomo."
PROEF_ONBRUIKBAAR = "De gevolgen bekijken is mislukt: motomo gaf geen bruikbaar antwoord."
PROEF_STORING = "motomo kon de gevolgen nu niet nagaan. Probeer het straks opnieuw."
PROEF_TE_VEEL = "motomo krijgt nu te veel verzoeken. Wacht even en bekijk de gevolgen opnieuw."
PROEF_IN_PLUGIN = "De gevolgen bekijken is mislukt door een fout in de plugin (zie het logboek)."
NIETS_OPGESLAGEN = "Er is niets opgeslagen."
ANDER_GEWIJZIGD = (
    "Iemand anders heeft dit project intussen gewijzigd. Er is niets opgeslagen. Hierboven staat het gebied zoals het "
    "nu is: kies opnieuw en bekijk de gevolgen."
)
LEES_GEEN_VERBINDING = "er is geen verbinding met motomo."
LEES_ONBRUIKBAAR = "motomo gaf geen bruikbaar antwoord."
LEES_STORING = "motomo heeft nu een storing."
LEES_TE_VEEL = "motomo krijgt nu te veel verzoeken."
LEES_IN_PLUGIN = "er ging iets mis in de plugin (zie het logboek)."
OPHALEN_MISLUKT = (
    "Het huidige gebied van dit project ophalen lukt nu niet: {reden} Zonder dat kan de plugin het niet aanpassen."
)
NIET_MEER_WIJZIGEN = "Je mag het gebied van dit project (niet meer) aanpassen in de plugin."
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
OPGESLAGEN = (
    "Het gebied van {project} is opgeslagen. Welk gebied het nu heeft en hoe ver de levering is, zie je in Mijn "
    "projecten."
)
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
    """De controle vlak voor het opslaan gaf een andere stand dan de gebruiker zag; er is niets opgeslagen. `basis`: het
    verse project als het project zelf veranderde (een ander gebied of een nieuwe `updatedAt`); anders None (alleen de
    proefstand is anders, bijvoorbeeld door een ander project)."""

    def __init__(self, nu: Proefstand | None = None, basis: Basis | None = None):
        super().__init__("de stand is veranderd")
        self.nu = nu
        self.basis = basis


class Afgebroken(Exception):
    """Het venster ging dicht (dock dicht, uitgelogd) terwijl de controle liep: er is niets opgeslagen."""

    def __init__(self):
        super().__init__("afgebroken voor het opslaan")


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
class Basis:
    """Het project zoals de dienst het bij het openen gaf: waartegen de gebruiker kiest, en waartegen de plugin vlak
    voor het opslaan controleert. `sleutel`: het gebied canoniek (JSON met gesorteerde sleutels)."""

    project: Project
    sleutel: str
    updated_at: str


@dataclass(frozen=True)
class Wijziging:
    """Wat de gebruiker aan het gebied verandert, door de plugin zelf uitgerekend: `ongewijzigd` (dezelfde vlakken
    als nu), `weg` (de vlakken die hij weghaalt, bij naam) of `vervangt` (het hele huidige gebied gaat weg: een andere
    soort, of een huidig gebied dat de plugin niet precies kon overnemen)."""

    ongewijzigd: bool = False
    weg: tuple[str, ...] = ()
    vervangt: bool = False
    huidig: str = ""
    nieuw: str = ""

    @property
    def zin(self) -> str:
        if self.vervangt:
            return VERVANGT.format(huidig=self.huidig, nieuw=self.nieuw)
        if self.weg:
            return WEG.format(lijst=_opsomming(list(self.weg)))
        return ""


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
    herbouw: bool = False  # het gebied van het project veranderde: het venster opnieuw opbouwen met het verse gebied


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


def canoniek(area: object) -> str:
    return json.dumps(area, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def basis(project: Project) -> Basis:
    """Gooit ValueError als het project geen gebied of geen `updatedAt` heeft: dan is er niets om tegen te
    controleren."""
    if not isinstance(project.area, dict) or not project.updated_at:
        raise ValueError("geen gebied of updatedAt")
    return Basis(project, canoniek(project.area), project.updated_at)


def haal_basis(client: ApiClient, project_id: str) -> Basis:
    """In een werkthread: het project vers ophalen. Zonder gebied of `updatedAt` een ApiError GEEN_BEVESTIGING."""
    vers = catalog.project(client, project_id)
    try:
        return basis(vers)
    except ValueError:
        raise ApiError(200, GEEN_BEVESTIGING, PROEF_ONBRUIKBAAR) from None


def wijziging(nu: Huidig, gebied: Gebied) -> Wijziging:
    """Vergelijkt het gekozen gebied met het huidige. Alleen bij een lijst die de plugin precies overnam en een nieuwe
    lijst is het per vlak te zeggen; elk ander geval is een volledige vervanging."""
    nieuw = gebied.area
    if nu.refs is not None and isinstance(nieuw, dict) and nieuw.get("kind") == "areas":
        nieuwe = {(r.get("type"), r.get("ref")) for r in nieuw.get("areas", []) if isinstance(r, dict)}
        oude = {t.sleutel for t in nu.refs}
        dubbel = gz.dubbele(nu.refs)
        weg = tuple(gz.treffer_tekst(t, dubbel) for t in nu.refs if t.sleutel not in nieuwe)
        return Wijziging(ongewijzigd=nieuwe == oude and len(nieuw.get("areas", [])) == len(nu.refs), weg=weg)
    return Wijziging(vervangt=True, huidig=nu.tekst, nieuw=gebied.tekst)


# -- het lichaam -----------------------------------------------------------------------------------------------------


def lichaam(gebied: Gebied) -> bytes:
    """Het lichaam van proefstand en opslaan: alleen `area`, als compacte JSON. Eén keer gemaakt, bij de proefstand;
    het opslaan stuurt deze bytes. Gooit GebiedFout boven de grens op de grootte."""
    data = json_lichaam({"area": gebied.area})
    if len(data) > MAX_BYTES:
        raise GebiedFout(TE_GROOT)
    return data


def opslaan_lichaam(data: bytes, updated_at: str, verlies: tuple[str, ...]) -> bytes:
    """Het lichaam van het opslaan: de bytes van de proefstand (`{"area": ...}`) met erachter `expectedUpdatedAt` en
    `confirmedLoss`. `area` blijft byte voor byte wat de proefstand kreeg; er wordt niets opnieuw geschreven."""
    extra = json_lichaam({"expectedUpdatedAt": updated_at, "confirmedLoss": list(verlies)})
    if not (data.startswith(b'{"area":') and data.endswith(b"}")):
        raise ValueError("geen lichaam van een proefstand")
    return data[:-1] + b"," + extra[1:]


# -- de gevolgen -----------------------------------------------------------------------------------------------------


def _naam(entiteit: str, titels: Mapping[str, str]) -> str:
    titel = titels.get(entiteit)
    return f"{titel} ({entiteit})" if titel and titel != entiteit else entiteit


def _opsomming(namen: list[str]) -> str:
    tekst = ", ".join(namen[:MAX_IN_LIJST])
    return tekst + (f" {EN_NOG.format(aantal=len(namen) - MAX_IN_LIJST)}" if len(namen) > MAX_IN_LIJST else "")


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


def gevolgen(stand: Proefstand, titels: Mapping[str, str], wat: Wijziging | None = None) -> Gevolgen:
    """Wat het venster na de proefstand toont. Namen zijn platte tekst: het venster zet ze nooit als HTML. `wat`: wat
    de gebruiker zelf weghaalt of vervangt; dat staat in de waarschuwing, ook als motomo geen verlies meldt."""
    wat = wat or Wijziging()
    if wat.ongewijzigd or not stand.changed:
        return Gevolgen(GEEN_VERANDERING, "", False, False)
    if not stand.fits:
        reden = met_punt((stand.refusal_message or "").strip())
        return Gevolgen(PAST_NIET.format(reden=reden), "", False, True)
    rood = [wat.zin] if wat.zin else []
    if not stand.entities:
        return Gevolgen(f"{GEEN_ENTITEITEN}\n\n{PAST}", "\n\n".join(rood), True, False)
    aantal = EEN_ENTITEIT if len(stand.entities) == 1 else ENTITEITEN.format(aantal=len(stand.entities))
    regels = _regels([f"{_naam(g.entity, titels)}: {_wat(g.loses, g.gains)}" for g in stand.entities])
    delen = [GERAAKT.format(aantal=aantal), regels, "", PAST]
    if not stand.loses:
        return Gevolgen("\n".join([*delen, NIETS_WEG]), "\n\n".join(rood), True, False)
    rood.append(WAARSCHUWING.format(lijst=_opsomming([_naam(n, titels) for n in stand.verdwijnt])))
    if not wat.zin:
        rood.append(JAARGANG)  # niets weggehaald en toch verlies: de grenzen in de nieuwste jaargang
    return Gevolgen("\n".join(delen), "\n\n".join(rood), True, False)


def bevestiging(
    project: Project, stand: Proefstand, titels: Mapping[str, str], wat: Wijziging | None = None
) -> str:
    """De tekst van de bevestiging als er data verdwijnt: wat de gebruiker weghaalt of vervangt, de entiteiten bij naam
    en wie het raakt. Platte tekst."""
    wat = wat or Wijziging()
    delen = [BEVESTIG_VRAAG.format(project=projectlabel(project))]
    if wat.zin:
        delen.append(wat.zin)
    if stand.verdwijnt:
        delen += [BEVESTIG_LIJST, _regels([_naam(n, titels) for n in stand.verdwijnt])]
        if not wat.zin:
            delen.append(JAARGANG)
    else:
        delen.append(NIETS_WEG)
    delen.append(BEVESTIG_SLOT)
    return "\n\n".join(delen)


# -- de controle vlak voor het opslaan -------------------------------------------------------------------------------


def opslaan(
    client: ApiClient,
    project_id: str,
    data: bytes,
    getoond: Proefstand,
    vastgelegd: Basis,
    geannuleerd: Callable[[], bool] = lambda: False,
) -> Project:
    """In een werkthread: eerst het project nog eens ophalen (een ander gebied of een nieuwe `updatedAt` dan bij het
    openen: StandVeranderd met het verse project), dan de proefstand nog eens met dezelfde bytes (anders dan wat de
    gebruiker zag: StandVeranderd), dan pas het opslaan met diezelfde bytes, tenzij het venster intussen dichtging
    (Afgebroken). Mislukt een controle, dan ControleMislukt. In al die gevallen is er niets verstuurd dat iets wijzigt.
    Het opslaan stuurt de `updatedAt` van de verse lezing en het verlies uit de getoonde proefstand mee
    (`opslaan_lichaam`): wat er na de controle nog verandert, weigert de dienst met 409 (zie de moduletekst)."""
    if geannuleerd():
        raise Afgebroken()
    try:
        vers = haal_basis(client, project_id)
        if vers.sleutel != vastgelegd.sleutel or vers.updated_at != vastgelegd.updated_at:
            raise StandVeranderd(basis=vers)
        nu = catalog.area_preview(client, project_id, data)
    except (NotLoggedIn, StandVeranderd):
        raise
    except Exception as fout:
        raise ControleMislukt(fout) from None
    if nu != getoond:
        raise StandVeranderd(nu)
    if geannuleerd():
        raise Afgebroken()
    return catalog.patch_area(client, project_id, opslaan_lichaam(data, vers.updated_at, getoond.verdwijnt))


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


def _lees_reden(fout: BaseException) -> str:
    """Waarom het ophalen van het project (of de controle vlak voor het opslaan) niet lukte: eigen redenen, zonder de
    zin van de proefstand. De tekst van de dienst alleen met een vaste code."""
    if isinstance(fout, (NotLoggedIn, OngeldigVerzoek)):
        return met_punt(fout.message)
    if not isinstance(fout, ApiError):
        return LEES_IN_PLUGIN
    if fout.status == 0:
        return LEES_GEEN_VERBINDING
    if fout.code == GEEN_BEVESTIGING or fout.status < 400:
        return LEES_ONBRUIKBAAR
    if fout.status == 429:
        return LEES_TE_VEEL
    if fout.status >= 500:
        return met_punt(dienst_tekst(fout, {}, LEES_STORING)) if fout.code is not None else LEES_STORING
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
        if fout.basis is not None:
            return Uitkomst(ANDER_GEWIJZIGD, vervallen=True, herbouw=True)
        return Uitkomst(VERANDERD, vervallen=True)
    if isinstance(fout, Afgebroken):
        return Uitkomst(NIETS_GEWIJZIGD)
    if isinstance(fout, ControleMislukt):
        return Uitkomst(CONTROLE_MISLUKT.format(reden=_lees_reden(fout.oorzaak)), vervallen=True)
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
    if fout.code in ("AREA_CHANGED", "PROJECT_CHANGED"):
        return Uitkomst(ANDER_GEWIJZIGD, vervallen=True, herbouw=True)
    if fout.code == "AREA_LOSES_DATA":
        # Onder het slot verliest er meer dan de gebruiker bevestigde: niet herhalen met de lijst van de dienst, maar
        # de gevolgen opnieuw laten bekijken en opnieuw laten bevestigen.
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
    if isinstance(fout, (NotLoggedIn, OngeldigVerzoek, GebiedFout, ControleMislukt, Afgebroken)):
        return False
    uitkomst = weigering(fout)
    return uitkomst.onzeker or uitkomst.vervallen


def ophalen_mislukt(fout: BaseException) -> str:
    return OPHALEN_MISLUKT.format(reden=_lees_reden(fout))


def gelukt_tekst(project: Project, opgeslagen: Project) -> str:
    """Wat de dienst teruggaf, niet wat gekozen was (de jaargangen kunnen verschillen). Kan de plugin dat gebied niet
    in woorden zeggen, dan alleen dat het is opgeslagen."""
    nu = huidig(opgeslagen)
    if not isinstance(opgeslagen.area, dict) or nu.tekst == ONBEKEND or nu.uitleg == NIET_GETROUW:
        return OPGESLAGEN.format(project=projectlabel(project))
    return GELUKT.format(project=projectlabel(project), gebied=nu.tekst)
