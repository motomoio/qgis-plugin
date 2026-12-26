# SPDX-License-Identifier: GPL-2.0-or-later
"""Gebied aanpassen (#4427), de API-laag: de proefstand, het opslaan en het huidige gebied in de projectenlijst.

Het contract (motomoio/core, origin/main, 2026-12-26):
- `POST /org-catalog/projects/:id/area-preview`, `@Scopes('data:read')`, `@HttpCode(200)`, met hetzelfde lichaam als
  het opslaan (`CatalogProjectPatchDto`); schrijft niets (`project-area-preview.controller.ts:21-26`). Antwoord
  `ProjectAreaPreviewDto` `{changed, fits, refusal: {code, message} | null, loses, entities: [{entity, loses, gains}]}`
  (`stack/lib/dataset/src/dto/area-preview.ts:9-36`).
- `PATCH /org-catalog/projects/:id`, `@Scopes('catalog:write')`, lichaam `{name?, area?, description?}`, antwoord
  het project (`CatalogProjectDto`, met `updatedEntities` als de levering iets bijwerkte;
  `org-catalog.controller.ts:126-130`).
  Er is geen bevestigingsvlag: het opslaan haalt weg zonder te vragen (`catalog-project-actions.ts:93-95,112-117`).
"""

from __future__ import annotations

import json

import pytest
from fakes import FakeTokens, FakeTransport, json_response
from nepdienst import NepDienst

from motomo import config
from motomo.api import catalog
from motomo.api.client import ApiClient
from motomo.api.errors import ApiError, OngeldigVerzoek
from motomo.api.transport import Response

PID = "6f1c1d6a-0000-4000-8000-000000000001"
ANDER = "6f1c1d6a-0000-4000-8000-000000000002"
URL = f"https://api.example/org-catalog/projects/{PID}"
LICHAAM = b'{"area":{"kind":"none"}}'

PROEF = {
    "changed": True,
    "fits": True,
    "refusal": None,
    "loses": True,
    "entities": [
        {"entity": "pand", "loses": True, "gains": False},
        {"entity": "perceel", "loses": False, "gains": True},
    ],
}
PROJECT = {
    "id": PID,
    "name": "Utrecht",
    "area": {"kind": "none"},
    "shape": None,
    "entities": ["pand", "perceel"],
    "level": "wijzigen",
    "workArea": False,
    "description": None,
    "updatedEntities": 2,
}


@pytest.fixture(autouse=True)
def nep_hosts(monkeypatch):
    monkeypatch.setattr(config, "API_URL", "https://api.example")


def client(*antwoorden):
    transport = FakeTransport(*antwoorden)
    return ApiClient(transport, FakeTokens()), transport


# -- de proefstand ---------------------------------------------------------------------------------------------------


def test_de_proefstand_stuurt_de_bytes_ongewijzigd_met_een_post_en_leest_het_antwoord():
    api, transport = client(json_response(200, PROEF))
    stand = catalog.area_preview(api, PID, LICHAAM)
    (aanroep,) = transport.calls
    assert (aanroep.method, aanroep.url) == ("POST", URL + "/area-preview")
    assert aanroep.body == LICHAAM  # byte voor byte, niet opnieuw opgebouwd
    assert aanroep.headers["Content-Type"] == "application/json"
    assert aanroep.headers["Authorization"] == "Bearer oud"
    assert stand.changed and stand.fits and stand.loses
    assert stand.refusal_code is None and stand.refusal_message is None
    assert stand.entities == (catalog.Gevolg("pand", True, False), catalog.Gevolg("perceel", False, True))
    assert stand.verdwijnt == ("pand",)


def test_de_proefstand_met_een_weigering_van_het_abonnement():
    weigering = {"code": "DATABASE_FULL", "message": "Dit past niet in de database van je abonnement."}
    api, _ = client(json_response(200, {**PROEF, "fits": False, "refusal": weigering}))
    stand = catalog.area_preview(api, PID, LICHAAM)
    assert not stand.fits
    assert (stand.refusal_code, stand.refusal_message) == ("DATABASE_FULL", weigering["message"])


def test_de_entiteiten_staan_op_naam_zodat_twee_gelijke_proefstanden_gelijk_zijn():
    omgekeerd = {**PROEF, "entities": list(reversed(PROEF["entities"]))}
    api, _ = client(json_response(200, PROEF), json_response(200, omgekeerd))
    assert catalog.area_preview(api, PID, LICHAAM) == catalog.area_preview(api, PID, LICHAAM)


@pytest.mark.parametrize(
    "antwoord",
    [
        {k: v for k, v in PROEF.items() if k != "loses"},  # een veld ontbreekt
        {**PROEF, "extra": 1},  # een veld dat de plugin niet kent
        {**PROEF, "changed": "ja"},
        {**PROEF, "fits": None},
        {**PROEF, "loses": 0},
        {**PROEF, "entities": None},
        {**PROEF, "entities": [{"entity": "pand", "loses": True}]},
        {**PROEF, "entities": [{"entity": "pand", "loses": True, "gains": False, "rows": 3}]},
        {**PROEF, "entities": [{"entity": "Pand!", "loses": True, "gains": False}]},
        {**PROEF, "entities": [PROEF["entities"][0], PROEF["entities"][0]]},  # dubbel
        {**PROEF, "loses": False},  # zegt "er verdwijnt niets" terwijl een entiteit verliest
        {**PROEF, "entities": [{"entity": "perceel", "loses": False, "gains": True}]},  # loses zonder entiteit
        {**PROEF, "fits": False},  # past niet, zonder reden
        {**PROEF, "refusal": {"code": "DATABASE_FULL", "message": "x"}},  # past wel, met reden
        {**PROEF, "fits": False, "refusal": {"code": "DATABASE_FULL"}},
        {**PROEF, "fits": False, "refusal": {"code": "DATABASE_FULL", "message": "x", "extra": 1}},
        {**PROEF, "fits": False, "refusal": {"code": "", "message": "x"}},
        [],
    ],
)
def test_een_proefstand_met_een_ander_veld_geldt_als_mislukt_nooit_als_er_verdwijnt_niets(antwoord):
    api, _ = client(json_response(200, antwoord))
    with pytest.raises(ApiError) as fout:
        catalog.area_preview(api, PID, LICHAAM)
    assert fout.value.code == catalog.GEEN_BEVESTIGING


@pytest.mark.parametrize(
    "antwoord",
    [
        json_response(201, PROEF),  # de route geeft 200 (`@HttpCode(200)`)
        Response(307, {"location": "https://elders.example"}, b""),
        Response(200, {}, b""),
        Response(200, {}, b"<html>"),
    ],
)
def test_een_ander_antwoord_dan_200_met_een_proefstand_geldt_als_mislukt(antwoord):
    api, _ = client(antwoord)
    with pytest.raises(ApiError) as fout:
        catalog.area_preview(api, PID, LICHAAM)
    assert fout.value.code == catalog.GEEN_BEVESTIGING


def test_een_weigering_van_de_proefstand_komt_als_apierror_met_code():
    api, _ = client(json_response(409, {"code": "WORK_AREA_FIXED", "message": "Het werkgebied …"}))
    with pytest.raises(ApiError) as fout:
        catalog.area_preview(api, PID, LICHAAM)
    assert (fout.value.status, fout.value.code) == (409, "WORK_AREA_FIXED")


@pytest.mark.parametrize("pid", ["p1", "../x", PID + "/entities", ""])
def test_een_id_dat_geen_uuid_is_gaat_niet_de_deur_uit(pid):
    api, transport = client()
    with pytest.raises(OngeldigVerzoek):
        catalog.area_preview(api, pid, LICHAAM)
    with pytest.raises(OngeldigVerzoek):
        catalog.patch_area(api, pid, LICHAAM)
    assert transport.calls == []


def test_de_proefstand_en_het_opslaan_gaan_alleen_naar_de_dienst(monkeypatch):
    api, transport = client()
    monkeypatch.setattr(config, "API_URL", "https://api.example")
    with pytest.raises(ValueError):
        api.post_bytes_naar_dienst("https://elders.example/org-catalog/projects", LICHAAM)
    with pytest.raises(ValueError):
        api.patch_bytes_naar_dienst("https://elders.example/org-catalog/projects", LICHAAM)
    assert transport.calls == []


# -- het opslaan -----------------------------------------------------------------------------------------------------


def test_opslaan_stuurt_de_bytes_ongewijzigd_met_patch_en_geeft_het_project():
    api, transport = client(json_response(200, PROJECT))
    project = catalog.patch_area(api, PID, LICHAAM)
    (aanroep,) = transport.calls
    assert (aanroep.method, aanroep.url, aanroep.body) == ("PATCH", URL, LICHAAM)
    assert aanroep.headers["Content-Type"] == "application/json"
    assert project.id == PID and project.name == "Utrecht"


@pytest.mark.parametrize(
    "antwoord",
    [
        Response(204, {}, b""),
        Response(302, {"location": "https://elders.example"}, b""),
        json_response(200, {**PROJECT, "id": ANDER}),  # een ander project
        json_response(200, {**PROJECT, "name": None}),
        json_response(200, {"ok": True}),
        json_response(200, [PROJECT]),
    ],
)
def test_alleen_een_2xx_met_dit_project_is_een_bevestiging(antwoord):
    api, _ = client(antwoord)
    with pytest.raises(ApiError) as fout:
        catalog.patch_area(api, PID, LICHAAM)
    assert fout.value.code == catalog.GEEN_BEVESTIGING


def test_een_weigering_van_het_opslaan_komt_als_apierror_met_code():
    body = {"statusCode": 402, "error": "Payment Required", "code": "DATABASE_FULL", "message": "Vol."}
    api, _ = client(json_response(402, body))
    with pytest.raises(ApiError) as fout:
        catalog.patch_area(api, PID, LICHAAM)
    assert (fout.value.status, fout.value.code, fout.value.message) == (402, "DATABASE_FULL", "Vol.")


# -- het huidige gebied in de lijst ------------------------------------------------------------------------------------


def test_de_lijst_bewaart_het_gebied_en_het_oppervlak_van_de_vorm():
    gebied = {"kind": "areas", "areas": [{"type": "gemeente", "ref": "GM0344", "label": "Utrecht"}]}
    vorm = {"key": "k", "areaKm2": 99.5, "fixedAt": "2026-12-01T10:00:00Z"}
    api, _ = client(json_response(200, [{**PROJECT, "area": gebied, "shape": vorm}]))
    (project,) = catalog.projects(api)
    assert project.area == gebied and project.area_kind == "areas"
    assert project.shape_km2 == 99.5


def test_een_project_zonder_leesbaar_gebied_heeft_area_none():
    api, _ = client(json_response(200, [{**PROJECT, "area": "overal", "shape": {"areaKm2": "groot"}}]))
    (project,) = catalog.projects(api)
    assert project.area is None and project.shape_km2 is None


# -- de nepdienst gedraagt zich als main -------------------------------------------------------------------------------


def nepdienst():
    dienst = NepDienst()
    dienst.gebieden = [
        {"type": "gemeente", "ref": "GM0344", "label": "Utrecht", "context": "Utrecht"},
        {"type": "gemeente", "ref": "GM0363", "label": "Amsterdam", "context": "Noord-Holland"},
    ]
    utrecht = {"type": "gemeente", "ref": "GM0344", "label": "Utrecht", "context": "Utrecht"}
    dienst.projecten = [
        {
            "id": PID,
            "name": "A",
            "area": {"kind": "areas", "areas": [utrecht]},
            "entities": ["pand", "perceel"],
            "level": "wijzigen",
            "workArea": False,
        },
        {
            "id": ANDER,
            "name": "B",
            "area": {"kind": "areas", "areas": [utrecht]},
            "entities": ["perceel"],
            "level": "zien",
            "workArea": False,
        },
    ]
    dienst.access_tokens["tok"] = {"data:read", "catalog:write"}
    dienst.access_tokens["lees"] = {"data:read"}
    return dienst


def vraag(dienst, methode, url, lichaam, token="tok"):
    antwoord = dienst.request(methode, url, {"Authorization": f"Bearer {token}"}, json.dumps(lichaam).encode())
    return antwoord.status, json.loads(antwoord.body) if antwoord.body else None


def test_de_nepdienst_proefstand_en_opslaan_zoals_main():
    dienst = nepdienst()
    amsterdam = {"kind": "areas", "areas": [{"type": "gemeente", "ref": "GM0363", "label": "Amsterdam"}]}
    status, stand = vraag(dienst, "POST", URL + "/area-preview", {"area": amsterdam}, token="lees")
    assert status == 200
    # pand hangt alleen aan dit project: Utrecht verdwijnt; perceel houdt Utrecht via project B.
    assert stand == {
        "changed": True,
        "fits": True,
        "refusal": None,
        "loses": True,
        "entities": [
            {"entity": "pand", "loses": True, "gains": True},
            {"entity": "perceel", "loses": False, "gains": True},
        ],
    }
    assert dienst.projecten[0]["area"]["areas"][0]["ref"] == "GM0344"  # de proefstand schrijft niets
    # Opslaan vraagt catalog:write.
    assert vraag(dienst, "PATCH", URL, {"area": amsterdam}, token="lees")[0] == 403
    status, project = vraag(dienst, "PATCH", URL, {"area": amsterdam})
    assert status == 200 and project["id"] == PID and project["area"]["areas"][0]["ref"] == "GM0363"
    assert project["updatedEntities"] == 2
    # Hetzelfde gebied nog eens: niets verandert.
    status, stand = vraag(dienst, "POST", URL + "/area-preview", {"area": amsterdam})
    assert stand["changed"] is False and stand["entities"] == []


def test_de_nepdienst_weigert_zoals_main():
    dienst = nepdienst()
    gebied = {"kind": "none"}
    assert vraag(dienst, "POST", URL + "/area-preview", {"area": gebied, "extra": 1})[1].get("code") is None
    _, fout = vraag(dienst, "POST", f"https://api.example/org-catalog/projects/{ANDER}/area-preview", {"area": gebied})
    assert fout["code"] == "PROJECT_NOT_EDITABLE"
    onbekend = "6f1c1d6a-0000-4000-8000-0000000000ff"
    _, fout = vraag(dienst, "PATCH", f"https://api.example/org-catalog/projects/{onbekend}", {"area": gebied})
    assert fout["code"] == "PROJECT_NOT_FOUND"
    dienst.projecten[0]["workArea"] = True
    status, fout = vraag(dienst, "PATCH", URL, {"area": gebied})
    assert status == 409 and fout["code"] == "WORK_AREA_FIXED" and "statusCode" not in fout
    dienst.projecten[0]["workArea"] = False
    dienst.vol = True
    _, stand = vraag(dienst, "POST", URL + "/area-preview", {"area": gebied})
    assert stand["fits"] is False and stand["refusal"]["code"] == "DATABASE_FULL"
    status, fout = vraag(dienst, "PATCH", URL, {"area": gebied})
    assert status == 402 and fout["code"] == "DATABASE_FULL"
    dienst.vol = False
    dienst.gebied_veranderd = True
    status, fout = vraag(dienst, "PATCH", URL, {"area": gebied})
    assert status == 409 and fout["code"] == "AREA_CHANGED"
    assert dienst.patch_lichamen == []


def test_de_nepdienst_zet_bij_een_gewijzigd_gebied_elk_vlak_op_de_nieuwste_jaargang():
    """motomoio/core#4443: wie één vlak toevoegt, krijgt ook de andere op de nieuwste jaargang. De proefstand ziet dat
    als verlies: een vlak met een andere jaargang telt als niet gedekt (`area-preview.ts:13-17`)."""
    dienst = nepdienst()
    buurt = {"type": "buurt", "ref": "BU03440000", "label": "Binnenstad", "vintage": "2023"}
    dienst.gebieden.append({"type": "buurt", "ref": "BU03440000", "label": "Binnenstad"})
    dienst.projecten[0]["area"] = {"kind": "areas", "areas": [buurt]}
    dienst.projecten[0]["entities"] = ["pand"]
    dienst.jaargangen = {("buurt", "BU03440000"): "2025"}
    erbij = {"kind": "areas", "areas": [buurt, {"type": "gemeente", "ref": "GM0363", "label": "Amsterdam"}]}
    _, stand = vraag(dienst, "POST", URL + "/area-preview", {"area": erbij})
    assert stand["loses"] is True and stand["entities"] == [{"entity": "pand", "loses": True, "gains": True}]
    _, project = vraag(dienst, "PATCH", URL, {"area": erbij})
    assert project["area"]["areas"][0]["vintage"] == "2025"
    # Ongewijzigd terugsturen houdt de oude jaargang.
    dienst.projecten[0]["area"] = {"kind": "areas", "areas": [buurt]}
    dienst.projecten[0].pop("_vastgelegd")
    _, stand = vraag(dienst, "POST", URL + "/area-preview", {"area": {"kind": "areas", "areas": [buurt]}})
    assert stand["changed"] is False


# -- één project, vers -------------------------------------------------------------------------------------------------


def test_een_project_vers_ophalen_leest_gebied_en_updated_at():
    api, transport = client(json_response(200, {**PROJECT, "updatedAt": "2026-12-01T09:00:00.000Z"}))
    gevonden = catalog.project(api, PID)
    assert gevonden.area == {"kind": "none"} and gevonden.updated_at == "2026-12-01T09:00:00.000Z"
    assert [(c.method, c.url) for c in transport.calls] == [("GET", URL)]


@pytest.mark.parametrize("antwoord", [json_response(200, {**PROJECT, "id": ANDER}), json_response(200, [])])
def test_een_ander_of_geen_project_is_geen_antwoord(antwoord):
    api, _ = client(antwoord)
    with pytest.raises(ApiError) as fout:
        catalog.project(api, PID)
    assert fout.value.code == catalog.GEEN_BEVESTIGING


def test_een_project_ophalen_alleen_met_een_uuid():
    api, transport = client()
    with pytest.raises(OngeldigVerzoek):
        catalog.project(api, "../x")
    assert transport.calls == []


def test_de_nepdienst_geeft_een_project_en_een_nieuwe_updated_at_na_opslaan():
    dienst = NepDienst()
    dienst.projecten = [dict(PROJECT)]
    dienst.access_tokens["tok"] = {"data:read", "catalog:write"}

    class Tokens:
        def access_token(self):
            return "tok"

        def refresh(self):
            return False

    api = ApiClient(dienst, Tokens())
    voor = catalog.project(api, PID).updated_at
    catalog.patch_area(api, PID, b'{"area":{"kind":"none"}}')
    assert catalog.project(api, PID).updated_at != voor
