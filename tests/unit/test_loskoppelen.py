# SPDX-License-Identifier: GPL-2.0-or-later
"""Een entiteit uit een project loskoppelen (#4428): de voorvertoning, de route en de teksten.

Het contract (motomoio/core, origin/main, 2026-12-19):
- `GET /org-catalog/projects/:id/entities/:entity/leaving` met `@Scopes('data:read')`; antwoord `{"entities": [...]}`
  (`CatalogLeavingPreviewDto`), de entiteiten die de catalogus van de organisatie zouden verlaten; leeg als een ander
  project haar nog houdt of als ze niet aan het project hangt. Vraagt niveau wijzigen, anders 403
  `PROJECT_NOT_EDITABLE` (`stack/apps/backend/src/org-catalog/org-catalog.controller.ts:156-165`,
  `stack/lib/dataset/src/dto/catalog-refusals.ts:63-70`).
- `DELETE /org-catalog/projects/:id/entities/:entity` met `@Scopes('catalog:write')` en `@HttpCode(204)`; alleen
  `?confirmed=true` bevestigt (`org-catalog.controller.ts:44-45,144-154`). Zonder bevestiging en met een entiteit die
  de catalogus verlaat: 409 `{"code":"ENTITY_LEAVES_CATALOG","entities":[...],"message":...}`
  (`catalog-error-http.ts:29-31`, `datacatalog/src/samenstellen/losmaken.ts:27-32`).
"""

from __future__ import annotations

import json

import pytest
from fakes import FakeTokens, FakeTransport, json_response
from nepdienst import NepDienst

from motomo import config
from motomo.api import catalog
from motomo.api.catalog import Project
from motomo.api.client import ApiClient
from motomo.api.errors import ApiError, NotLoggedIn, OngeldigVerzoek
from motomo.api.transport import Response
from motomo.auth.schrijfrecht import ACTIE_AFGEBROKEN, NietUitgevoerd
from motomo.core import loskoppelen

PID = "6f1c1d6a-0000-4000-8000-000000000001"
ANDER = "6f1c1d6a-0000-4000-8000-000000000002"
BASIS = f"https://api.example/org-catalog/projects/{PID}/entities"


@pytest.fixture(autouse=True)
def nep_hosts(monkeypatch):
    monkeypatch.setattr(config, "API_URL", "https://api.example")
    monkeypatch.setattr(config, "WEB_URL", "https://motomo.example")


def client(*antwoorden):
    transport = FakeTransport(*antwoorden)
    return ApiClient(transport, FakeTokens("geheim-token")), transport


def project(naam="Utrecht", werkgebied=False):
    return Project(
        id=PID,
        name=naam,
        area_kind="areas",
        has_shape=True,
        entities=("pand",),
        work_area=werkgebied,
        description=None,
        level="wijzigen",
    )


def fout(status, code=None, message="x", **details):
    return ApiError(status, code, message, details=details)


# -- de voorvertoning --------------------------------------------------------------------------------------------


def test_leaving_is_een_get_op_de_route_van_de_dienst_en_geeft_de_namen():
    c, t = client(json_response(200, {"entities": ["pand"]}))
    assert catalog.leaving(c, PID, "pand") == ("pand",)
    [aanroep] = t.calls
    assert aanroep.method == "GET"
    assert aanroep.url == f"{BASIS}/pand/leaving"
    assert aanroep.headers["Authorization"] == "Bearer geheim-token"


def test_leaving_leeg_betekent_dat_niets_de_catalogus_verlaat():
    c, _ = client(json_response(200, {"entities": []}))
    assert catalog.leaving(c, PID, "pand") == ()


@pytest.mark.parametrize(
    "antwoord",
    [
        Response(302, {"location": "https://elders.example/x"}, b'{"entities": []}'),
        Response(307, {"location": "https://elders.example/x"}, b""),
        Response(204, {}, b""),
        json_response(200, {}),
        json_response(200, []),
        json_response(200, {"entities": "pand"}),
        json_response(200, {"entities": [1]}),
        json_response(200, {"entities": ["Pand/../x"]}),
        Response(200, {}, b"<html>"),
    ],
)
def test_leaving_neemt_alleen_een_200_met_een_lijst_namen_aan(antwoord):
    c, _ = client(antwoord)
    with pytest.raises(ApiError) as gevangen:
        catalog.leaving(c, PID, "pand")
    assert gevangen.value.code == catalog.GEEN_BEVESTIGING
    tekst = loskoppelen.voorvertoning_mislukt(gevangen.value)
    assert tekst == loskoppelen.VOORVERTONING_ONBRUIKBAAR


def test_leaving_en_remove_entity_controleren_id_en_naam_zonder_netwerk():
    c, t = client()
    for id in ("..", "a/b?c", "", PID + "/.."):
        with pytest.raises(OngeldigVerzoek):
            catalog.leaving(c, id, "pand")
        with pytest.raises(OngeldigVerzoek):
            catalog.remove_entity(c, id, "pand", confirmed=True)
    for naam in ("", "Pand", "pand/../x", "pand?confirmed=true", "a" * 121):
        with pytest.raises(OngeldigVerzoek):
            catalog.leaving(c, PID, naam)
        with pytest.raises(OngeldigVerzoek):
            catalog.remove_entity(c, PID, naam, confirmed=True)
    assert t.calls == []


# -- het loskoppelen ---------------------------------------------------------------------------------------------


def test_remove_entity_is_een_delete_met_bevestiging_als_er_iets_de_catalogus_verlaat():
    c, t = client(Response(204, {}, b""))
    assert catalog.remove_entity(c, PID, "pand", confirmed=True) is None
    [aanroep] = t.calls
    assert aanroep.method == "DELETE"
    assert aanroep.url == f"{BASIS}/pand?confirmed=true"
    assert aanroep.body in (None, b"")
    assert aanroep.headers["Authorization"] == "Bearer geheim-token"


def test_remove_entity_zonder_bevestiging_stuurt_geen_confirmed():
    c, t = client(Response(204, {}, b""))
    catalog.remove_entity(c, PID, "pand", confirmed=False)
    assert t.calls[0].url == f"{BASIS}/pand"


@pytest.mark.parametrize(
    "antwoord",
    [
        Response(301, {"location": "https://elders.example/x"}, b""),
        Response(307, {"location": "https://elders.example/x"}, b""),
        json_response(200, {"ok": True}),
        Response(200, {}, b""),
        Response(202, {}, b""),
        Response(204, {}, b"iets"),
    ],
)
def test_remove_entity_neemt_alleen_een_204_zonder_lichaam_aan(antwoord):
    c, _ = client(antwoord)
    with pytest.raises(ApiError) as gevangen:
        catalog.remove_entity(c, PID, "pand", confirmed=True)
    uitkomst = loskoppelen.weigering(gevangen.value)
    assert uitkomst.onzeker is True and "niet zeker" in uitkomst.tekst


def test_delete_gaat_alleen_naar_de_geconfigureerde_dienst():
    c, t = client()
    for url in ("https://elders.example/org-catalog/x", "http://api.example/x", "https://api.example.evil.example/x"):
        with pytest.raises(ValueError):
            c.delete(url)
    assert t.calls == []


def test_delete_herhaalt_na_een_401_een_keer_met_een_ververst_token():
    transport = FakeTransport(json_response(401, {"statusCode": 401}), Response(204, {}, b""))
    antwoord = ApiClient(transport, FakeTokens("oud", "nieuw")).delete("https://api.example/x")
    assert antwoord.status == 204
    assert [c.method for c in transport.calls] == ["DELETE", "DELETE"]
    assert transport.calls[1].headers["Authorization"] == "Bearer nieuw"


def test_een_weigering_op_de_delete_is_een_apierror_met_de_code():
    lichaam = {"statusCode": 403, "error": "Forbidden", "code": "PROJECT_NOT_EDITABLE", "message": "Je mag dit niet."}
    c, _ = client(json_response(403, lichaam))
    with pytest.raises(ApiError) as gevangen:
        catalog.remove_entity(c, PID, "pand", confirmed=True)
    assert (gevangen.value.status, gevangen.value.code) == (403, "PROJECT_NOT_EDITABLE")


# -- de nepdienst gedraagt zich als main -------------------------------------------------------------------------


def nepdienst():
    dienst = NepDienst()
    dienst.projecten = [
        {"id": PID, "name": "A", "entities": ["pand", "perceel"], "level": "wijzigen"},
        {"id": ANDER, "name": "B", "entities": ["perceel"], "level": "zien"},
    ]
    dienst.entiteiten = [
        {"entity": "pand", "projectIds": [PID]},
        {"entity": "perceel", "projectIds": [PID, ANDER]},
    ]
    dienst.access_tokens["tok"] = {"data:read", "catalog:write"}
    return dienst, {"Authorization": "Bearer tok"}


def test_de_nepdienst_voorvertoning_en_bevestiging_zoals_main():
    dienst, kop = nepdienst()
    verlaat = dienst.request("GET", f"{BASIS}/pand/leaving", kop, None)
    assert json.loads(verlaat.body) == {"entities": ["pand"]}
    gedeeld = dienst.request("GET", f"{BASIS}/perceel/leaving", kop, None)
    assert json.loads(gedeeld.body) == {"entities": []}
    niet_bevestigd = dienst.request("DELETE", f"{BASIS}/pand", kop, None)
    assert niet_bevestigd.status == 409
    assert json.loads(niet_bevestigd.body)["code"] == "ENTITY_LEAVES_CATALOG"
    assert "statusCode" not in json.loads(niet_bevestigd.body)
    assert dienst.request("DELETE", f"{BASIS}/pand?confirmed=true", kop, None).status == 204
    assert [e["entity"] for e in dienst.entiteiten] == ["perceel"]
    assert dienst.request("DELETE", f"{BASIS}/perceel", kop, None).status == 204
    assert dienst.projecten[0]["entities"] == []
    ander = f"https://api.example/org-catalog/projects/{ANDER}/entities/perceel/leaving"
    zien = dienst.request("GET", ander, kop, None)
    assert json.loads(zien.body)["code"] == "PROJECT_NOT_EDITABLE"


# -- de bevestiging ----------------------------------------------------------------------------------------------


def test_bevestiging_als_de_entiteit_de_catalogus_verlaat_zegt_dat_ook_collegas_het_kwijt_zijn():
    tekst = loskoppelen.bevestiging(project(), "pand", ("pand",), {"pand": "Pand"})
    assert "Pand" in tekst.vraag and "Utrecht" in tekst.vraag
    assert "Pand (pand)" in tekst.uitleg
    assert "collega" in tekst.uitleg and "database" in tekst.uitleg
    assert tekst.verlaat is True


def test_bevestiging_als_een_ander_project_de_entiteit_houdt():
    tekst = loskoppelen.bevestiging(project(), "pand", (), {})
    assert "pand" in tekst.vraag
    assert tekst.uitleg == loskoppelen.BLIJFT
    # Leeg kan ook betekenen dat ze al los is: de tekst beweert niet dat een ander project haar houdt.
    assert "ander project" not in tekst.uitleg and "houdt" not in tekst.uitleg
    assert "niets" in tekst.uitleg and "catalogus" in tekst.uitleg
    assert tekst.verlaat is False


def test_bevestiging_noemt_het_werkgebied_en_kort_een_lange_lijst_in():
    namen = tuple(f"e{i}" for i in range(30))
    tekst = loskoppelen.bevestiging(project(werkgebied=True), "e0", namen, {})
    assert "(werkgebied)" in tekst.vraag
    assert "e19" in tekst.uitleg and "e20" not in tekst.uitleg
    assert "en nog 10" in tekst.uitleg


def test_gelukt_noemt_entiteit_en_project():
    tekst = loskoppelen.gelukt_tekst(project(), "pand", {"pand": "Pand"})
    assert "Pand" in tekst and "Utrecht" in tekst


# -- de tekst na de voorvertoning --------------------------------------------------------------------------------


def test_voorvertoning_een_weigering_met_code_toont_de_tekst_van_de_dienst():
    tekst = loskoppelen.voorvertoning_mislukt(fout(403, "PROJECT_NOT_EDITABLE", "Je mag dit project niet wijzigen."))
    assert tekst == "Je mag dit project niet wijzigen. Er is niets losgekoppeld."


@pytest.mark.parametrize("status,tekst", [(404, "Cannot GET /x"), (403, "Forbidden resource"), (404, "Not Found")])
def test_voorvertoning_zonder_code_een_eigen_zin_nooit_engels(status, tekst):
    uitkomst = loskoppelen.voorvertoning_mislukt(fout(status, None, tekst))
    assert tekst not in uitkomst
    assert uitkomst == loskoppelen.EIGEN_ZIN[status] + " Er is niets losgekoppeld."


def test_voorvertoning_zonder_antwoord_of_bij_een_storing():
    for f in (ApiError(0, None, "Geen verbinding met motomo."), fout(500, None, "Internal server error")):
        assert loskoppelen.voorvertoning_mislukt(f) == loskoppelen.VOORVERTONING_ONBRUIKBAAR
    assert loskoppelen.voorvertoning_mislukt(RuntimeError("Bearer geheim")) == loskoppelen.VOORVERTONING_ONBRUIKBAAR
    assert loskoppelen.voorvertoning_mislukt(fout(429, None, "Too Many Requests")) == loskoppelen.TE_VEEL
    assert loskoppelen.voorvertoning_mislukt(NotLoggedIn()) == "Niet ingelogd bij motomo."
    assert loskoppelen.voorvertoning_mislukt(OngeldigVerzoek("Kan niet.")) == "Kan niet."


# -- de tekst na het loskoppelen ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "status,code,tekst",
    [
        (403, "PROJECT_NOT_EDITABLE", "Je mag dit project niet wijzigen."),
        (404, "PROJECT_NOT_FOUND", "Project niet gevonden."),
    ],
)
def test_een_weigering_toont_de_tekst_van_de_dienst_en_dat_er_niets_is_gewijzigd(status, code, tekst):
    uitkomst = loskoppelen.weigering(fout(status, code, tekst))
    assert uitkomst.tekst == f"{tekst} Er is niets gewijzigd."
    assert uitkomst.onzeker is False


@pytest.mark.parametrize(
    "status,tekst",
    [(403, "Forbidden resource"), (404, "Not Found"), (409, "Conflict"), (403, "bearer niet toegestaan op deze route")],
)
def test_zonder_code_een_eigen_nederlandse_zin(status, tekst):
    uitkomst = loskoppelen.weigering(fout(status, None, tekst))
    assert tekst not in uitkomst.tekst
    assert "niets gewijzigd" in uitkomst.tekst
    assert uitkomst.onzeker is False


def test_een_409_omdat_de_stand_intussen_veranderde_noemt_wat_nu_zou_verdwijnen():
    uitkomst = loskoppelen.weigering(
        fout(409, "ENTITY_LEAVES_CATALOG", "Deze entiteit verdwijnt uit je catalogus.", entities=["pand"])
    )
    assert "intussen" in uitkomst.tekst.lower() and "pand" in uitkomst.tekst
    assert "niets gewijzigd" in uitkomst.tekst
    assert uitkomst.onzeker is False
    # Een lijst die er niet als namen uitziet, komt niet in de tekst.
    raar = loskoppelen.weigering(fout(409, "ENTITY_LEAVES_CATALOG", "x", entities=["<b>x</b>", 3]))
    assert "<b>" not in raar.tekst


def test_geen_antwoord_een_storing_of_een_onverwachte_fout_is_onzeker():
    for f in (
        ApiError(0, None, "Geen verbinding met motomo."),
        fout(500, None, "Internal server error"),
        fout(302, catalog.GEEN_BEVESTIGING, "x"),
        RuntimeError("Bearer geheim-token"),
    ):
        uitkomst = loskoppelen.weigering(f)
        assert uitkomst.onzeker is True
        assert "niet zeker" in uitkomst.tekst
        assert "geheim" not in uitkomst.tekst and "Internal" not in uitkomst.tekst


def test_een_afgebroken_schrijfactie_is_onzeker_en_annuleren_niet():
    afgebroken = loskoppelen.weigering(NietUitgevoerd(ACTIE_AFGEBROKEN))
    assert afgebroken.onzeker is True and afgebroken.tekst == loskoppelen.AFGEBROKEN
    zin = "Je koos Annuleren. Er is niets gewijzigd."
    geannuleerd = loskoppelen.weigering(NietUitgevoerd(zin))
    assert (geannuleerd.tekst, geannuleerd.onzeker) == (zin, False)
    assert loskoppelen.weigering(NotLoggedIn()).tekst == "Niet ingelogd bij motomo."
    assert loskoppelen.weigering(fout(429, None, "Too Many Requests")).tekst == loskoppelen.TE_VEEL_SCHRIJVEN


def test_bereikte_de_dienst_bepaalt_of_mijn_projecten_ververst():
    assert loskoppelen.bereikte_de_dienst(None) is True
    assert loskoppelen.bereikte_de_dienst(fout(403, "PROJECT_NOT_EDITABLE")) is True
    assert loskoppelen.bereikte_de_dienst(NietUitgevoerd(ACTIE_AFGEBROKEN)) is True
    assert loskoppelen.bereikte_de_dienst(RuntimeError("x")) is True
    assert loskoppelen.bereikte_de_dienst(NietUitgevoerd("Je koos Annuleren. Er is niets gewijzigd.")) is False
    assert loskoppelen.bereikte_de_dienst(NotLoggedIn()) is False
    assert loskoppelen.bereikte_de_dienst(OngeldigVerzoek("x")) is False
