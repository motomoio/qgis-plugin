# SPDX-License-Identifier: GPL-2.0-or-later
"""Een nieuw project maken met een eigen vorm (#4426): de controle van naam, omschrijving en vorm, de route en de
teksten.

Het contract (motomoio/core, origin/main, 2026-12-25):
- `POST /org-catalog/projects` met `@Scopes('catalog:write')`; lichaam `CatalogProjectInputDto`: `name` (verplicht,
  hooguit 120 tekens na trimmen), `description` (optioneel, hooguit 500 na trimmen), `area` (`Bounds`); de
  ValidationPipe weigert elk ander veld (`org-catalog.controller.ts:70-74`, `dto/project-input.dto.ts`,
  `datacatalog/src/samenstellen/project.ts:5-47`, `main.ts:64-70`).
- Een eigen vorm is `{"kind": "shape", "geometry": Polygon | MultiPolygon}` in WGS84, ringen van minstens 4 gesloten
  posities (`dataset/src/base.ts:59`, `shape.ts:43-57,75-79`); meer dan 40.000 posities is 400 `AREA_INVALID`
  (`dataset/src/org-catalog.ts:57-60`); het lichaam mag hooguit 1 MB zijn (`main.ts:61`), de web-app houdt 900 kB
  aan (`shape.ts:7-12`). Een lege vorm is 400 `AREA_EMPTY` (`catalog-projects.service.ts:98`).
- Het antwoord is een `CatalogProjectDto` (Nest: 201); een project maken gaat niet langs de poorten van het
  abonnement (`catalog-project-actions.ts:75-80`).
"""

from __future__ import annotations

import json

import pytest
from fakes import FakeTokens, FakeTransport, json_response
from nepdienst import NepDienst

from motomo import config
from motomo.api import catalog
from motomo.api.client import ApiClient, json_lichaam
from motomo.api.errors import ApiError, NotLoggedIn
from motomo.api.transport import Response
from motomo.auth.schrijfrecht import ACTIE_AFGEBROKEN, NietUitgevoerd
from motomo.core import nieuw_project as np

PID = "6f1c1d6a-0000-4000-8000-0000000000aa"
URL = "https://api.example/org-catalog/projects"
VIERKANT = {"type": "Polygon", "coordinates": [[[5.0, 52.0], [5.1, 52.0], [5.1, 52.1], [5.0, 52.1], [5.0, 52.0]]]}


@pytest.fixture(autouse=True)
def nep_hosts(monkeypatch):
    monkeypatch.setattr(config, "API_URL", "https://api.example")
    monkeypatch.setattr(config, "WEB_URL", "https://motomo.example")


def client(*antwoorden):
    transport = FakeTransport(*antwoorden)
    return ApiClient(transport, FakeTokens("geheim-token")), transport


def gebied():
    return np.vorm(VIERKANT, "het kaartbeeld", 77.5)


def dto(**anders):
    data = {
        "id": PID,
        "name": "Nieuw",
        "area": {"kind": "shape"},
        "shape": {"key": "k", "areaKm2": 77.5, "fixedAt": "2026-12-25T10:00:00Z"},
        "entities": [],
        "level": "wijzigen",
        "workArea": False,
        "description": None,
    }
    data.update(anders)
    return data


def fout(status, code=None, message="x", **details):
    return ApiError(status, code, message, details=details)


# -- de vorm -----------------------------------------------------------------------------------------------------


def test_een_vlak_wordt_een_shape_in_wgs84_op_zes_decimalen_zonder_hoogte():
    geometrie = {
        "type": "Polygon",
        "coordinates": [
            [
                [5.12345678, 52.1, 3.0],
                [5.2, 52.1, 3.0],
                [5.2, 52.2, 3.0],
                [5.12345678, 52.2, 3.0],
                [5.12345678, 52.1, 3.0],
            ]
        ],
    }
    g = np.vorm(geometrie, "het kaartbeeld", 80.0)
    assert g.area == {
        "kind": "shape",
        "geometry": {
            "type": "Polygon",
            "coordinates": [[[5.123457, 52.1], [5.2, 52.1], [5.2, 52.2], [5.123457, 52.2], [5.123457, 52.1]]],
        },
    }
    assert g.punten == 5
    assert g.km2 == 80.0


def test_een_multipolygoon_met_een_gat_blijft_een_multipolygoon_met_gat():
    buiten = [[4.0, 51.0], [4.5, 51.0], [4.5, 51.5], [4.0, 51.5], [4.0, 51.0]]
    gat = [[4.1, 51.1], [4.2, 51.1], [4.2, 51.2], [4.1, 51.2], [4.1, 51.1]]
    tweede = [[6.0, 52.0], [6.1, 52.0], [6.1, 52.1], [6.0, 52.0]]
    g = np.vorm({"type": "MultiPolygon", "coordinates": [[buiten, gat], [tweede]]}, "x", 1.0)
    assert g.area["geometry"] == {"type": "MultiPolygon", "coordinates": [[buiten, gat], [tweede]]}
    assert g.punten == 14


def test_een_multipolygoon_met_een_deel_wordt_een_polygoon():
    g = np.vorm({"type": "MultiPolygon", "coordinates": [VIERKANT["coordinates"]]}, "x", 1.0)
    assert g.area["geometry"] == VIERKANT


def test_dubbele_punten_na_afronden_vallen_weg_en_een_te_klein_gat_ook():
    buiten = [[5.0, 52.0], [5.0000001, 52.0], [5.1, 52.0], [5.1, 52.1], [5.0, 52.1], [5.0, 52.0]]
    gat = [[5.05, 52.05], [5.0500001, 52.05], [5.0500002, 52.0500001], [5.05, 52.05]]
    g = np.vorm({"type": "Polygon", "coordinates": [buiten, gat]}, "x", 1.0)
    assert g.area["geometry"] == VIERKANT


@pytest.mark.parametrize(
    "geometrie",
    [
        None,
        {"type": "LineString", "coordinates": [[5, 52], [6, 53]]},
        {"type": "Point", "coordinates": [5, 52]},
        {"type": "GeometryCollection", "geometries": []},
        {"type": "Polygon", "coordinates": "x"},
        {"type": "Polygon", "coordinates": [[["a", 52], [5, 53], [6, 53], ["a", 52]]]},
        {"type": "Polygon", "coordinates": [[[True, 52], [5, 53], [6, 53], [True, 52]]]},
        {"type": "Polygon", "coordinates": [[[float("nan"), 52], [5, 53], [6, 53], [float("nan"), 52]]]},
    ],
)
def test_wat_geen_vlak_is_wordt_niet_verstuurd(geometrie):
    with pytest.raises(np.GebiedFout) as gevangen:
        np.vorm(geometrie, "x", 1.0)
    assert gevangen.value.message == np.GEEN_VLAK


def test_een_vorm_die_na_afronden_niets_overhoudt_is_leeg():
    punt = [5.0, 52.0]
    with pytest.raises(np.GebiedFout) as gevangen:
        np.vorm({"type": "Polygon", "coordinates": [[punt, [5.0000001, 52.0], [5.0, 52.0000001], punt]]}, "x", 1.0)
    assert gevangen.value.message == np.LEEG
    with pytest.raises(np.GebiedFout) as gevangen:
        np.vorm({"type": "MultiPolygon", "coordinates": []}, "x", 1.0)
    assert gevangen.value.message == np.LEEG


def test_een_vorm_zonder_oppervlak_wordt_niet_verstuurd():
    with pytest.raises(np.GebiedFout) as gevangen:
        np.vorm(VIERKANT, "x", 0.0)
    assert gevangen.value.message == np.GEEN_OPPERVLAK


@pytest.mark.parametrize("positie", [[181.0, 52.0], [5.0, 90.5], [-180.5, 0.0], [155000.0, 463000.0]])
def test_een_positie_buiten_wgs84_wordt_niet_verstuurd(positie):
    ring = [positie, [5.1, 52.0], [5.1, 52.1], positie]
    with pytest.raises(np.GebiedFout) as gevangen:
        np.vorm({"type": "Polygon", "coordinates": [ring]}, "x", 1.0)
    assert gevangen.value.message == np.BUITEN_WGS84


def test_een_rand_over_de_datumgrens_wordt_niet_verstuurd():
    # Zo komt een kaartbeeld breder dan de wereld terug na het omrekenen: de lengte slaat om.
    ring = [[170.0, 10.0], [-170.0, 10.0], [-170.0, 20.0], [170.0, 20.0], [170.0, 10.0]]
    with pytest.raises(np.GebiedFout) as gevangen:
        np.vorm({"type": "Polygon", "coordinates": [ring]}, "x", 1.0)
    assert gevangen.value.message == np.BUITEN_WGS84


def ring_met(n, lon=5.0, lat=52.0):
    """Een gesloten ring van precies `n` posities, allemaal anders na afronden."""
    punten = [[round(lon + i * 1e-5, 6), round(lat + (i % 2) * 1e-5, 6)] for i in range(n - 1)]
    return punten + [punten[0]]


def test_de_grens_op_het_aantal_punten_is_die_van_de_dienst():
    assert np.MAX_PUNTEN == 40_000
    g = np.vorm({"type": "Polygon", "coordinates": [ring_met(40_000)]}, "x", 1.0)
    assert g.punten == 40_000
    with pytest.raises(np.GebiedFout) as gevangen:
        np.vorm({"type": "Polygon", "coordinates": [ring_met(40_001)]}, "x", 1.0)
    assert "40.000" in gevangen.value.message and "40.001" in gevangen.value.message
    assert "Vereenvoudig" in gevangen.value.message


def test_onder_de_grens_op_punten_maar_boven_900_kb_wordt_niet_verstuurd():
    # Lange coördinaten: 39.000 posities van ruim 25 tekens passen niet in 900 kB.
    ring = ring_met(39_000, lon=-179.123456, lat=-89.123456)
    g = np.vorm({"type": "Polygon", "coordinates": [ring]}, "x", 1.0)
    with pytest.raises(np.GebiedFout) as gevangen:
        np.invoer("Nieuw", "", g)
    assert gevangen.value.message == np.TE_GROOT
    assert np.MAX_BYTES == 900_000


# -- naam en omschrijving ----------------------------------------------------------------------------------------


def test_invoer_trimt_en_laat_een_lege_omschrijving_weg():
    invoer = np.invoer("  Nieuw  ", "   ", gebied())
    assert (invoer.naam, invoer.omschrijving) == ("Nieuw", None)
    assert np.lichaam(invoer) == {"name": "Nieuw", "area": gebied().area}
    met = np.invoer("Nieuw", "  Voor de wijk  ", gebied())
    assert np.lichaam(met) == {"name": "Nieuw", "area": gebied().area, "description": "Voor de wijk"}


@pytest.mark.parametrize(
    ("naam", "omschrijving", "melding"),
    [
        ("", "", np.NAAM_ONTBREEKT),
        ("   ", "", np.NAAM_ONTBREEKT),
        ("a" * 121, "", np.NAAM_TE_LANG),
        ("😀" * 61, "", np.NAAM_TE_LANG),  # de dienst telt UTF-16: 122 tekens
        ("Nieuw", "a" * 501, np.OMSCHRIJVING_TE_LANG),
    ],
)
def test_naam_en_omschrijving_volgen_de_grenzen_van_de_dienst(naam, omschrijving, melding):
    with pytest.raises(np.GebiedFout) as gevangen:
        np.invoer(naam, omschrijving, gebied())
    assert gevangen.value.message == melding


def test_precies_op_de_grens_mag():
    invoer = np.invoer("a" * 120, "b" * 500, gebied())
    assert len(invoer.naam) == 120 and len(invoer.omschrijving or "") == 500


# -- de route ----------------------------------------------------------------------------------------------------


def test_create_project_is_een_post_met_compacte_json_op_de_route_van_de_dienst():
    c, t = client(json_response(201, dto()))
    invoer = np.invoer("Nieuw", "Omschrijving", gebied())
    project = catalog.create_project(c, np.lichaam(invoer))
    assert project.id == PID and project.name == "Nieuw" and project.mag_wijzigen
    [aanroep] = t.calls
    assert (aanroep.method, aanroep.url) == ("POST", URL)
    assert aanroep.headers["Authorization"] == "Bearer geheim-token"
    assert aanroep.headers["Content-Type"] == "application/json"
    assert aanroep.body == json_lichaam(np.lichaam(invoer))
    assert b" " not in aanroep.body.replace(b"Omschrijving", b"")
    assert json.loads(aanroep.body) == {"name": "Nieuw", "description": "Omschrijving", "area": gebied().area}


@pytest.mark.parametrize(
    "antwoord",
    [
        Response(302, {"location": "https://elders.example/x"}, json.dumps(dto()).encode()),
        Response(307, {"location": "https://elders.example/x"}, b""),
        Response(201, {}, b""),
        Response(204, {}, b""),
        json_response(200, {}),
        json_response(201, []),
        json_response(201, dto(id="niet-een-uuid")),
        json_response(201, dto(name=None)),
        json_response(201, {"id": "project-1"}),
    ],
)
def test_create_project_neemt_alleen_een_2xx_met_een_project_aan(antwoord):
    c, t = client(antwoord)
    with pytest.raises(ApiError) as gevangen:
        catalog.create_project(c, np.lichaam(np.invoer("Nieuw", "", gebied())))
    assert gevangen.value.code == catalog.GEEN_BEVESTIGING
    assert len(t.calls) == 1  # nooit stil opnieuw: dan kan er een tweede project komen
    uitkomst = np.weigering(gevangen.value)
    assert uitkomst.onzeker is True and uitkomst.tekst == np.ONZEKER


def test_create_project_herhaalt_niet_na_een_storing_of_geen_antwoord():
    for antwoord in (json_response(502, {"statusCode": 502}), ApiError(0, None, "Geen verbinding met motomo.")):
        c, t = client(antwoord)
        with pytest.raises(ApiError):
            catalog.create_project(c, np.lichaam(np.invoer("Nieuw", "", gebied())))
        assert len(t.calls) == 1


def test_post_naar_dienst_gaat_alleen_naar_de_geconfigureerde_dienst():
    c, t = client()
    for url in ("https://elders.example/org-catalog/projects", "http://api.example/x", "https://api.example.evil.example/x"):
        with pytest.raises(ValueError):
            c.post_naar_dienst(url, {"name": "x"})
    assert t.calls == []


def test_post_naar_dienst_herhaalt_na_een_401_een_keer_met_een_ververst_token():
    transport = FakeTransport(json_response(401, {"statusCode": 401}), json_response(201, dto()))
    antwoord, data = ApiClient(transport, FakeTokens("oud", "nieuw")).post_naar_dienst(URL, {"name": "x"})
    assert antwoord.status == 201 and data["id"] == PID
    assert [c.method for c in transport.calls] == ["POST", "POST"]
    assert transport.calls[1].headers["Authorization"] == "Bearer nieuw"


# -- de teksten --------------------------------------------------------------------------------------------------


def test_een_weigering_met_code_toont_de_tekst_van_de_dienst_en_dat_er_niets_is_aangemaakt():
    w = np.weigering(fout(400, "AREA_INVALID", "Kies een geldig gebied voor het project."))
    assert w.tekst == "Kies een geldig gebied voor het project. " + np.NIETS_AANGEMAAKT
    assert not w.onzeker and not w.abonnement


@pytest.mark.parametrize(
    ("status", "tekst"),
    [
        (400, "Bad Request"),
        (400, "area must be an object"),
        (403, "bearer niet toegestaan op deze route"),
        (403, "Forbidden resource"),
        (413, "request entity too large"),
        (422, "Unprocessable Entity"),
        (409, "Conflict"),
    ],
)
def test_zonder_code_een_eigen_nederlandse_zin(status, tekst):
    w = np.weigering(fout(status, None, tekst))
    assert tekst not in w.tekst
    assert w.tekst.endswith(np.NIETS_AANGEMAAKT)
    assert not w.onzeker


def test_te_groot_voor_de_dienst_zegt_vereenvoudigen():
    assert "Vereenvoudig" in np.weigering(fout(413, None, "x")).tekst


def test_402_geeft_de_knop_naar_het_abonnement():
    w = np.weigering(fout(402, "DATABASE_FULL", "Je database is vol."))
    assert w.abonnement and w.tekst.startswith("Je database is vol.")
    assert np.weigering(fout(402, None, "Payment Required")).abonnement
    assert not np.weigering(fout(400, "AREA_INVALID", "x")).abonnement


def test_te_veel_verzoeken():
    assert np.weigering(fout(429, None, "Too Many Requests")).tekst == np.TE_VEEL


@pytest.mark.parametrize("status", [0, 500, 502, 503, 301])
def test_geen_antwoord_een_storing_of_een_omleiding_is_onzeker(status):
    w = np.weigering(fout(status, None, "x"))
    assert w.onzeker and w.tekst == np.ONZEKER


def test_een_afgebroken_schrijfactie_is_onzeker_en_annuleren_niet():
    assert np.weigering(NietUitgevoerd(ACTIE_AFGEBROKEN)).onzeker
    w = np.weigering(NietUitgevoerd("Je koos Annuleren. Er is niets gewijzigd."))
    assert not w.onzeker and w.tekst == "Je koos Annuleren. Er is niets gewijzigd."
    assert np.weigering(NotLoggedIn()).tekst == NotLoggedIn().message


def test_een_onverwachte_fout_geeft_een_vaste_zin_zonder_de_tekst():
    w = np.weigering(RuntimeError("Bearer geheim-token"))
    assert "geheim" not in w.tekst and w.onzeker


def test_gelukt_noemt_naam_gebied_en_oppervlak():
    tekst = np.gelukt_tekst("Nieuw", gebied())
    assert "Nieuw" in tekst and "het kaartbeeld" in tekst and "77,5 km²" in tekst


@pytest.mark.parametrize(
    ("km2", "tekst"), [(0.004, "0,004"), (0.25, "0,25"), (7.26, "7,3"), (77.5, "77,5"), (1234.4, "1.234")]
)
def test_oppervlak_in_nederlandse_notatie(km2, tekst):
    assert np.km2_tekst(km2) == tekst + " km²"


# -- de nepdienst gedraagt zich als main -------------------------------------------------------------------------


def test_de_nepdienst_maakt_een_project_zoals_main():
    dienst = NepDienst()
    dienst.access_tokens["tok"] = {"data:read", "catalog:write"}
    kop = {"Authorization": "Bearer tok", "Content-Type": "application/json"}
    lichaam = json_lichaam(np.lichaam(np.invoer(" Nieuw ", "", gebied())))
    antwoord = dienst.request("POST", URL, kop, lichaam)
    assert antwoord.status == 201
    data = json.loads(antwoord.body)
    assert data["name"] == "Nieuw" and data["area"] == {"kind": "shape"} and data["level"] == "wijzigen"
    assert catalog.UUID.fullmatch(data["id"])
    assert [p["id"] for p in dienst.projecten] == [data["id"]]
    # Een veld dat de route niet kent, een lege naam of te veel punten: 400, en geen project.
    for fout_lichaam, code in (
        ({"name": "x", "area": gebied().area, "extra": 1}, None),
        ({"name": " ", "area": gebied().area}, "PROJECT_INVALID"),
        ({"name": "x", "area": {"kind": "shape", "geometry": {"type": "Polygon", "coordinates": [ring_met(40_001)]}}},
         "AREA_INVALID"),
    ):
        antwoord = dienst.request("POST", URL, kop, json_lichaam(fout_lichaam))
        assert antwoord.status == 400
        assert json.loads(antwoord.body).get("code") == code
    assert len(dienst.projecten) == 1
    # Zonder catalog:write: 403 insufficient_scope, en niets aangemaakt.
    dienst.access_tokens["lees"] = {"data:read"}
    antwoord = dienst.request("POST", URL, {"Authorization": "Bearer lees"}, lichaam)
    assert antwoord.status == 403 and len(dienst.projecten) == 1


# -- reviewronde -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "tekst"),
    [
        ("AREA_UNAVAILABLE", "De gebiedstabel is nu niet te lezen. Probeer het later opnieuw."),
        ("shape_unavailable", "De vorm kon nu niet worden verwerkt. Probeer het later opnieuw."),
    ],
)
def test_een_503_met_code_van_voor_de_transactie_is_een_weigering_met_de_tekst_van_de_dienst(code, tekst):
    # AREA_UNAVAILABLE en shape_unavailable komen uit `prepare` (project-area-refs.service.ts:50,
    # project-shape-capture.ts:61), vóór de transactie van het project: er is zeker niets gemaakt.
    w = np.weigering(fout(503, code, tekst))
    assert not w.onzeker
    assert w.tekst == tekst + " " + np.NIETS_AANGEMAAKT
    assert np.bereikte_de_dienst(fout(503, code, tekst)) is False


@pytest.mark.parametrize("code", [None, "PROJECT_INVALID", "DATABASE_FULL"])
def test_een_5xx_zonder_code_van_voor_de_transactie_blijft_onzeker(code):
    assert np.weigering(fout(503, code, "x")).onzeker
    assert np.weigering(fout(500, code, "x")).onzeker


def test_de_tips_noemen_geen_menupad():
    for tekst in (np.TE_VEEL_PUNTEN, np.TE_GROOT, np.EIGEN_ZIN[413]):
        assert ">" not in tekst
    assert "Vereenvoudig" in np.TE_VEEL_PUNTEN and "Vereenvoudig" in np.TE_GROOT


def test_onzeker_zegt_eerst_in_mijn_projecten_kijken_voor_opnieuw_proberen():
    assert "Kijk eerst in Mijn projecten" in np.ONZEKER
    assert "Vernieuwen" in np.ONZEKER
    assert "voordat je het opnieuw probeert" in np.ONZEKER
