# SPDX-License-Identifier: GPL-2.0-or-later
"""De catalogus van de organisatie: projecten, entiteiten met de stand van de vulling, de levering aan de
gehoste database, het gebied van een project, het QGIS-project en de eigen databaselogin.
Importeert bewust niets uit qgis."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from .. import config
from .client import ApiClient
from .errors import ApiError, OngeldigVerzoek, onverwacht_antwoord

NO_DATABASE = "NO_DATABASE"
NO_QGIS_PROJECT = "NO_QGIS_PROJECT"
DB_UNAVAILABLE = "DB_UNAVAILABLE"
NO_DB_LOGIN = "NO_DB_LOGIN"
SHAPE_NOT_FOUND = "shape_not_found"

# Wat `:entity` in de schrijfroutes kan zijn (ENTITY_NAME, stack/apps/backend/src/org-catalog/entity-param.pipe.ts:3).
ENTITEITNAAM = re.compile(r"[a-z_][a-z0-9_]{0,119}")
# Een project-id is een UUID (UUID_PARAM, stack/apps/backend/src/common/uuid-param.pipe.ts); niets anders in het pad.
UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
ONGELDIG_PROJECT = "Dit project kan de plugin niet herkennen. Er is niets gewijzigd."
ONGELDIGE_ENTITEIT = "Deze naam kan geen entiteit zijn. Er is niets gewijzigd."
# Een antwoord op een schrijfroute dat geen bevestiging is (een omleiding, een leeg of ander lichaam): de uitkomst is
# onbekend. Ook een antwoord op de voorvertoning dat niet de verwachte vorm heeft.
GEEN_BEVESTIGING = "GEEN_BEVESTIGING"
WIJZIGEN = "wijzigen"
NIVEAUS = ("zien", WIJZIGEN)  # CatalogProjectLevel, stack/lib/dataset/src/dto/org-catalog.ts:8

UITLEG = {
    NO_DATABASE: "Je organisatie heeft nog geen gehoste database.",
    NO_QGIS_PROJECT: (
        "Er is nog geen QGIS-project voor dit project. "
        "Het verschijnt zodra de database de data van het project heeft ontvangen."
    ),
    DB_UNAVAILABLE: "De database is nog niet bereikbaar. Probeer het over een paar minuten opnieuw.",
    NO_DB_LOGIN: "Je hebt op deze database nog geen eigen login.",
}


@dataclass(frozen=True)
class TableState:
    filled: bool
    updated_at: str | None
    rows: int | None
    failed: bool
    update: str | None = None  # 'pending' | 'waiting' | 'running' | None
    idle: str | None = None


@dataclass(frozen=True)
class Aspect:
    aspect: str
    title: str | None
    table: str | None
    state: TableState | None
    refresh: str | None = None  # 'monthly' | 'daily' | 'direct' | None


@dataclass(frozen=True)
class Entity:
    entity: str
    title: str | None
    geometry: str | None
    table: str | None
    state: TableState | None
    aspects: tuple[Aspect, ...]
    project_ids: tuple[str, ...]
    source: str | None = None  # de titel van de bron
    refresh: str | None = None  # als bij Aspect (REFRESH_VALUES, stack/lib/dataset/src/org-catalog.ts)
    uitsnedes: bool = False  # er is een uitsnede met een eigen ritme gekozen; `state.updated_at` telt die niet mee


@dataclass(frozen=True)
class Project:
    id: str
    name: str
    area_kind: str
    has_shape: bool
    entities: tuple[str, ...]
    work_area: bool
    description: str | None
    # Het niveau van de aanroeper: `zien` of `wijzigen` (eigenaar en beheerder: `wijzigen` op elk project). None als de
    # dienst het niet (herkenbaar) meegaf; dan mag de gebruiker er volgens de plugin niets mee.
    level: str | None = None
    # Het gebied zoals de dienst het gaf (`AreaOriginDto`, stack/lib/dataset/src/area-origin.ts:11: refs, een cirkel,
    # heel Nederland, of `{"kind": "shape"}` zonder de vorm); None als het geen object is. Met het oppervlak van de
    # vastgelegde vorm (`ProjectShapeDto.areaKm2`) alleen voor de weergave: niet in de vergelijking.
    area: dict | None = field(default=None, compare=False, repr=False)
    shape_km2: float | None = field(default=None, compare=False)
    # `CatalogProjectDto.updatedAt` (stack/lib/dataset/src/dto/org-catalog.ts:48): verandert bij elke wijziging van de
    # projectrij (`project.entity.ts:37`, onUpdate). Het versiekenmerk voor gebied aanpassen; niet in de vergelijking.
    updated_at: str | None = field(default=None, compare=False)

    @property
    def mag_wijzigen(self) -> bool:
        return self.level == WIJZIGEN


@dataclass(frozen=True)
class Delivery:
    state: str
    database_id: str | None
    reason: str | None


@dataclass(frozen=True)
class DbLogin:
    username: str
    password: str = field(repr=False)  # nooit in een repr, logregel of foutmelding
    host: str = ""
    port: int = 5432
    database: str = ""
    ssl_mode: str = "verify-full"


def projects(client: ApiClient) -> tuple[Project, ...]:
    data = client.get_json(f"{config.API_URL}/org-catalog/projects")
    return tuple(p for p in (_project(item) for item in _lijst(data)) if p is not None)


def entities(client: ApiClient) -> tuple[Entity, ...]:
    data = client.get_json(f"{config.API_URL}/org-catalog/entities")
    return tuple(e for e in (_entity(item) for item in _lijst(data)) if e is not None)


def delivery(client: ApiClient) -> Delivery:
    data = client.get_json(f"{config.API_URL}/org-catalog/delivery")
    if not isinstance(data, dict) or not isinstance(data.get("state"), str):
        raise _onverwacht()
    return Delivery(state=data["state"], database_id=_tekst(data.get("databaseId")), reason=_tekst(data.get("reason")))


def project_shape(client: ApiClient, project_id: str) -> dict | None:
    """De vereenvoudigde vorm van het project als GeoJSON-geometrie in EPSG:4326; None zonder geldige vorm."""
    url = f"{config.API_URL}/org-catalog/projects/{quote(project_id, safe='')}/shape"
    try:
        data = client.get_json(url)
    except ApiError as fout:
        if fout.status == 404 and fout.code == SHAPE_NOT_FOUND:
            return None
        raise
    geometrie = data.get("geometry") if isinstance(data, dict) else None
    if not isinstance(geometrie, dict):
        raise _onverwacht()
    return geometrie


def qgis_project(client: ApiClient, project_id: str) -> bytes:
    """Het `.qgz` van het project. Een weigering komt als ApiError met `code` NO_DATABASE, NO_QGIS_PROJECT of
    DB_UNAVAILABLE; een oudere server stuurt geen code mee en geeft `code is None`."""
    url = f"{config.API_URL}/org-catalog/projects/{quote(project_id, safe='')}/qgis"
    return client.get_bytes(url).body


def db_login(client: ApiClient, database_id: str) -> DbLogin:
    """De eigen login van de aanroeper op de database. Zonder login: ApiError met `code` NO_DB_LOGIN."""
    url = f"{config.API_URL}/databases/{quote(database_id, safe='')}/credentials?role=mijn"
    data = client.get_json(url)
    if not isinstance(data, dict):
        raise _onverwacht()
    velden = {k: data.get(k) for k in ("username", "password", "host", "database")}
    poort = data.get("port")
    if (
        not all(isinstance(v, str) and v for v in velden.values())
        or not isinstance(poort, int)
        or isinstance(poort, bool)
    ):
        raise _onverwacht()  # bewust zonder de inhoud: die bevat het wachtwoord
    ssl_mode = data.get("sslMode")
    return DbLogin(
        username=velden["username"],
        password=velden["password"],
        host=velden["host"],
        port=poort,
        database=velden["database"],
        ssl_mode=ssl_mode if isinstance(ssl_mode, str) and ssl_mode else "verify-full",
    )


def kan_entiteit_zijn(naam: str) -> bool:
    return ENTITEITNAAM.fullmatch(naam) is not None


def _entiteit_pad(project_id: str, entity: str) -> str:
    """`/org-catalog/projects/:id/entities/:entity`, na controle: alleen een UUID en een naam die de route aanneemt
    komen in het pad. Anders OngeldigVerzoek, zonder aanroep."""
    if UUID.fullmatch(project_id) is None:
        raise OngeldigVerzoek(ONGELDIG_PROJECT)
    if not kan_entiteit_zijn(entity):
        raise OngeldigVerzoek(ONGELDIGE_ENTITEIT)
    return f"{config.API_URL}/org-catalog/projects/{project_id}/entities/{entity}"


def add_entity(client: ApiClient, project_id: str, entity: str) -> Entity | None:
    """Koppelt een entiteit aan een project (`PUT /org-catalog/projects/:id/entities/:entity`, scope `catalog:write`,
    zonder lichaam). Idempotent: al gekoppeld geeft gewoon de entiteit terug. Een weigering komt als ApiError.

    Alleen een 2xx met precies deze entiteit is een bevestiging. Een omleiding (het transport volgt die niet), een leeg
    of ander lichaam is een ApiError met code GEEN_BEVESTIGING: misschien is er niets geschreven, misschien wel.
    Een id of naam die de route nooit aanneemt: OngeldigVerzoek, zonder aanroep."""
    url = _entiteit_pad(project_id, entity)
    antwoord, data = client.put_json(url)
    gekoppeld = _entity(data) if 200 <= antwoord.status < 300 else None
    if gekoppeld is None or gekoppeld.entity != entity:
        raise ApiError(antwoord.status, GEEN_BEVESTIGING, onverwacht_antwoord(antwoord.status))
    return gekoppeld


def create_project(client: ApiClient, body: dict) -> Project:
    """Maakt een project (`POST /org-catalog/projects`, scope `catalog:write`; elk lid mag het, het gaat niet langs de
    poorten van het abonnement). `body` heeft `name`, `area` en eventueel `description` (core/nieuw_project.py maakt
    en toetst het). Een weigering komt als ApiError.

    Alleen een 2xx met een project (een UUID als id en een naam) is een bevestiging. Een omleiding, een leeg of ander
    lichaam is een ApiError met code GEEN_BEVESTIGING: misschien is het project er, misschien niet. Er is nooit een
    tweede poging: die kan een tweede project maken."""
    antwoord, data = client.post_naar_dienst(f"{config.API_URL}/org-catalog/projects", body)
    gemaakt = _project(data) if 200 <= antwoord.status < 300 else None
    if (
        gemaakt is None
        or UUID.fullmatch(gemaakt.id) is None
        or not isinstance(data, dict)
        or not isinstance(data.get("name"), str)
    ):
        raise ApiError(antwoord.status, GEEN_BEVESTIGING, onverwacht_antwoord(antwoord.status))
    return gemaakt


def leaving(client: ApiClient, project_id: str, entity: str) -> tuple[str, ...]:
    """Wat de catalogus van de organisatie zou verlaten als deze entiteit uit dit project gaat
    (`GET /org-catalog/projects/:id/entities/:entity/leaving`, scope `data:read`, niveau wijzigen; schrijft niets).
    Leeg: een ander project houdt haar. Alleen een 200 met `{"entities": [namen]}` telt; elk ander antwoord is een
    ApiError met code GEEN_BEVESTIGING, en dan koppelt de plugin niet los."""
    url = _entiteit_pad(project_id, entity) + "/leaving"
    antwoord = client.get_bytes(url, headers={"Accept": "application/json"})
    namen = _namen(antwoord) if antwoord.status == 200 else None
    if namen is None:
        raise ApiError(antwoord.status, GEEN_BEVESTIGING, onverwacht_antwoord(antwoord.status))
    return namen


def remove_entity(client: ApiClient, project_id: str, entity: str, *, confirmed: bool) -> None:
    """Koppelt een entiteit los van een project (`DELETE /org-catalog/projects/:id/entities/:entity`, scope
    `catalog:write`). Met `confirmed` mag ze daarbij de catalogus verlaten (`?confirmed=true`); zonder geeft de dienst
    dan 409 `ENTITY_LEAVES_CATALOG` en verandert er niets. Alleen een 204 zonder lichaam is een bevestiging; elk ander
    antwoord onder de 400 is een ApiError met code GEEN_BEVESTIGING (de uitkomst is onbekend)."""
    url = _entiteit_pad(project_id, entity) + ("?confirmed=true" if confirmed else "")
    antwoord = client.delete(url)
    if antwoord.status != 204 or antwoord.body.strip():
        raise ApiError(antwoord.status, GEEN_BEVESTIGING, onverwacht_antwoord(antwoord.status))


@dataclass(frozen=True)
class Gevolg:
    """Eén entiteit in de proefstand (`AreaPreviewEntityDto`, stack/lib/dataset/src/dto/area-preview.ts:10-22):
    `loses`: er kan data uit de database verdwijnen (bij twijfel waar); `gains`: er kan data bijkomen."""

    entity: str
    loses: bool
    gains: bool


@dataclass(frozen=True)
class Proefstand:
    """Wat opslaan met dit gebied zou doen (`ProjectAreaPreviewDto`, area-preview.ts:25-36). De entiteiten op naam,
    zodat twee proefstanden van dezelfde stand gelijk zijn."""

    changed: bool
    fits: bool
    refusal_code: str | None
    refusal_message: str | None
    loses: bool
    entities: tuple[Gevolg, ...]

    @property
    def verdwijnt(self) -> tuple[str, ...]:
        return tuple(g.entity for g in self.entities if g.loses)


PROEF_VELDEN = frozenset({"changed", "fits", "refusal", "loses", "entities"})
GEVOLG_VELDEN = frozenset({"entity", "loses", "gains"})
WEIGERING_VELDEN = frozenset({"code", "message"})


def _project_pad(project_id: str) -> str:
    """`/org-catalog/projects/:id`, alleen met een UUID in het pad; anders OngeldigVerzoek, zonder aanroep."""
    if UUID.fullmatch(project_id) is None:
        raise OngeldigVerzoek(ONGELDIG_PROJECT)
    return f"{config.API_URL}/org-catalog/projects/{project_id}"


def project(client: ApiClient, project_id: str) -> Project:
    """Eén project, vers (`GET /org-catalog/projects/:id`, scope `data:read`, org-catalog.controller.ts:76-81). Alleen
    een antwoord met dit project telt; anders een ApiError met code GEEN_BEVESTIGING."""
    try:
        data = client.get_json(_project_pad(project_id))
    except ApiError as fout:
        if 200 <= fout.status < 400 and fout.code is None:
            raise ApiError(fout.status, GEEN_BEVESTIGING, onverwacht_antwoord(fout.status)) from None
        raise
    gevonden = _project(data)
    if gevonden is None or gevonden.id != project_id:
        raise ApiError(200, GEEN_BEVESTIGING, onverwacht_antwoord(200))
    return gevonden


def area_preview(client: ApiClient, project_id: str, lichaam: bytes) -> Proefstand:
    """De proefstand van een gebiedswijziging (`POST /org-catalog/projects/:id/area-preview`, scope `data:read`,
    niveau wijzigen; schrijft niets). `lichaam` is het lichaam van het opslaan, al als JSON vastgelegd: precies die
    bytes gaan weg. Alleen een 200 met precies de velden van de proefstand telt; een ontbrekend, onbekend of
    tegenstrijdig veld is een ApiError met code GEEN_BEVESTIGING, en dan slaat de plugin niet op (nooit "er verdwijnt
    niets")."""
    url = _project_pad(project_id) + "/area-preview"
    antwoord, data = _zonder_onleesbaar(client.post_bytes_naar_dienst, url, lichaam)
    stand = _proefstand(data) if antwoord.status == 200 else None
    if stand is None:
        raise ApiError(antwoord.status, GEEN_BEVESTIGING, onverwacht_antwoord(antwoord.status))
    return stand


def patch_area(client: ApiClient, project_id: str, lichaam: bytes) -> Project:
    """Slaat het gebied van een project op (`PATCH /org-catalog/projects/:id`, scope `catalog:write`) met het lichaam
    van de aanroeper: het gebied van de proefstand, met `expectedUpdatedAt` en `confirmedLoss` erbij
    (core/gebied_aanpassen.py, `opslaan_lichaam`). Zonder die velden toetst de dienst niets en verdwijnt wat verdwijnt
    meteen. Een weigering komt als ApiError. Alleen een 2xx met dit project is een bevestiging; elk ander antwoord is
    een ApiError met code GEEN_BEVESTIGING (de uitkomst is onbekend)."""
    antwoord, data = _zonder_onleesbaar(client.patch_bytes_naar_dienst, _project_pad(project_id), lichaam)
    project = _project(data) if 200 <= antwoord.status < 300 else None
    if project is None or project.id != project_id or not isinstance(data.get("name"), str):
        raise ApiError(antwoord.status, GEEN_BEVESTIGING, onverwacht_antwoord(antwoord.status))
    return project


def _zonder_onleesbaar(aanroep, url: str, lichaam: bytes):
    """Een 2xx met een lichaam dat geen JSON is, is ook geen bevestiging: code GEEN_BEVESTIGING, zoals elk ander
    onbruikbaar antwoord."""
    try:
        return aanroep(url, lichaam)
    except ApiError as fout:
        if 200 <= fout.status < 400 and fout.code is None:
            raise ApiError(fout.status, GEEN_BEVESTIGING, onverwacht_antwoord(fout.status)) from None
        raise


def _waar_of_onwaar(waarde: Any) -> bool:
    return isinstance(waarde, bool)


def _gevolg(rauw: Any) -> Gevolg | None:
    if not isinstance(rauw, dict) or set(rauw) != GEVOLG_VELDEN:
        return None
    naam, verlies, winst = rauw["entity"], rauw["loses"], rauw["gains"]
    if not isinstance(naam, str) or not kan_entiteit_zijn(naam):
        return None
    if not (_waar_of_onwaar(verlies) and _waar_of_onwaar(winst)):
        return None
    return Gevolg(naam, verlies, winst)


def _proefstand(data: Any) -> Proefstand | None:
    """Streng: elk veld zoals de dienst het beschrijft, en onderling kloppend (`loses` is "een van de entiteiten
    verliest", `refusal` staat er precies als het niet past); anders None."""
    if not isinstance(data, dict) or set(data) != PROEF_VELDEN:
        return None
    if not all(_waar_of_onwaar(data[v]) for v in ("changed", "fits", "loses")):
        return None
    rauw = data["entities"]
    if not isinstance(rauw, list):
        return None
    gevolgen = [_gevolg(r) for r in rauw]
    if any(g is None for g in gevolgen) or len({g.entity for g in gevolgen}) != len(gevolgen):
        return None
    weigering = data["refusal"]
    if weigering is None:
        code = bericht = None
    elif isinstance(weigering, dict) and set(weigering) == WEIGERING_VELDEN:
        code, bericht = _tekst(weigering["code"]), _tekst(weigering["message"])
        if code is None or bericht is None:
            return None
    else:
        return None
    if data["fits"] != (weigering is None) or data["loses"] != any(g.loses for g in gevolgen):
        return None
    entiteiten = tuple(sorted(gevolgen, key=lambda g: g.entity))  # type: ignore[arg-type, return-value]
    return Proefstand(data["changed"], data["fits"], code, bericht, data["loses"], entiteiten)


def _namen(antwoord) -> tuple[str, ...] | None:
    try:
        data = json.loads(antwoord.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    lijst = data.get("entities") if isinstance(data, dict) else None
    if not isinstance(lijst, list) or not all(isinstance(n, str) and kan_entiteit_zijn(n) for n in lijst):
        return None
    return tuple(lijst)


def uitleg(fout: ApiError) -> str:
    """Een eigen uitleg voor elke weigering die de gebruiker kan oplossen; anders de tekst van de fout."""
    return UITLEG.get(fout.code or "", fout.message)


# -- intern -----------------------------------------------------------------------------------------------


def _onverwacht() -> ApiError:
    return ApiError(200, None, onverwacht_antwoord(200))


def _lijst(data: Any) -> list:
    if not isinstance(data, list):
        raise _onverwacht()
    return data


def _tekst(waarde: Any) -> str | None:
    return waarde if isinstance(waarde, str) and waarde else None


def _teksten(waarde: Any) -> tuple[str, ...]:
    return tuple(w for w in waarde if isinstance(w, str)) if isinstance(waarde, list) else ()


def _project(item: Any) -> Project | None:
    if not isinstance(item, dict) or not isinstance(item.get("id"), str):
        return None
    gebied = item.get("area")
    soort = gebied.get("kind") if isinstance(gebied, dict) else None
    naam = _tekst(item.get("name"))
    vorm = item.get("shape")
    km2 = vorm.get("areaKm2") if isinstance(vorm, dict) else None
    return Project(
        id=item["id"],
        name=naam if naam else item["id"],
        area_kind=soort if isinstance(soort, str) else "none",
        has_shape=isinstance(item.get("shape"), dict),
        entities=_teksten(item.get("entities")),
        work_area=item.get("workArea") is True,
        description=_tekst(item.get("description")),
        level=item["level"] if item.get("level") in NIVEAUS else None,
        area=gebied if isinstance(gebied, dict) else None,
        shape_km2=float(km2) if isinstance(km2, (int, float)) and not isinstance(km2, bool) else None,
        updated_at=_tekst(item.get("updatedAt")),
    )


def _state(data: Any) -> TableState | None:
    if not isinstance(data, dict):
        return None
    rijen = data.get("rows")
    update = data.get("update")
    soort = update.get("kind") if isinstance(update, dict) else None
    return TableState(
        filled=data.get("filled") is True,
        updated_at=_tekst(data.get("updatedAt")),
        rows=rijen if isinstance(rijen, int) and not isinstance(rijen, bool) else None,
        failed=data.get("failed") is True,
        update=soort if isinstance(soort, str) else None,
        idle=_tekst(data.get("idle")),
    )


def _aspect(item: Any) -> Aspect | None:
    if not isinstance(item, dict) or not isinstance(item.get("aspect"), str):
        return None
    return Aspect(
        aspect=item["aspect"],
        title=_tekst(item.get("title")),
        table=_tekst(item.get("table")),
        state=_state(item.get("state")),
        refresh=_tekst(item.get("refresh")),
    )


def _entity(item: Any) -> Entity | None:
    if not isinstance(item, dict) or not isinstance(item.get("entity"), str):
        return None
    bron = item.get("source")
    aspecten = item.get("aspects")
    return Entity(
        entity=item["entity"],
        title=_tekst(item.get("title")),
        geometry=_tekst(item.get("geometry")),
        table=_tekst(item.get("table")),
        state=_state(item.get("state")),
        aspects=tuple(a for a in (_aspect(x) for x in aspecten) if a is not None) if isinstance(aspecten, list) else (),
        project_ids=_teksten(item.get("projectIds")),
        source=_tekst(bron.get("title")) if isinstance(bron, dict) else None,
        refresh=_tekst(item.get("refresh")),
        uitsnedes=bool(item.get("cuts")),  # afwezig als er geen gekozen zijn
    )
