# SPDX-License-Identifier: GPL-2.0-or-later
"""Een gebied kiezen uit een lijst op naam (#4429): de zoekroute, de treffers en het gebied dat ervan komt.

Het contract (motomoio/core, origin/main, 2026-12-26):
- `GET /area-features?q=<term>&type=<gebiedstype>` met `@Scopes('catalog:read')`
  (`stack/apps/backend/src/area-features/area-features.controller.ts:63-72`). `q` wordt getrimd en mag hooguit 100
  tekens zijn; leeg (zonder `within`) is 400 `{"message": "Invalid query", "issues": [...]}` zonder code (r. 10-20).
  `type` is een van `AREA_TYPES` (`stack/lib/dataset/src/base.ts:6`).
- Het antwoord is een lijst `AreaFeature` `{type, ref, label, context}` (`stack/lib/dataset/src/dto/areas.ts:3-9`),
  `context` een string of null; zonder `type` hoogstens 8 treffers per type (tot 80 in totaal), met `type` 20
  (`area-features.service.ts:34-35`, per type afgekapt in `mapSearchData`, `area-types.ts:160-176`).
  Een ref of label kan een lege string zijn (`area-types.ts:140-143`).
- 30 zoekopdrachten per 10 s per gebruiker, daarboven 429 met `{"statusCode": 429, "message": ...}`
  (`area-features.service.ts:48-51,102-115`); de query-API weg is 503 (`query-api.ts:69-89`).
- Een treffer gaat zo in het gebied van een project: `{"kind": "areas", "areas": [{type, ref, label, context?}]}`;
  `context` en `label` hooguit 200, `ref` hooguit 64, hoogstens 500 gebieden (`base.ts:30-46`,
  `datacatalog/src/samenstellen/gebied.ts:18-50`); `context: null` mag niet (`min(1).optional()`).
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import pytest
from fakes import FakeTokens, FakeTransport, json_response
from nepdienst import LEESSCOPES, NepDienst

from motomo import config
from motomo.api import gebieden
from motomo.api.client import ApiClient
from motomo.api.errors import ApiError, NotLoggedIn
from motomo.api.gebieden import Treffer
from motomo.api.transport import Response
from motomo.core import gebied_zoeken as gz
from motomo.core.nieuw_project import GebiedFout

UTRECHT = {"type": "gemeente", "ref": "GM0344", "label": "Utrecht", "context": "Utrecht"}
CENTRUM = {"type": "wijk", "ref": "WK034400", "label": "Centrum", "context": "Utrecht"}
CENTRUM_ZWOLLE = {"type": "wijk", "ref": "WK019300", "label": "Centrum", "context": "Zwolle"}
PROVINCIE = {"type": "provincie", "ref": "PV26", "label": "Utrecht", "context": None}


def client(*antwoorden, tokens=None):
    transport = FakeTransport(*antwoorden)
    return ApiClient(transport, tokens or FakeTokens()), transport


def query(url):
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


# -- de route -----------------------------------------------------------------------------------------------------


def test_zoekt_met_de_term_url_gecodeerd_en_met_token():
    c, t = client(json_response(200, [UTRECHT, PROVINCIE]))
    uitkomst = gebieden.zoek(c, "Utrecht & co/?#")
    [call] = t.calls
    assert call.method == "GET"
    assert call.url.startswith(f"{config.API_URL}/area-features?")
    assert "&co" not in call.url and "#" not in call.url  # de term is gecodeerd, niet in de url geplakt
    assert query(call.url) == {"q": "Utrecht & co/?#"}
    assert call.headers["Authorization"] == "Bearer oud"
    assert uitkomst == (
        Treffer("gemeente", "GM0344", "Utrecht", "Utrecht"),
        Treffer("provincie", "PV26", "Utrecht", None),
    )


def test_met_een_soort_gaat_type_mee():
    c, t = client(json_response(200, [CENTRUM]))
    gebieden.zoek(c, "Centrum", "wijk")
    assert query(t.calls[0].url) == {"q": "Centrum", "type": "wijk"}


def test_een_onbekende_soort_gaat_niet_de_deur_uit():
    c, t = client()
    with pytest.raises(ValueError):
        gebieden.zoek(c, "Centrum", "land")
    assert t.calls == []


def test_een_lege_lijst_is_een_gewoon_antwoord():
    c, _ = client(json_response(200, []))
    assert gebieden.zoek(c, "Xyz") == ()


def test_een_401_wordt_een_keer_stil_ververst():
    tokens = FakeTokens()
    c, t = client(json_response(401, {"statusCode": 401}), json_response(200, [UTRECHT]), tokens=tokens)
    assert gebieden.zoek(c, "Utrecht") == (Treffer("gemeente", "GM0344", "Utrecht", "Utrecht"),)
    assert tokens.refresh_calls == 1 and len(t.calls) == 2
    assert t.calls[1].headers["Authorization"] == "Bearer nieuw"


def test_lukt_verversen_niet_dan_niet_ingelogd():
    c, _ = client(json_response(401, {"statusCode": 401}), tokens=FakeTokens(na_verversen=None))
    with pytest.raises(NotLoggedIn):
        gebieden.zoek(c, "Utrecht")


@pytest.mark.parametrize(
    "antwoord",
    [
        Response(200, {}, b""),
        Response(200, {}, b"niet json"),
        json_response(200, {"items": [UTRECHT]}),
        json_response(200, None),
        Response(204, {}, b""),
        Response(302, {"location": "https://elders.example/"}, b""),
        json_response(201, [UTRECHT]),
    ],
)
def test_alleen_een_200_met_een_lijst_levert_treffers(antwoord):
    c, _ = client(antwoord)
    with pytest.raises(ApiError) as fout:
        gebieden.zoek(c, "Utrecht")
    assert fout.value.code == gebieden.GEEN_BEVESTIGING


@pytest.mark.parametrize(
    "treffer",
    [
        {"type": "land", "ref": "NL", "label": "Nederland", "context": None},  # onbekend type
        {"ref": "GM0344", "label": "Utrecht", "context": None},  # geen type
        {"type": "gemeente", "label": "Utrecht", "context": None},  # geen ref
        {"type": "gemeente", "ref": "", "label": "Utrecht", "context": None},  # lege ref (area-types.ts:142)
        {"type": "gemeente", "ref": "GM0344", "label": "", "context": None},
        {"type": "gemeente", "ref": "GM0344", "label": "   ", "context": None},
        {"type": "gemeente", "ref": 344, "label": "Utrecht", "context": None},
        {"type": "gemeente", "ref": "GM0344", "label": "Utrecht", "context": 3},
        {"type": "gemeente", "ref": "x" * 65, "label": "Utrecht", "context": None},
        {"type": "gemeente", "ref": "GM0344", "label": "x" * 201, "context": None},
        {"type": "gemeente", "ref": "GM0344", "label": "Utrecht", "context": "x" * 201},
        "GM0344",
        None,
        ["gemeente", "GM0344"],
    ],
)
def test_een_treffer_met_onbekende_of_ontbrekende_velden_wordt_overgeslagen(treffer):
    c, _ = client(json_response(200, [treffer, CENTRUM]))
    assert gebieden.zoek(c, "Centrum") == (Treffer("wijk", "WK034400", "Centrum", "Utrecht"),)


def test_een_extra_veld_doet_niets_en_gaat_niet_mee():
    c, _ = client(json_response(200, [{**CENTRUM, "geometry": {"type": "Point"}}]))
    [treffer] = gebieden.zoek(c, "Centrum")
    assert treffer.als_ref() == {"type": "wijk", "ref": "WK034400", "label": "Centrum", "context": "Utrecht"}


def test_dubbele_treffers_een_keer():
    c, _ = client(json_response(200, [CENTRUM, CENTRUM, CENTRUM_ZWOLLE]))
    assert len(gebieden.zoek(c, "Centrum")) == 2


def test_type_en_ref_gaan_ongewijzigd_terug():
    rauw = {"type": "postcode6_gebied", "ref": "3511 AB-x_", "label": "3511AB", "context": None}
    c, _ = client(json_response(200, [rauw]))
    [treffer] = gebieden.zoek(c, "3511")
    assert treffer.als_ref() == {"type": "postcode6_gebied", "ref": "3511 AB-x_", "label": "3511AB"}


def test_context_null_gaat_niet_mee():
    assert Treffer("provincie", "PV26", "Utrecht", None).als_ref() == {
        "type": "provincie",
        "ref": "PV26",
        "label": "Utrecht",
    }


# -- de zoekterm ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tekst", "verwacht"),
    [
        ("", None),
        ("   ", None),
        ("U", None),  # korter dan de web-app zoekt (MIN_CHARS, area-pick.tsx:19)
        (" U ", None),
        ("Ee", "Ee"),
        ("  Utrecht ", "Utrecht"),
        ("x" * 100, "x" * 100),
        ("x" * 101, None),  # de dienst weigert meer dan 100 (controller.ts:12)
        ("😀" * 51, None),  # 102 UTF-16-eenheden: zo telt de dienst
    ],
)
def test_de_zoekterm(tekst, verwacht):
    assert gz.zoekterm(tekst) == verwacht


# -- de teksten ------------------------------------------------------------------------------------------------------


def test_een_treffer_toont_naam_soort_en_context():
    assert gz.treffer_tekst(Treffer("wijk", "WK034400", "Centrum", "Utrecht")) == "Centrum (wijk, Utrecht)"
    assert gz.treffer_tekst(Treffer("provincie", "PV26", "Utrecht", None)) == "Utrecht (provincie)"
    assert gz.treffer_tekst(Treffer("postcode_gebied", "3511", "3511", None)) == "3511 (postcodegebied PC4)"


def test_elke_soort_heeft_een_naam():
    assert set(gz.SOORTEN) == set(gebieden.SOORTEN)


def test_het_gebied_van_een_keuze():
    gekozen = (Treffer("wijk", "WK034400", "Centrum", "Utrecht"), Treffer("provincie", "PV26", "Utrecht", None))
    gebied = gz.gebied(gekozen)
    assert gebied.area == {
        "kind": "areas",
        "areas": [
            {"type": "wijk", "ref": "WK034400", "label": "Centrum", "context": "Utrecht"},
            {"type": "provincie", "ref": "PV26", "label": "Utrecht"},
        ],
    }
    assert gebied.km2 is None
    assert gebied.tekst == "2 gebieden: Centrum (wijk, Utrecht) en Utrecht (provincie)"


def test_een_gebied():
    assert gz.gebied((Treffer("wijk", "WK034400", "Centrum", "Utrecht"),)).tekst == "Centrum (wijk, Utrecht)"


def test_veel_gebieden_noemt_de_eerste_en_telt_de_rest():
    gekozen = tuple(Treffer("buurt", f"BU{i:08d}", f"Buurt {i}", "Utrecht") for i in range(8))
    tekst = gz.gebied(gekozen).tekst
    assert tekst.startswith("8 gebieden: Buurt 0 (buurt, Utrecht), ")
    assert tekst.endswith("en 3 andere")


def test_zonder_keuze_geen_gebied():
    with pytest.raises(GebiedFout) as fout:
        gz.gebied(())
    assert fout.value.message == gz.NIETS_GEKOZEN_MELDING


def test_meer_dan_de_dienst_toelaat_geen_gebied():
    gekozen = tuple(Treffer("buurt", f"BU{i:08d}", "B", None) for i in range(gz.MAX_GEBIEDEN + 1))
    with pytest.raises(GebiedFout):
        gz.gebied(gekozen)


# -- de fouten -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fout", "verwacht"),
    [
        (ApiError(429, None, "Te veel zoekopdrachten, probeer het over een paar seconden opnieuw"), gz.EVEN_WACHTEN),
        (ApiError(0, None, "Geen verbinding met motomo."), gz.GEEN_VERBINDING),
        (ApiError(503, None, "Gebied zoeken is tijdelijk niet beschikbaar"), gz.NIET_BESCHIKBAAR),
        (ApiError(500, None, "Internal server error"), gz.NIET_BESCHIKBAAR),
        (ApiError(502, None, "motomo gaf een onverwacht antwoord (status 502)."), gz.NIET_BESCHIKBAAR),
        (ApiError(400, None, "Invalid query"), gz.ZOEKVRAAG_ONGELDIG),
        (ApiError(403, "insufficient_scope", "insufficient_scope: catalog:read"), gz.GEEN_RECHT),
        (ApiError(403, None, "Forbidden resource"), gz.GEEN_RECHT),
        (ApiError(200, gebieden.GEEN_BEVESTIGING, "motomo gaf een onverwacht antwoord (status 200)."), gz.ONVERWACHT),
        (ApiError(404, None, "Cannot GET /area-features"), gz.ONVERWACHT),
        (NotLoggedIn(), gz.NIET_INGELOGD),
        (RuntimeError("geheim token abc"), gz.MISLUKT_IN_PLUGIN),
    ],
)
def test_een_nederlandse_zin_per_fout(fout, verwacht):
    assert gz.zoekfout_tekst(fout) == verwacht


def test_met_code_de_tekst_van_de_dienst():
    fout = ApiError(400, "AREA_INVALID", "Kies een geldig gebied.")
    assert gz.zoekfout_tekst(fout) == "Kies een geldig gebied."


def test_een_fout_tekst_noemt_nooit_de_tekst_van_de_uitzondering():
    assert "geheim" not in gz.zoekfout_tekst(RuntimeError("geheim"))
    assert "Internal" not in gz.zoekfout_tekst(ApiError(500, None, "Internal server error"))


def test_429_rust_volgt_retry_after_met_een_minimum():
    assert gz.rust_s(ApiError(429, None, "x", retry_after_s=7)) == 7
    assert gz.rust_s(ApiError(429, None, "x")) == gz.RUST_S
    assert gz.rust_s(ApiError(429, None, "x", retry_after_s=0)) == gz.RUST_S
    assert gz.rust_s(ApiError(429, None, "x", retry_after_s=3600)) == gz.RUST_MAX_S
    assert gz.rust_s(ApiError(503, None, "x")) == 0


# -- tegen de nagebootste dienst -------------------------------------------------------------------------------------


@pytest.fixture
def dienst(monkeypatch):
    import nepdienst

    monkeypatch.setattr(config, "API_URL", nepdienst.API)
    d = NepDienst()
    d.gebieden = [UTRECHT, CENTRUM, CENTRUM_ZWOLLE, PROVINCIE]
    return d


class Tokens:
    def __init__(self, token):
        self.token = token

    def access_token(self):
        return self.token

    def refresh(self):
        return False


def met_token(dienst, scopes=LEESSCOPES):
    cid = dienst.registreer_bestaand(scopes=scopes)
    antwoord = dienst._uitgifte(cid, scopes.split(), dienst.org, dienst.gebruiker)
    import json

    return ApiClient(dienst, Tokens(json.loads(antwoord.body)["access_token"]))


def test_nepdienst_zoekt_op_naam_met_de_leesscopes(dienst):
    c = met_token(dienst)
    assert {t.context for t in gebieden.zoek(c, "centrum")} == {"Utrecht", "Zwolle"}
    assert gebieden.zoek(c, "Utrecht", "provincie") == (Treffer("provincie", "PV26", "Utrecht", None),)
    assert dienst.zoekopdrachten == ["centrum", "Utrecht"]


def test_nepdienst_zonder_catalog_read_403(dienst):
    c = met_token(dienst, "data:read")
    with pytest.raises(ApiError) as fout:
        gebieden.zoek(c, "Utrecht")
    assert fout.value.status == 403 and gz.zoekfout_tekst(fout.value) == gz.GEEN_RECHT


def test_nepdienst_een_lege_term_400(dienst):
    c = met_token(dienst)
    with pytest.raises(ApiError) as fout:
        gebieden.zoek(c, "   ")
    assert fout.value.status == 400 and fout.value.code is None


def test_nepdienst_meer_dan_30_in_10_seconden_429(dienst):
    c = met_token(dienst)
    for _ in range(30):
        gebieden.zoek(c, "Utrecht")
    with pytest.raises(ApiError) as fout:
        gebieden.zoek(c, "Utrecht")
    assert fout.value.status == 429 and gz.zoekfout_tekst(fout.value) == gz.EVEN_WACHTEN


def test_een_project_met_gebieden_uit_de_lijst_via_de_bestaande_route(dienst):
    from motomo.api import catalog
    from motomo.core import nieuw_project as np

    c = met_token(dienst, LEESSCOPES + " catalog:write")
    gekozen = gebieden.zoek(c, "Utrecht")
    invoer = np.invoer(" Stad ", "", gz.gebied(gekozen))
    project = catalog.create_project(c, np.lichaam(invoer))
    assert project.name == "Stad"
    [lichaam] = dienst.aangemaakt
    assert lichaam == {
        "name": "Stad",
        "area": {
            "kind": "areas",
            "areas": [
                {"type": "provincie", "ref": "PV26", "label": "Utrecht"},
                {"type": "gemeente", "ref": "GM0344", "label": "Utrecht", "context": "Utrecht"},
            ],
        },
    }
    tekst = np.gelukt_tekst(invoer.naam, invoer.gebied)
    assert tekst.startswith("Project Stad is aangemaakt, met als gebied 2 gebieden")


# -- reviewronde --------------------------------------------------------------------------------------------------


HENGELO_GLD = Treffer("woonplaats", "1735", "Hengelo", None)
HENGELO_OV = Treffer("woonplaats", "1093", "Hengelo", None)


def test_gelijknamige_gebieden_zonder_context_krijgen_hun_code_erbij():
    dubbel = gz.dubbele((HENGELO_GLD, HENGELO_OV, Treffer("woonplaats", "3594", "Hengevelde", None)))
    assert dubbel == {HENGELO_GLD.sleutel, HENGELO_OV.sleutel}
    assert gz.treffer_tekst(HENGELO_GLD, dubbel) == "Hengelo (woonplaats, 1735)"
    assert gz.treffer_tekst(HENGELO_GLD) == "Hengelo (woonplaats)"
    assert gz.samenvatting((HENGELO_GLD, HENGELO_OV), dubbel) == (
        "2 gebieden: Hengelo (woonplaats, 1735) en Hengelo (woonplaats, 1093)"
    )
    assert gz.gebied((HENGELO_OV,), dubbel).tekst == "Hengelo (woonplaats, 1093)"


def test_verschillende_context_of_soort_is_geen_dubbel():
    assert gz.dubbele((
        Treffer("wijk", "WK034400", "Centrum", "Utrecht"),
        Treffer("wijk", "WK019300", "Centrum", "Zwolle"),
        Treffer("buurt", "BU03440000", "Centrum", "Utrecht"),
    )) == set()


def test_zonder_soort_hoogstens_8_per_soort_en_met_soort_20(dienst):
    dienst.gebieden = [
        {"type": soort, "ref": f"{soort}{i:02d}", "label": f"Aa {i:02d}", "context": "X"}
        for soort, aantal in (("gemeente", 12), ("wijk", 25))
        for i in range(aantal)
    ]
    c = met_token(dienst)
    alle = gebieden.zoek(c, "Aa")
    assert [t.type for t in alle] == ["gemeente"] * 8 + ["wijk"] * 8
    assert len(gebieden.zoek(c, "Aa", "wijk")) == 20
    assert len(gebieden.zoek(c, "Aa", "gemeente")) == 12


def test_zonder_code_geen_lege_haakjes():
    leeg = Treffer("woonplaats", "", "Hengelo", None)
    assert gz.treffer_tekst(leeg, {leeg.sleutel}) == "Hengelo (woonplaats)"
