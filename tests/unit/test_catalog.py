# SPDX-License-Identifier: GPL-2.0-or-later
import pytest
from fakes import FakeTokens, FakeTransport, json_response

from motomo import config
from motomo.api import catalog
from motomo.api.client import ApiClient
from motomo.api.errors import ApiError, NotLoggedIn
from motomo.api.transport import Response

BASIS = f"{config.API_URL}/org-catalog"
PROJECT_ID = "6f1c1d6a-0000-4000-8000-000000000001"

PROJECT = {
    "id": PROJECT_ID,
    "name": "Utrecht",
    "area": {"kind": "areas", "areas": [{"type": "gemeente", "ref": "GM0344", "label": "Utrecht"}]},
    "shape": {"key": "abc", "areaKm2": 99.5, "fixedAt": "2026-12-01T10:00:00Z"},
    "entities": ["pand", "perceel"],
    "createdAt": "2026-12-01T10:00:00Z",
    "updatedAt": "2026-12-02T10:00:00Z",
    "level": "wijzigen",
    "workArea": True,
    "description": "Het werkgebied",
    "createdBy": {"userId": "u1", "name": "Els"},
    "people": [],
}
ZONDER_GEBIED = {**PROJECT, "id": "p2", "name": "Heel NL", "area": {"kind": "none"}, "shape": None, "workArea": False}

STAND = {
    "filled": True,
    "updatedAt": "2026-12-10T08:00:00Z",
    "rows": 1200,
    "bytes": 5000,
    "failed": False,
    "update": {"kind": "running", "activity": {"phase": "loading"}},
    "idle": "no-layers",
}
ENTITEIT = {
    "entity": "pand",
    "known": True,
    "refresh": "monthly",
    "title": "Pand",
    "geometry": "polygon",
    "source": {"id": "bag", "title": "BAG"},
    "projectIds": [PROJECT_ID],
    "table": "pand",
    "state": STAND,
    "aspects": [
        {
            "aspect": "gebruiksdoel",
            "refresh": "monthly",
            "title": "Gebruiksdoel",
            "table": "pand__gebruiksdoel",
            "state": {"filled": False, "updatedAt": None, "rows": None, "bytes": None, "failed": True},
        },
        {"aspect": "kaal", "refresh": "monthly"},
    ],
}
KAAL = {"entity": "perceel", "known": True, "refresh": "monthly", "aspects": [], "projectIds": []}


def client(*antwoorden, token="t"):
    transport = FakeTransport(*antwoorden)
    return ApiClient(transport, FakeTokens(token)), transport


def test_projects_leest_de_velden_uit_de_dto():
    c, t = client(json_response(200, [PROJECT, ZONDER_GEBIED]))
    eerste, tweede = catalog.projects(c)
    assert t.calls[0].url == f"{BASIS}/projects"
    assert eerste == catalog.Project(
        id=PROJECT_ID,
        name="Utrecht",
        area_kind="areas",
        has_shape=True,
        entities=("pand", "perceel"),
        work_area=True,
        description="Het werkgebied",
        level="wijzigen",
    )
    assert (tweede.area_kind, tweede.has_shape, tweede.work_area) == ("none", False, False)


def test_projects_slaat_onbruikbare_items_over_en_weigert_een_vreemd_antwoord():
    c, _ = client(json_response(200, [PROJECT, "rommel", {"name": "zonder id"}]))
    assert [p.id for p in catalog.projects(c)] == [PROJECT_ID]
    c, _ = client(json_response(200, {"niet": "een lijst"}))
    with pytest.raises(ApiError):
        catalog.projects(c)


def test_entities_leest_velden_aspecten_en_stand():
    c, t = client(json_response(200, [ENTITEIT, KAAL]))
    pand, perceel = catalog.entities(c)
    assert t.calls[0].url == f"{BASIS}/entities"
    assert (pand.entity, pand.title, pand.geometry, pand.table) == ("pand", "Pand", "polygon", "pand")
    assert pand.source == "BAG"
    assert pand.project_ids == (PROJECT_ID,)
    assert pand.state == catalog.TableState(
        filled=True, updated_at="2026-12-10T08:00:00Z", rows=1200, failed=False, update="running", idle="no-layers"
    )
    gebruiksdoel, kaal = pand.aspects
    assert (gebruiksdoel.aspect, gebruiksdoel.title, gebruiksdoel.table) == (
        "gebruiksdoel",
        "Gebruiksdoel",
        "pand__gebruiksdoel",
    )
    assert gebruiksdoel.state is not None and gebruiksdoel.state.failed
    assert kaal == catalog.Aspect(aspect="kaal", title=None, table=None, state=None, refresh="monthly")
    assert perceel == catalog.Entity(
        entity="perceel",
        title=None,
        geometry=None,
        table=None,
        state=None,
        aspects=(),
        project_ids=(),
        source=None,
        refresh="monthly",
    )


@pytest.mark.parametrize("waarde, gelezen", [("direct", "direct"), (None, None), (1, None), (["direct"], None)])
def test_refresh_van_entiteit_en_aspect(waarde, gelezen):
    rauw = {"entity": "pand", "aspects": [{"aspect": "gebruik"}]}
    if waarde is not None:
        rauw = {**rauw, "refresh": waarde, "aspects": [{"aspect": "gebruik", "refresh": waarde}]}
    c, _ = client(json_response(200, [rauw]))
    [entiteit] = catalog.entities(c)
    assert (entiteit.refresh, entiteit.aspects[0].refresh) == (gelezen, gelezen)


@pytest.mark.parametrize(
    "extra, gelezen",
    [({"cuts": [{"cut": "gesloopt", "refresh": "daily"}]}, True), ({"cuts": []}, False), ({}, False)],
    ids=["gekozen", "lege lijst", "afwezig"],
)
def test_uitsnedes_van_een_entiteit(extra, gelezen):
    # `availableCuts` is wat er te kiezen valt en telt niet.
    c, _ = client(json_response(200, [{**ENTITEIT, "availableCuts": [{"cut": "gesloopt"}], **extra}]))
    [entiteit] = catalog.entities(c)
    assert entiteit.uitsnedes is gelezen


def test_entiteit_zonder_table_of_state_geeft_none():
    c, _ = client(json_response(200, [KAAL]))
    [entiteit] = catalog.entities(c)
    assert entiteit.table is None and entiteit.state is None


def test_tabelstand_zonder_update_en_idle():
    c, _ = client(json_response(200, [{**KAAL, "table": "x", "state": {"filled": False, "failed": False}}]))
    [entiteit] = catalog.entities(c)
    assert entiteit.state == catalog.TableState(
        filled=False, updated_at=None, rows=None, failed=False, update=None, idle=None
    )


def test_delivery_levert():
    c, t = client(json_response(200, {"state": "delivering", "databaseId": "db1"}))
    assert catalog.delivery(c) == catalog.Delivery(state="delivering", database_id="db1", reason=None)
    assert t.calls[0].url == f"{BASIS}/delivery"


def test_delivery_not_delivering_heeft_geen_database_en_wel_een_reden():
    c, _ = client(json_response(200, {"state": "not-delivering", "reason": "no-database"}))
    d = catalog.delivery(c)
    assert d.database_id is None and d.reason == "no-database" and d.state == "not-delivering"


def test_delivery_waiting_heeft_database_en_reden():
    c, _ = client(
        json_response(
            200,
            {"state": "waiting", "reason": "does-not-fit", "databaseId": "db1", "estimateGb": 3.0, "sizeGb": 2.0},
        )
    )
    assert catalog.delivery(c) == catalog.Delivery("waiting", "db1", "does-not-fit")


def test_delivery_zonder_state_is_een_onverwacht_antwoord():
    c, _ = client(json_response(200, {"foo": 1}))
    with pytest.raises(ApiError):
        catalog.delivery(c)


def test_project_shape_geeft_de_geometrie():
    geometrie = {"type": "Polygon", "coordinates": [[[5.0, 52.0], [5.1, 52.0], [5.1, 52.1], [5.0, 52.0]]]}
    c, t = client(json_response(200, {"key": "abc", "geometry": geometrie}))
    assert catalog.project_shape(c, PROJECT_ID) == geometrie
    assert t.calls[0].url == f"{BASIS}/projects/{PROJECT_ID}/shape"


def test_project_shape_geeft_none_bij_404_shape_not_found():
    c, _ = client(
        json_response(404, {"code": "shape_not_found", "message": "Dit project heeft geen vorm om te tekenen."})
    )
    assert catalog.project_shape(c, PROJECT_ID) is None


def test_project_shape_laat_een_andere_404_door():
    c, _ = client(json_response(404, {"statusCode": 404, "message": "Project niet gevonden"}))
    with pytest.raises(ApiError) as fout:
        catalog.project_shape(c, PROJECT_ID)
    assert fout.value.status == 404


def test_project_shape_zonder_geometrie_is_onverwacht():
    c, _ = client(json_response(200, {"key": "abc"}))
    with pytest.raises(ApiError):
        catalog.project_shape(c, PROJECT_ID)


def qgz(status=200):
    return Response(status, {"content-type": "application/zip"}, b"PK\x03\x04inhoud")


def test_qgis_project_geeft_de_bytes():
    c, t = client(qgz())
    assert catalog.qgis_project(c, PROJECT_ID) == b"PK\x03\x04inhoud"
    assert t.calls[0].url == f"{BASIS}/projects/{PROJECT_ID}/qgis"


@pytest.mark.parametrize(
    "status, code, tekst",
    [
        (404, "NO_DATABASE", "Deze organisatie heeft nog geen gehoste database."),
        (404, "NO_QGIS_PROJECT", "Er is nog geen QGIS-project voor dit project."),
        (503, "DB_UNAVAILABLE", "De database is nog niet bereikbaar."),
    ],
)
def test_qgis_project_laat_de_weigering_met_code_door(status, code, tekst):
    c, _ = client(json_response(status, {"statusCode": status, "code": code, "message": tekst}))
    with pytest.raises(ApiError) as fout:
        catalog.qgis_project(c, PROJECT_ID)
    assert (fout.value.status, fout.value.code, fout.value.message) == (status, code, tekst)


def test_een_weigering_zonder_code_van_een_oudere_server_blijft_zonder_code():
    body = {"statusCode": 404, "message": "Deze organisatie heeft nog geen gehoste database.", "error": "Not Found"}
    c, _ = client(json_response(404, body))
    with pytest.raises(ApiError) as fout:
        catalog.qgis_project(c, PROJECT_ID)
    assert fout.value.code is None and fout.value.status == 404


LOGIN = {
    "username": "els_utrecht",
    "password": "geheim-wachtwoord",
    "host": "db.motomo.nl",
    "port": 5432,
    "database": "motomo",
    "sslMode": "verify-full",
    "publicIp": None,
}


def test_db_login_vraagt_de_eigen_login_en_leest_de_velden():
    c, t = client(json_response(200, LOGIN))
    login = catalog.db_login(c, "db1")
    assert t.calls[0].url == f"{config.API_URL}/databases/db1/credentials?role=mijn"
    assert (login.username, login.host, login.port, login.database) == ("els_utrecht", "db.motomo.nl", 5432, "motomo")
    assert login.password == "geheim-wachtwoord"
    assert login.ssl_mode == "verify-full"


def test_db_login_laat_no_db_login_door():
    body = {"statusCode": 404, "code": "NO_DB_LOGIN", "message": "Je hebt op deze database (nog) geen eigen login."}
    c, _ = client(json_response(404, body))
    with pytest.raises(ApiError) as fout:
        catalog.db_login(c, "db1")
    assert fout.value.code == "NO_DB_LOGIN"


def test_het_wachtwoord_staat_nooit_in_een_repr_of_str():
    c, _ = client(json_response(200, LOGIN))
    login = catalog.db_login(c, "db1")
    for tekst in (repr(login), str(login), f"{login}", f"{login!r}", repr([login]), repr({"a": login})):
        assert "geheim-wachtwoord" not in tekst
    assert "els_utrecht" in repr(login)


def test_een_onvolledige_login_geeft_een_fout_zonder_het_wachtwoord():
    c, _ = client(json_response(200, {**LOGIN, "port": "vijf"}))
    with pytest.raises(ApiError) as fout:
        catalog.db_login(c, "db1")
    assert "geheim-wachtwoord" not in str(fout.value) + repr(fout.value)


def test_zonder_sessie_is_er_geen_aanroep():
    c, t = client(token=None)
    with pytest.raises(NotLoggedIn):
        catalog.projects(c)
    assert t.calls == []


@pytest.mark.parametrize(
    "code, woorden",
    [
        ("NO_DATABASE", "database"),
        ("NO_QGIS_PROJECT", "QGIS-project"),
        ("DB_UNAVAILABLE", "bereikbaar"),
        ("NO_DB_LOGIN", "login"),
    ],
)
def test_elke_weigering_heeft_een_eigen_uitleg(code, woorden):
    fout = ApiError(404, code, "tekst van de server")
    uitleg = catalog.uitleg(fout)
    assert woorden in uitleg and uitleg != "tekst van de server"


def test_uitleg_voor_de_rest_is_de_tekst_van_de_fout():
    assert catalog.uitleg(ApiError(500, None, "Misgegaan.")) == "Misgegaan."
    uitleggen = {
        catalog.uitleg(ApiError(404, c, "x"))
        for c in ("NO_DATABASE", "NO_QGIS_PROJECT", "DB_UNAVAILABLE", "NO_DB_LOGIN")
    }
    assert len(uitleggen) == 4
