# SPDX-License-Identifier: GPL-2.0-or-later
"""Een entiteit aan een project toevoegen (#4425): de route, de keuze van het project en de tekst bij een weigering.

Het contract (motomoio/core, origin/main, 2026-12-19):
- `PUT /org-catalog/projects/:id/entities/:entity` met `@Scopes('catalog:write')`, zonder lichaam; antwoord de
  `CatalogEntityDto` (`stack/apps/backend/src/org-catalog/org-catalog.controller.ts:138-142`). Idempotent: al gekoppeld
  is geen weigering (`stack/lib/datacatalog/src/samenstellen/catalogus.ts:58-68`).
- 403 `Je mag dit project niet wijzigen.` zonder niveau wijzigen (`catalog-project-actions.ts:18,203-205`), ook voor
  een project dat niet bestaat; 404 en 422 uit de catalogus (`catalog-error-http.ts`); 402 `DATABASE_FULL` met een
  tekst die de abonnementspagina noemt (`catalog-room-gate.ts:22-24,187`), 402 `DIRECT_*` (`direct-gate.ts:211,222`).
- `level` op elk project: `zien` of `wijzigen`; eigenaar en beheerder hebben `wijzigen` op elk project
  (`stack/lib/dataset/src/dto/org-catalog.ts:8,49-50`).
"""

from __future__ import annotations

import json

import pytest
from fakes import FakeTokens, FakeTransport, json_response
from nepdienst import NepDienst

from motomo import config
from motomo.api import catalog, links
from motomo.api.catalog import Project
from motomo.api.client import ApiClient
from motomo.api.errors import ApiError, NotLoggedIn, OngeldigVerzoek
from motomo.api.transport import Response
from motomo.auth.schrijfrecht import NietUitgevoerd
from motomo.core import toevoegen

PID = "6f1c1d6a-0000-4000-8000-000000000001"


@pytest.fixture(autouse=True)
def nep_hosts(monkeypatch):
    monkeypatch.setattr(config, "API_URL", "https://api.example")
    monkeypatch.setattr(config, "WEB_URL", "https://motomo.example")


def project(id=PID, naam="Utrecht", entiteiten=(), level="wijzigen", werkgebied=False):
    return Project(
        id=id,
        name=naam,
        area_kind="areas",
        has_shape=True,
        entities=tuple(entiteiten),
        work_area=werkgebied,
        description=None,
        level=level,
    )


def client(*antwoorden):
    transport = FakeTransport(*antwoorden)
    return ApiClient(transport, FakeTokens("geheim-token")), transport


# -- de route ---------------------------------------------------------------------------------------------------


def test_projects_leest_het_niveau_van_de_aanroeper():
    c, _ = client(
        json_response(
            200,
            [
                {"id": "a", "name": "A", "level": "wijzigen"},
                {"id": "b", "name": "B", "level": "zien"},
                {"id": "c", "name": "C"},
                {"id": "d", "name": "D", "level": "alles"},
            ],
        )
    )
    a, b, c_, d = catalog.projects(c)
    assert (a.level, a.mag_wijzigen) == ("wijzigen", True)
    assert (b.level, b.mag_wijzigen) == ("zien", False)
    # Zonder (bekend) niveau geen gok: dan mag de gebruiker er niets mee.
    assert (c_.level, c_.mag_wijzigen) == (None, False)
    assert (d.level, d.mag_wijzigen) == (None, False)


def test_add_entity_is_een_put_zonder_lichaam_op_de_route_van_de_dienst():
    antwoord = {"entity": "pand", "known": True, "refresh": "auto", "aspects": [], "projectIds": [PID]}
    c, t = client(json_response(200, antwoord))
    entiteit = catalog.add_entity(c, PID, "pand")
    [aanroep] = t.calls
    assert aanroep.method == "PUT"
    assert aanroep.url == f"https://api.example/org-catalog/projects/{PID}/entities/pand"
    assert aanroep.body in (None, b"")
    assert aanroep.headers["Authorization"] == "Bearer geheim-token"
    assert entiteit is not None and entiteit.entity == "pand" and entiteit.project_ids == (PID,)


def test_add_entity_weigert_een_project_id_dat_geen_uuid_is_zonder_netwerk():
    c, t = client()
    for id in ("..", ".", "a/b?c", "", PID + "/..", PID.upper()[:-1]):
        with pytest.raises(OngeldigVerzoek) as fout:
            catalog.add_entity(c, id, "pand")
        assert "niets gewijzigd" in str(fout.value)
    assert t.calls == []
    uitkomst = toevoegen.weigering(OngeldigVerzoek(catalog.ONGELDIG_PROJECT))
    assert (uitkomst.tekst, uitkomst.onzeker) == (catalog.ONGELDIG_PROJECT, False)


@pytest.mark.parametrize(
    "antwoord",
    [
        Response(307, {"location": "https://elders.example/x"}, b""),
        Response(308, {"location": "https://elders.example/x"}, b""),
        json_response(200, {}),
        json_response(204, None),
        json_response(200, {"entity": "perceel", "aspects": [], "projectIds": [PID]}),
        json_response(200, [{"entity": "pand"}]),
    ],
)
def test_add_entity_neemt_alleen_een_2xx_met_dezelfde_entiteit_aan(antwoord):
    c, _ = client(antwoord)
    with pytest.raises(ApiError) as fout:
        catalog.add_entity(c, PID, "pand")
    uitkomst = toevoegen.weigering(fout.value)
    assert uitkomst.onzeker is True and "niet zeker" in uitkomst.tekst


def test_add_entity_weigert_een_naam_die_geen_entiteit_kan_zijn_zonder_netwerk():
    c, t = client()
    for naam in ("", "Pand", "pand/../x", "1pand", "a" * 121, "pand?x=1"):
        with pytest.raises(OngeldigVerzoek):
            catalog.add_entity(c, PID, naam)
    assert t.calls == []


def test_kan_entiteit_zijn_volgt_de_regel_van_de_route():
    # ENTITY_NAME in stack/apps/backend/src/org-catalog/entity-param.pipe.ts:3
    assert all(catalog.kan_entiteit_zijn(naam) for naam in ("pand", "_x1", "a" * 120))
    assert not catalog.kan_entiteit_zijn("a" * 121) and not catalog.kan_entiteit_zijn("Pand")


def test_put_json_gaat_alleen_naar_de_geconfigureerde_dienst():
    c, t = client()
    for url in ("https://elders.example/org-catalog/x", "http://api.example/x", "https://api.example.evil.example/x"):
        with pytest.raises(ValueError):
            c.put_json(url)
    assert t.calls == []


def test_put_json_herhaalt_na_een_401_een_keer_met_een_ververst_token():
    transport = FakeTransport(json_response(401, {"statusCode": 401}), json_response(200, {"ok": True}))
    tokens = FakeTokens("oud", "nieuw")
    antwoord, data = ApiClient(transport, tokens).put_json("https://api.example/x")
    assert data == {"ok": True}
    assert [c.method for c in transport.calls] == ["PUT", "PUT"]
    assert transport.calls[1].headers["Authorization"] == "Bearer nieuw"


# -- links ----------------------------------------------------------------------------------------------------


def test_links_naar_motomo():
    assert links.entiteit_url("pand") == "https://motomo.example/mijn-data/entiteiten/pand"
    assert links.entiteit_url("a b/c") == "https://motomo.example/mijn-data/entiteiten/a%20b%2Fc"
    assert links.abonnement_url() == "https://motomo.example/abonnement"
    assert links.projecten_url() == "https://motomo.example/mijn-data/projecten"


# -- de keuze van het project -----------------------------------------------------------------------------------


def test_keuze_toont_alleen_projecten_waarop_je_mag_wijzigen_zonder_de_entiteit_werkgebied_eerst():
    projecten = (
        project("a", "Alpha"),
        project("b", "Beta", level="zien"),
        project("c", "Gamma", entiteiten=("pand",)),
        project("w", "Werk", werkgebied=True),
    )
    keuze = toevoegen.keuze(projecten, "pand")
    assert [p.id for p in keuze.kandidaten] == ["w", "a"]
    assert keuze.reden is None


def test_keuze_zonder_project_met_wijzigen_zegt_dat():
    keuze = toevoegen.keuze((project("b", level="zien"), project("c", level=None)), "pand")
    assert keuze.kandidaten == ()
    assert keuze.reden == toevoegen.GEEN_PROJECT


def test_keuze_als_de_entiteit_al_in_elk_project_met_wijzigen_staat_zegt_dat():
    keuze = toevoegen.keuze(
        (project("a", entiteiten=("pand",)), project("b", level="zien"), project("c", entiteiten=("pand", "x"))),
        "pand",
    )
    assert keuze.kandidaten == ()
    assert keuze.reden == toevoegen.OVERAL_AL


def test_projectlabel_noemt_het_werkgebied():
    assert toevoegen.projectlabel(project(naam="Utrecht")) == "Utrecht"
    assert toevoegen.projectlabel(project(naam="Voorst", werkgebied=True)) == "Voorst (werkgebied)"


# -- de tekst na de aanroep -------------------------------------------------------------------------------------


def fout(status, code=None, message="x"):
    return ApiError(status, code, message)


def test_402_toont_de_tekst_van_de_dienst_met_de_knop_naar_het_abonnement():
    tekst = "Dit past niet in je database. Kies meer opslag op de pagina Abonnement: https://motomo.example/abonnement."
    for code in ("DATABASE_FULL", "DIRECT_NOT_BOUGHT", "DIRECT_BAND_CHANGES", "IETS_NIEUWS"):
        uitkomst = toevoegen.weigering(fout(402, code, tekst))
        assert uitkomst.abonnement is True, code
        assert uitkomst.onzeker is False
        assert uitkomst.tekst.startswith(tekst)
        assert "niets gewijzigd" in uitkomst.tekst
    # Zonder code: de knop op de status, en een eigen zin (een tekst zonder code kan Engels zijn).
    uitkomst = toevoegen.weigering(fout(402, None, "Payment needed"))
    assert uitkomst.abonnement is True
    assert uitkomst.tekst == toevoegen.EIGEN_ZIN[402] + " Er is niets gewijzigd."


def test_de_code_gaat_voor_de_status():
    # Een bekende code van het abonnement telt ook als de status anders zou zijn; een andere code niet.
    assert toevoegen.weigering(fout(403, "DATABASE_FULL", "Vol.")).abonnement is True
    niet_wijzigen = fout(402, "PROJECT_NOT_EDITABLE", "Je mag dit project niet wijzigen.")
    assert toevoegen.weigering(niet_wijzigen).abonnement is False


@pytest.mark.parametrize(
    "status,code,tekst",
    [
        (403, "PROJECT_NOT_EDITABLE", "Je mag dit project niet wijzigen."),
        (404, "PROJECT_NOT_FOUND", "Project niet gevonden."),
        (404, "ENTITY_NOT_FOUND", "Entiteit niet gevonden."),
        (422, "ENTITY_NOT_A_TABLE", "Deze entiteit kan nog niet in een project: hij is niet als tabel te leveren."),
        (409, "IETS", "Iemand anders wijzigde dit net."),
        (403, "LIVE_ACCESS_REQUIRED", "Live data vraagt losse toegang."),
    ],
)
def test_een_weigering_toont_de_tekst_van_de_dienst_en_dat_er_niets_is_gewijzigd(status, code, tekst):
    uitkomst = toevoegen.weigering(fout(status, code, tekst))
    assert uitkomst.tekst == f"{tekst} Er is niets gewijzigd."
    assert (uitkomst.abonnement, uitkomst.onzeker) == (False, False)


@pytest.mark.parametrize(
    "status,tekst",
    [
        (404, "Not Found"),
        (403, "Forbidden"),
        (400, "Bad Request"),
        (409, "Conflict"),
        (422, "Unprocessable Entity"),
        (404, "Cannot PUT /org-catalog/projects/x/entities/pand"),
        (400, "property name should not exist"),
    ],
)
def test_een_engelse_standaardtekst_wordt_nooit_getoond(status, tekst):
    uitkomst = toevoegen.weigering(fout(status, None, tekst))
    assert tekst not in uitkomst.tekst
    assert "niets gewijzigd" in uitkomst.tekst
    assert "{" not in uitkomst.tekst


@pytest.mark.parametrize(
    "status,tekst",
    [
        (403, "Not a member of the active organization"),  # org-context.guard.ts:61,81 op main
        (403, "Forbidden resource"),
        (404, "Entiteit niet gevonden."),
        (409, "Iemand anders wijzigde dit net."),
    ],
)
def test_zonder_code_een_eigen_zin_per_status_nooit_de_tekst_van_de_dienst(status, tekst):
    uitkomst = toevoegen.weigering(fout(status, None, tekst))
    assert uitkomst.tekst == toevoegen.EIGEN_ZIN[status] + " Er is niets gewijzigd."


def test_te_veel_verzoeken_krijgt_een_eigen_zin():
    for f in (fout(429, None, "ThrottlerException: Too Many Requests"), fout(429, "TOO_MANY", "Slow down")):
        uitkomst = toevoegen.weigering(f)
        assert uitkomst.tekst == toevoegen.TE_VEEL
        assert "Throttler" not in uitkomst.tekst and uitkomst.onzeker is False


def test_een_code_met_een_engelse_standaardtekst_geeft_toch_een_eigen_zin():
    # ENTITY_PARAM op main: code ENTITY_NOT_FOUND met de tekst 'Not Found' (entity-param.pipe.ts).
    uitkomst = toevoegen.weigering(fout(404, "ENTITY_NOT_FOUND", "Not Found"))
    assert uitkomst.tekst == toevoegen.EIGEN_ZIN[404] + " Er is niets gewijzigd."


def test_de_weigeringen_van_de_nepdienst_hebben_de_vorm_van_main():
    dienst = NepDienst()
    dienst.projecten = [{"id": PID, "name": "A", "entities": [], "level": "zien"}]
    dienst.access_tokens["tok"] = {"catalog:write"}
    kop = {"Authorization": "Bearer tok"}
    niet = dienst.request("PUT", f"https://api.example/org-catalog/projects/{PID}/entities/pand", kop, None)
    assert json.loads(niet.body) == {
        "statusCode": 403,
        "error": "Forbidden",
        "code": "PROJECT_NOT_EDITABLE",
        "message": "Je mag dit project niet wijzigen.",
    }
    naam = dienst.request("PUT", f"https://api.example/org-catalog/projects/{PID}/entities/Pand", kop, None)
    assert json.loads(naam.body)["code"] == "ENTITY_NOT_FOUND"
    dienst.zonder_codes = True  # een dienst van vóór #4423
    oud = dienst.request("PUT", f"https://api.example/org-catalog/projects/{PID}/entities/pand", kop, None)
    assert "code" not in json.loads(oud.body)


def test_geen_antwoord_of_een_storing_is_onzeker():
    for f in (ApiError(0, None, "Geen verbinding met motomo."), fout(500, None, "Internal server error"), fout(503)):
        uitkomst = toevoegen.weigering(f)
        assert uitkomst.onzeker is True
        assert "niet zeker" in uitkomst.tekst
        assert "Internal" not in uitkomst.tekst
        assert "gelukt" not in uitkomst.tekst.replace("niet zeker", "")


def test_een_afgebroken_schrijfactie_is_onzeker():
    from motomo.auth.schrijfrecht import ACTIE_AFGEBROKEN

    uitkomst = toevoegen.weigering(NietUitgevoerd(ACTIE_AFGEBROKEN))
    assert uitkomst.onzeker is True
    assert uitkomst.tekst == toevoegen.AFGEBROKEN


def test_niet_uitgevoerd_en_niet_ingelogd_geven_hun_eigen_zin():
    zin = "Je koos Annuleren. Er is niets gewijzigd."
    assert toevoegen.weigering(NietUitgevoerd(zin)).tekst == zin
    assert toevoegen.weigering(NotLoggedIn()).tekst == "Niet ingelogd bij motomo."


def test_een_onverwachte_fout_geeft_een_vaste_zin_zonder_de_tekst():
    uitkomst = toevoegen.weigering(RuntimeError("Bearer geheim-token"))
    assert "geheim" not in uitkomst.tekst
    assert uitkomst.onzeker is True


def test_gelukt_noemt_project_en_mijn_projecten():
    tekst = toevoegen.gelukt_tekst(project(naam="Utrecht"))
    assert "Utrecht" in tekst and "Mijn projecten" in tekst
