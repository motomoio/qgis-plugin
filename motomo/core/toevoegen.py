# SPDX-License-Identifier: GPL-2.0-or-later
"""Een entiteit aan een project toevoegen (Register, "Voeg toe aan project…"): welke projecten de gebruiker kan
kiezen en welke zin hij ziet na de aanroep. Importeert bewust niets uit qgis.

De dienst beslist wie wat mag; de plugin leest alleen `level` van elk project en toont de tekst van een weigering.
Een weigering herkent de plugin aan de vaste `code` als de dienst die meegeeft (`CATALOG_REFUSAL`, motomoio/core
#4423), en anders aan de status.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from ..api.catalog import Project
from ..api.errors import ApiError, NotLoggedIn, OngeldigVerzoek
from ..auth.schrijfrecht import ACTIE_AFGEBROKEN, NietUitgevoerd

GEEN_PROJECT = (
    "Je mag in geen enkel project van je organisatie wijzigen. Een project maak je op motomo.nl; het recht om een "
    "project te wijzigen geeft de eigenaar of een beheerder van je organisatie."
)
OVERAL_AL = "Deze entiteit staat al in elk project waarop je mag wijzigen."
NIETS_GEWIJZIGD = "Er is niets gewijzigd."
ONZEKER = (
    "Het is niet zeker of de entiteit is toegevoegd: motomo gaf geen bruikbaar antwoord. Mijn projecten wordt "
    "ververst; kijk daar of hij erbij staat."
)
AFGEBROKEN = "Afgebroken. Of de entiteit is toegevoegd, zie je in Mijn projecten."
TE_VEEL = "motomo krijgt nu te veel verzoeken. Wacht even en probeer het opnieuw. Er is niets gewijzigd."
GELUKT = "Toegevoegd aan {project}. De data komt nog binnen; hoe ver de vulling is, zie je in Mijn projecten."
WERKGEBIED = "{naam} (werkgebied)"

# De codes waarmee het abonnement een wijziging weigert (402; CATALOG_REFUSAL in
# stack/lib/dataset/src/dto/catalog-refusals.ts, op main al `DATABASE_FULL` in catalog-room-gate.ts:22).
ABONNEMENT_CODES = frozenset({"DATABASE_FULL", "DIRECT_NOT_BOUGHT", "DIRECT_BAND_CHANGES"})
# De overige codes van CATALOG_REFUSAL: met zo'n code schakelt de plugin op de code, niet op de status.
ANDERE_CODES = frozenset(
    {
        "PROJECT_NOT_FOUND",
        "PROJECT_NOT_EDITABLE",
        "OWNER_OR_ADMIN_REQUIRED",
        "ENTITY_NOT_FOUND",
        "ENTITY_NOT_A_TABLE",
        "PROJECT_INVALID",
        "AREA_INVALID",
        "AREA_EMPTY",
        "AREA_CHANGED",
        "AREA_UNAVAILABLE",
        "shape_unavailable",
        "SETTINGS_INVALID",
        "ASPECT_NOT_OF_ENTITY",
        "ENTITY_LEAVES_CATALOG",
        "WORK_AREA_FIXED",
        "LIVE_ACCESS_REQUIRED",
    }
)

# Wat NestJS zelf als `message` zet als een fout geen eigen tekst heeft (de naam van de status). Ook mét code kan de
# dienst die geven (ENTITY_NOT_FOUND met 'Not Found', entity-param.pipe.ts): dan toch een eigen zin.
NEST_STANDAARD = frozenset(
    {
        "Bad Request",
        "Unauthorized",
        "Payment Required",
        "Forbidden",
        "Not Found",
        "Conflict",
        "Unprocessable Entity",
        "Too Many Requests",
        "Internal Server Error",
        "Internal server error",
        "Service Unavailable",
    }
)
EIGEN_ZIN = {
    401: "motomo herkende je aanmelding niet.",
    402: "Je abonnement laat deze wijziging niet toe.",
    403: "Je mag dit project niet wijzigen.",
    404: "Dit project of deze entiteit bestaat niet (meer).",
    409: "motomo kon de entiteit nu niet toevoegen.",
    422: "Deze entiteit kan niet in een project.",
}
VANUIT_QGIS = "motomo staat deze wijziging vanuit QGIS (nog) niet toe."
GEWEIGERD = "motomo weigerde het toevoegen (status {status})."


@dataclass(frozen=True)
class Keuze:
    kandidaten: tuple[Project, ...]
    reden: str | None  # GEEN_PROJECT of OVERAL_AL als er niets te kiezen is


@dataclass(frozen=True)
class Weigering:
    tekst: str
    abonnement: bool = False  # toon de knop naar de abonnementspagina
    onzeker: bool = False  # de uitkomst is niet bekend: ververs de stand


def projectlabel(project: Project) -> str:
    return WERKGEBIED.format(naam=project.name) if project.work_area else project.name


def keuze(projecten: Iterable[Project], entiteit: str) -> Keuze:
    """De projecten waarop de dienst zegt dat de gebruiker mag wijzigen en waar de entiteit nog niet in zit; het
    werkgebied eerst, de rest in de volgorde van de dienst."""
    wijzigbaar = [p for p in projecten if p.mag_wijzigen]
    if not wijzigbaar:
        return Keuze((), GEEN_PROJECT)
    open_ = [p for p in wijzigbaar if entiteit not in p.entities]
    if not open_:
        return Keuze((), OVERAL_AL)
    return Keuze(tuple([p for p in open_ if p.work_area] + [p for p in open_ if not p.work_area]), None)


def gelukt_tekst(project: Project) -> str:
    return GELUKT.format(project=projectlabel(project))


def weigering(fout: BaseException) -> Weigering:
    """De zin na een mislukte (of onbekende) toevoeging. De tekst van de dienst alleen als hij een vaste `code`
    meegeeft (die teksten zijn voor de gebruiker geschreven); zonder code een eigen zin per status, want dan kan het
    een Engelse tekst van een guard of NestJS zijn. Nooit ruwe JSON, nooit de tekst van een onverwachte uitzondering
    (die kan een token bevatten)."""
    if isinstance(fout, NietUitgevoerd):
        if fout.message == ACTIE_AFGEBROKEN:
            return Weigering(AFGEBROKEN, onzeker=True)  # de taak stopte; of de aanroep al weg was, is niet bekend
        return Weigering(fout.message)
    if isinstance(fout, (NotLoggedIn, OngeldigVerzoek)):
        return Weigering(fout.message)
    if not isinstance(fout, ApiError):
        return Weigering(ONZEKER, onzeker=True)
    if fout.status == 0 or fout.status >= 500 or fout.status < 400:
        # Geen antwoord (ook een tijdslimiet nadat het verzoek weg was), een storing, of een antwoord dat er niet als
        # entiteit uitzag: misschien is hij wel gekoppeld.
        return Weigering(ONZEKER, onzeker=True)
    if fout.status == 429:
        return Weigering(TE_VEEL)
    if fout.code in ABONNEMENT_CODES:
        abonnement = True
    elif fout.code in ANDERE_CODES:
        abonnement = False
    else:
        abonnement = fout.status == 402
    return Weigering(met_punt(dienst_tekst(fout)) + " " + NIETS_GEWIJZIGD, abonnement=abonnement)


def dienst_tekst(fout: ApiError, eigen_zin: dict[int, str] = EIGEN_ZIN, geweigerd: str = GEWEIGERD) -> str:
    """De tekst van de dienst als hij voor de gebruiker is (met code, Nederlands); anders de eigen zin bij de status.
    Ook gebruikt door core/loskoppelen.py, met zijn eigen zinnen."""
    tekst = fout.message.strip()
    if fout.code is None and tekst.startswith("bearer niet toegestaan"):
        return VANUIT_QGIS
    technisch = (
        fout.code is None
        or not tekst
        or tekst in NEST_STANDAARD
        or tekst.startswith(("Cannot ", "insufficient_scope", "{", "["))
    )
    if technisch:
        return eigen_zin.get(fout.status, geweigerd.format(status=fout.status))
    return tekst


def met_punt(tekst: str) -> str:
    return tekst if tekst.endswith((".", "!", "?")) else tekst + "."
