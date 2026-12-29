# SPDX-License-Identifier: GPL-2.0-or-later
"""Gebied aanpassen (#4427): het huidige gebied in woorden, het lichaam, de gevolgen, de bevestiging, de controle
vlak voor het opslaan en de zinnen na een weigering. Zonder qgis."""

from __future__ import annotations

import json

import pytest
from fakes import FakeTokens, FakeTransport, json_response
from nepdienst import NepDienst

from motomo import config
from motomo.api import catalog
from motomo.api.catalog import Gevolg, Proefstand, Project
from motomo.api.client import ApiClient
from motomo.api.errors import ApiError, NotLoggedIn, OngeldigVerzoek
from motomo.api.gebieden import Treffer
from motomo.auth.schrijfrecht import ACTIE_AFGEBROKEN, NietUitgevoerd
from motomo.core import gebied_aanpassen as ga
from motomo.core import gebied_zoeken as gz
from motomo.core.nieuw_project import Gebied, GebiedFout
from motomo.core.toevoegen import NIETS_GEWIJZIGD

PID = "6f1c1d6a-0000-4000-8000-000000000001"
UTRECHT = {"type": "gemeente", "ref": "GM0344", "label": "Utrecht", "context": "Utrecht"}
BUURT = {"type": "buurt", "ref": "BU03440000", "label": "Binnenstad", "context": "Utrecht", "vintage": "2023"}


@pytest.fixture(autouse=True)
def nep_hosts(monkeypatch):
    monkeypatch.setattr(config, "API_URL", "https://api.example")


def project(area=None, km2=None, naam="Alpha", updated_at="2026-12-01T09:00:00.000Z"):
    return Project(
        id=PID,
        name=naam,
        area_kind=area.get("kind") if isinstance(area, dict) else "none",
        has_shape=km2 is not None,
        entities=("pand", "perceel"),
        work_area=False,
        description=None,
        level="wijzigen",
        area=area,
        shape_km2=km2,
        updated_at=updated_at,
    )


def stand(changed=True, fits=True, refusal=None, entities=()):
    gevolgen = tuple(sorted((Gevolg(*e) for e in entities), key=lambda g: g.entity))
    code, bericht = refusal if refusal else (None, None)
    return Proefstand(changed, fits, code, bericht, any(g.loses for g in gevolgen), gevolgen)


# -- het huidige gebied ------------------------------------------------------------------------------------------------


def test_een_gebied_uit_de_lijst_staat_er_in_woorden_en_als_refs_met_jaargang():
    nu = ga.huidig(project({"kind": "areas", "areas": [UTRECHT, BUURT]}))
    assert nu.tekst == "2 gebieden: Utrecht (gemeente, Utrecht) en Binnenstad (buurt, Utrecht)"
    assert nu.refs == (
        Treffer("gemeente", "GM0344", "Utrecht", "Utrecht"),
        Treffer("buurt", "BU03440000", "Binnenstad", "Utrecht", "2023"),
    )
    # Terug zoals de dienst het gaf, met jaargang: ongewijzigd terugsturen is dan "niets veranderd".
    assert [t.als_ref() for t in nu.refs] == [UTRECHT, BUURT]
    assert nu.uitleg == ga.LIJST_INGEVULD


def test_meer_dan_500_gebieden_staan_er_allemaal():
    refs = [{"type": "buurt", "ref": f"BU{i:08d}", "label": f"Buurt {i}"} for i in range(612)]
    nu = ga.huidig(project({"kind": "areas", "areas": refs}))
    assert nu.refs is not None and len(nu.refs) == 612
    assert nu.tekst.startswith("612 gebieden: ")


@pytest.mark.parametrize(
    "ref",
    [
        {**UTRECHT, "extra": 1},  # een veld dat de plugin niet terug kan sturen
        {**UTRECHT, "type": "land"},
        {**UTRECHT, "ref": ""},
        {**UTRECHT, "label": None},
        {**UTRECHT, "context": None},
        {**UTRECHT, "vintage": 2023},
        "GM0344",
    ],
)
def test_een_gebied_dat_de_plugin_niet_getrouw_kan_overnemen_vult_niets_in_en_zegt_dat(ref):
    nu = ga.huidig(project({"kind": "areas", "areas": [UTRECHT, ref]}))
    assert nu.refs is None
    assert nu.tekst == ga.VLAKKEN_ONLEESBAAR.format(aantal=2)
    assert nu.uitleg == ga.NIET_GETROUW


def test_twee_keer_hetzelfde_vlak_vult_ook_niets_in():
    nu = ga.huidig(project({"kind": "areas", "areas": [UTRECHT, {**UTRECHT, "label": "Stad Utrecht"}]}))
    assert nu.refs is None and nu.uitleg == ga.NIET_GETROUW


@pytest.mark.parametrize(
    ("area", "km2", "tekst"),
    [
        ({"kind": "shape"}, 12.34, "een eigen vorm (ongeveer 12,3 km²)"),
        ({"kind": "shape"}, None, "een eigen vorm"),
        ({"kind": "none"}, None, ga.HEEL_NEDERLAND),
        (
            {"kind": "areas", "areas": []},
            None,
            ga.HEEL_NEDERLAND,
        ),  # een lege lijst is heel Nederland (proefstand.ts:28)
        (
            {"kind": "radius", "pointLabel": "Domtoren", "lat": 52.09, "lng": 5.12, "meters": 2500},
            None,
            "een cirkel van 2,5 km rond Domtoren",
        ),
        ({"kind": "radius", "pointLabel": "", "lat": 52.09, "lng": 5.12, "meters": 800}, None, "een cirkel van 800 m"),
        ({"kind": "ster"}, None, ga.ONBEKEND),
        (None, None, ga.ONBEKEND),
    ],
)
def test_een_gebied_dat_niet_terug_kan_staat_er_in_woorden_en_vraagt_een_nieuwe_keuze(area, km2, tekst):
    nu = ga.huidig(project(area, km2))
    assert nu.tekst == tekst
    assert nu.refs is None
    assert nu.uitleg == ga.KIES_NIEUW


# -- het lichaam -----------------------------------------------------------------------------------------------------


def test_het_lichaam_is_alleen_het_gebied_als_compacte_json():
    gebied = Gebied({"kind": "areas", "areas": [UTRECHT]}, "Utrecht")
    assert (
        ga.lichaam(gebied)
        == b'{"area":{"kind":"areas","areas":[' + json.dumps(UTRECHT, separators=(",", ":")).encode() + b"]}}"
    )


def test_een_te_groot_lichaam_gaat_niet_weg():
    gebied = Gebied({"kind": "shape", "geometry": {"type": "Polygon", "coordinates": [[[0, 0]] * 200_000]}}, "x")
    with pytest.raises(GebiedFout):
        ga.lichaam(gebied)


# -- de gevolgen -----------------------------------------------------------------------------------------------------


def test_de_gevolgen_noemen_elke_entiteit_en_waarschuwen_duidelijk_als_er_data_verdwijnt():
    titels = {"pand": "Pand", "perceel": "Perceel"}
    g = ga.gevolgen(stand(entities=[("pand", True, False), ("perceel", False, True)]), titels)
    assert g.kan_opslaan and not g.abonnement
    assert "• Pand (pand): er kan data verdwijnen" in g.tekst
    assert "• Perceel (perceel): er kan data bijkomen" in g.tekst
    assert ga.PAST in g.tekst
    assert g.waarschuwing.startswith("Let op: van Pand (pand) kan data uit de database van je organisatie verdwijnen")
    assert "collega's" in g.waarschuwing
    # Niets weggehaald en toch verlies: de jaargangzin, als feit.
    assert g.waarschuwing.endswith(ga.JAARGANG)
    assert "twijfel" not in g.waarschuwing.lower()


ZEIST = {"type": "gemeente", "ref": "GM0355", "label": "Zeist", "context": "Utrecht"}


def lijst(*refs):
    return Gebied({"kind": "areas", "areas": list(refs)}, "lijst")


def test_wat_je_weghaalt_staat_bij_naam_in_de_waarschuwing_zonder_de_jaargangzin():
    nu = ga.huidig(project({"kind": "areas", "areas": [UTRECHT, ZEIST]}))
    wat = ga.wijziging(nu, lijst(UTRECHT))
    assert wat.weg == ("Zeist (gemeente, Utrecht)",) and not wat.vervangt and not wat.ongewijzigd
    g = ga.gevolgen(stand(entities=[("pand", True, False)]), {}, wat)
    assert g.waarschuwing.startswith("Je haalt deze gebieden weg: Zeist (gemeente, Utrecht).")
    assert ga.JAARGANG not in g.waarschuwing
    tekst = ga.bevestiging(project(), stand(entities=[("pand", True, False)]), {}, wat)
    assert "Je haalt deze gebieden weg: Zeist (gemeente, Utrecht)." in tekst and ga.JAARGANG not in tekst


def test_weghalen_staat_er_ook_als_motomo_geen_verlies_meldt():
    nu = ga.huidig(project({"kind": "areas", "areas": [UTRECHT, ZEIST]}))
    g = ga.gevolgen(stand(entities=[("pand", False, False)]), {}, ga.wijziging(nu, lijst(UTRECHT)))
    assert g.waarschuwing == "Je haalt deze gebieden weg: Zeist (gemeente, Utrecht)."
    assert ga.NIETS_WEG in g.tekst


def test_een_andere_soort_of_een_niet_getrouw_overgenomen_gebied_is_een_volledige_vervanging():
    kaart = Gebied({"kind": "shape", "geometry": {}}, "het kaartbeeld", 2.0)
    nu = ga.huidig(project({"kind": "areas", "areas": [UTRECHT, ZEIST]}))
    wat = ga.wijziging(nu, kaart)
    assert wat.vervangt and wat.zin == (
        "Je vervangt het hele huidige gebied (2 gebieden: Utrecht (gemeente, Utrecht) en Zeist (gemeente, Utrecht)) "
        "door het kaartbeeld (ongeveer 2,0 km²)."
    )
    onleesbaar = ga.huidig(project({"kind": "areas", "areas": [{**UTRECHT, "x": 1}, ZEIST]}))
    wat = ga.wijziging(onleesbaar, lijst(ZEIST))
    assert wat.vervangt and wat.zin.startswith("Je vervangt het hele huidige gebied (2 gebieden, die de plugin")
    g = ga.gevolgen(stand(entities=[("pand", False, True)]), {}, wat)
    assert g.waarschuwing == wat.zin  # ook zonder verlies volgens motomo: onontkoombaar
    vorm = ga.huidig(project({"kind": "shape"}, km2=3.0))
    assert ga.wijziging(vorm, lijst(UTRECHT)).vervangt


def test_dezelfde_vlakken_als_nu_is_geen_verandering_ook_als_motomo_iets_anders_zegt():
    nu = ga.huidig(project({"kind": "areas", "areas": [UTRECHT, ZEIST]}))
    wat = ga.wijziging(nu, lijst(ZEIST, UTRECHT))
    assert wat.ongewijzigd and wat.zin == ""
    g = ga.gevolgen(stand(entities=[("pand", True, False)]), {}, wat)
    assert not g.kan_opslaan and g.tekst == ga.GEEN_VERANDERING


def test_verdwijnt_er_niets_dan_geen_dreigende_tekst():
    g = ga.gevolgen(stand(entities=[("pand", False, True)]), {})
    assert g.kan_opslaan and g.waarschuwing == ""
    assert ga.NIETS_WEG in g.tekst and "Let op" not in g.tekst
    assert ga.NIETS_WEG.startswith("Volgens motomo") and "geen garantie" in ga.NIETS_WEG


def test_zonder_verandering_kan_er_niet_worden_opgeslagen():
    g = ga.gevolgen(stand(changed=False), {})
    assert not g.kan_opslaan and g.tekst == ga.GEEN_VERANDERING and g.waarschuwing == ""


def test_past_het_niet_dan_de_reden_van_de_dienst_de_knop_naar_het_abonnement_en_geen_opslaan():
    g = ga.gevolgen(stand(fits=False, refusal=("DATABASE_FULL", "Dit past niet <b>in</b> je database.")), {})
    assert not g.kan_opslaan and g.abonnement
    assert "Dit past niet <b>in</b> je database." in g.tekst  # als platte tekst, het venster toont geen HTML


def test_een_project_zonder_entiteiten():
    g = ga.gevolgen(stand(), {})
    assert g.kan_opslaan and ga.GEEN_ENTITEITEN in g.tekst and g.waarschuwing == ""


def test_een_lange_lijst_wordt_afgekapt():
    namen = [(f"e{i:02d}", True, False) for i in range(25)]
    g = ga.gevolgen(stand(entities=namen), {})
    assert "• en nog 5" in g.tekst


# -- de bevestiging --------------------------------------------------------------------------------------------------


def test_de_bevestiging_noemt_de_entiteiten_bij_naam_en_de_collegas():
    tekst = ga.bevestiging(
        project(), stand(entities=[("pand", True, False), ("perceel", False, True)]), {"pand": "Pand"}
    )
    assert tekst.startswith("Gebied van Alpha aanpassen?")
    assert "• Pand (pand)" in tekst and "perceel" not in tekst
    assert "uit de database van je organisatie" in tekst and "ook voor je collega's" in tekst


# -- de controle vlak voor het opslaan -------------------------------------------------------------------------------

PROEF = {
    "changed": True,
    "fits": True,
    "refusal": None,
    "loses": True,
    "entities": [{"entity": "pand", "loses": True, "gains": False}],
}
PROJECT = {
    "id": PID,
    "name": "Alpha",
    "area": {"kind": "areas", "areas": [UTRECHT]},
    "entities": ["pand"],
    "level": "wijzigen",
    "updatedAt": "2026-12-01T09:00:00.000Z",
}
BASIS = ga.basis(catalog._project(PROJECT))


def test_opslaan_haalt_eerst_het_project_dan_dezelfde_proefstand_met_dezelfde_bytes():
    transport = FakeTransport(json_response(200, PROJECT), json_response(200, PROEF), json_response(200, PROJECT))
    api = ApiClient(transport, FakeTokens())
    getoond = catalog._proefstand(PROEF)
    uitkomst = ga.opslaan(api, PID, b'{"area":{"kind":"none"}}', getoond, BASIS)
    assert uitkomst.id == PID
    assert [(c.method, c.body) for c in transport.calls] == [
        ("GET", None),
        ("POST", b'{"area":{"kind":"none"}}'),
        ("PATCH", b'{"area":{"kind":"none"},"expectedUpdatedAt":"' + BASIS.updated_at.encode() + b'","confirmedLoss":'
         + json.dumps(list(getoond.verdwijnt), separators=(",", ":")).encode() + b"}"),
    ]
    assert getoond.verdwijnt  # de proefstand van deze test noemt verlies: dat gaat als bevestigd mee


def test_het_opslaglichaam_houdt_het_gebied_byte_voor_byte_en_zet_de_twee_toetsen_erachter():
    data = b'{"area":{"kind":"shape","geometry":{"type":"Polygon","coordinates":[[[5,52],[5.10,52],[5,52.0]]]}}}'
    uit = ga.opslaan_lichaam(data, "2026-12-01T09:00:00.000Z", ("bag.pand", "perceel"))
    assert uit == data[:-1] + b',"expectedUpdatedAt":"2026-12-01T09:00:00.000Z","confirmedLoss":["bag.pand","perceel"]}'
    assert json.loads(uit)["area"] == json.loads(data)["area"]
    # Zonder verlies een lege lijst, geen null en niet weggelaten: "er hoort niets te verdwijnen".
    assert ga.opslaan_lichaam(b'{"area":{"kind":"none"}}', "2026-12-01T09:00:00.000Z", ()) == (
        b'{"area":{"kind":"none"},"expectedUpdatedAt":"2026-12-01T09:00:00.000Z","confirmedLoss":[]}'
    )
    for geen_proeflichaam in (b"{}", b'{"name":"x"}', b'{"area":{"kind":"none"}} '):
        with pytest.raises(ValueError):
            ga.opslaan_lichaam(geen_proeflichaam, "2026-12-01T09:00:00.000Z", ())


@pytest.mark.parametrize(
    "vers",
    [
        {**PROJECT, "area": {"kind": "areas", "areas": [UTRECHT, BUURT]}},
        {**PROJECT, "updatedAt": "2026-12-01T09:30:00.000Z"},
    ],
)
def test_is_het_project_intussen_gewijzigd_dan_slaat_de_plugin_niet_op(vers):
    transport = FakeTransport(json_response(200, vers))
    api = ApiClient(transport, FakeTokens())
    with pytest.raises(ga.StandVeranderd) as fout:
        ga.opslaan(api, PID, b"{}", catalog._proefstand(PROEF), BASIS)
    assert [c.method for c in transport.calls] == ["GET"]  # geen proefstand, geen PATCH
    assert fout.value.basis is not None and fout.value.basis.project.area == vers["area"]
    w = ga.weigering(fout.value)
    assert w.herbouw and w.vervallen and w.tekst == ga.ANDER_GEWIJZIGD


def test_is_de_stand_intussen_anders_dan_slaat_de_plugin_niet_op():
    meer = {**PROEF, "entities": [*PROEF["entities"], {"entity": "perceel", "loses": True, "gains": False}]}
    transport = FakeTransport(json_response(200, PROJECT), json_response(200, meer))
    api = ApiClient(transport, FakeTokens())
    with pytest.raises(ga.StandVeranderd) as fout:
        ga.opslaan(api, PID, b"{}", catalog._proefstand(PROEF), BASIS)
    assert [c.method for c in transport.calls] == ["GET", "POST"]  # geen PATCH
    assert fout.value.basis is None and not ga.weigering(fout.value).herbouw


def test_gaat_het_venster_dicht_tijdens_de_controle_dan_gaat_er_geen_patch_weg():
    transport = FakeTransport(json_response(200, PROJECT), json_response(200, PROEF))
    api = ApiClient(transport, FakeTokens())
    dicht = iter([False, True])
    with pytest.raises(ga.Afgebroken):
        ga.opslaan(api, PID, b"{}", catalog._proefstand(PROEF), BASIS, lambda: next(dicht))
    assert [c.method for c in transport.calls] == ["GET", "POST"]
    assert not ga.bereikte_de_dienst(ga.Afgebroken())


@pytest.mark.parametrize(
    "antwoord",
    [ApiError(0, None, "Geen verbinding met motomo."), json_response(500, {}), json_response(200, {"changed": True})],
)
def test_mislukt_de_controle_dan_slaat_de_plugin_niet_op(antwoord):
    transport = FakeTransport(json_response(200, PROJECT), antwoord)
    api = ApiClient(transport, FakeTokens())
    with pytest.raises(ga.ControleMislukt):
        ga.opslaan(api, PID, b"{}", catalog._proefstand(PROEF), BASIS)
    assert [c.method for c in transport.calls] == ["GET", "POST"]


@pytest.mark.parametrize(
    "antwoord",
    [
        ApiError(0, None, "Geen verbinding met motomo."),
        json_response(500, {}),
        json_response(200, {**PROJECT, "updatedAt": None}),
        json_response(200, {**PROJECT, "id": "6f1c1d6a-0000-4000-8000-000000000009"}),
    ],
)
def test_mislukt_het_ophalen_van_het_project_dan_slaat_de_plugin_niet_op(antwoord):
    transport = FakeTransport(antwoord)
    api = ApiClient(transport, FakeTokens())
    with pytest.raises(ga.ControleMislukt):
        ga.opslaan(api, PID, b"{}", catalog._proefstand(PROEF), BASIS)
    assert [c.method for c in transport.calls] == ["GET"]


def test_de_controle_tegen_de_nepdienst_ziet_dat_een_collega_intussen_iets_veranderde():
    """Tussen proefstand en opslaan koppelt een collega `perceel` los uit een ander project: nu verdwijnt er meer.
    De dienst toetst dat bij het opslaan zelf niet (geen bevestigingsvlag op PATCH); de controle vangt het."""
    dienst = NepDienst()
    ander = "6f1c1d6a-0000-4000-8000-000000000002"
    dienst.gebieden = [UTRECHT]
    dienst.projecten = [
        {
            "id": PID,
            "name": "A",
            "area": {"kind": "areas", "areas": [UTRECHT]},
            "entities": ["perceel"],
            "level": "wijzigen",
        },
        {
            "id": ander,
            "name": "B",
            "area": {"kind": "areas", "areas": [UTRECHT]},
            "entities": ["perceel"],
            "level": "zien",
        },
    ]
    dienst.access_tokens["tok"] = {"data:read", "catalog:write"}

    class Tokens:
        def access_token(self):
            return "tok"

        def refresh(self):
            return False

    api = ApiClient(dienst, Tokens())
    lichaam = (
        b'{"area":{"kind":"shape","geometry":{"type":"Polygon","coordinates":[[[5,52],[5.1,52],[5.1,52.1],[5,52]]]}}}'
    )
    vast = ga.haal_basis(api, PID)
    getoond = catalog.area_preview(api, PID, lichaam)
    assert getoond.verdwijnt == ()  # project B houdt Utrecht voor perceel
    dienst.projecten[1]["entities"] = []
    with pytest.raises(ga.StandVeranderd):
        ga.opslaan(api, PID, lichaam, getoond, vast)
    assert dienst.patch_lichamen == []
    # Zonder verandering gaat het voorvertoonde gebied weg, met de stand en het bevestigde verlies erbij.
    getoond = catalog.area_preview(api, PID, lichaam)
    assert getoond.verdwijnt == ("perceel",)
    ga.opslaan(api, PID, lichaam, getoond, vast)
    assert dienst.patch_lichamen == [ga.opslaan_lichaam(lichaam, vast.updated_at, ("perceel",))]


def nep_api(dienst):
    dienst.access_tokens["tok"] = {"data:read", "catalog:write"}

    class Tokens:
        def access_token(self):
            return "tok"

        def refresh(self):
            return False

    return ApiClient(dienst, Tokens())


def twee_projecten(dienst):
    """Project A (te wijzigen) en project B van een collega, beide met `perceel` in Utrecht: B houdt Utrecht vast."""
    ander = "6f1c1d6a-0000-4000-8000-000000000002"
    dienst.gebieden = [UTRECHT, ZEIST]
    gebied = {"kind": "areas", "areas": [UTRECHT]}
    dienst.projecten = [
        {"id": PID, "name": "A", "area": gebied, "entities": ["perceel"], "level": "wijzigen"},
        {"id": ander, "name": "B", "area": gebied, "entities": ["perceel"], "level": "zien"},
    ]
    return ga.lichaam(Gebied({"kind": "areas", "areas": [ZEIST]}, "lijst"))


def test_wijzigt_een_collega_het_project_na_de_controle_dan_weigert_de_dienst_en_is_er_niets_opgeslagen():
    """motomoio/core#4698: de controle van de plugin is geslaagd, en vlak voor het schrijven wijzigt een collega het
    project. Zonder `expectedUpdatedAt` schreef de plugin daar stil overheen."""
    dienst = NepDienst()
    lichaam = twee_projecten(dienst)
    api = nep_api(dienst)
    vast = ga.haal_basis(api, PID)
    getoond = catalog.area_preview(api, PID, lichaam)
    dienst.bij_patch = lambda: dienst.wijzig_gebied(PID, {"kind": "areas", "areas": [UTRECHT, ZEIST]})
    with pytest.raises(ApiError) as fout:
        ga.opslaan(api, PID, lichaam, getoond, vast)
    assert (fout.value.status, fout.value.code) == (409, "PROJECT_CHANGED")
    assert dienst.patch_lichamen == []
    assert dienst.projecten[0]["area"] == {"kind": "areas", "areas": [UTRECHT, ZEIST]}  # wat de collega opsloeg
    w = ga.weigering(fout.value)
    assert w.tekst == ga.ANDER_GEWIJZIGD and w.herbouw and w.vervallen and not w.onzeker
    assert ga.bereikte_de_dienst(fout.value)


def test_verliest_er_na_de_controle_meer_dan_bevestigd_dan_weigert_de_dienst_en_is_er_niets_opgeslagen():
    """motomoio/core#4698: de gebruiker zag "er verdwijnt niets" (project B houdt Utrecht voor perceel). Vlak voor het
    schrijven koppelt een collega perceel los uit B. Zonder `confirmedLoss` verdween de data zonder bevestiging."""
    dienst = NepDienst()
    lichaam = twee_projecten(dienst)
    api = nep_api(dienst)
    vast = ga.haal_basis(api, PID)
    getoond = catalog.area_preview(api, PID, lichaam)
    assert getoond.verdwijnt == ()
    dienst.bij_patch = lambda: dienst.projecten[1].update(entities=[])
    with pytest.raises(ApiError) as fout:
        ga.opslaan(api, PID, lichaam, getoond, vast)
    assert (fout.value.status, fout.value.code) == (409, "AREA_LOSES_DATA")
    assert dienst.patch_lichamen == [] and dienst.projecten[0]["area"] == {"kind": "areas", "areas": [UTRECHT]}
    w = ga.weigering(fout.value)
    assert w.tekst == ga.VERANDERD and w.vervallen and not w.herbouw and not w.onzeker
    # Opnieuw bekijken toont het verlies; na die bevestiging gaat het met de nieuwe lijst wel door.
    getoond = catalog.area_preview(api, PID, lichaam)
    assert getoond.verdwijnt == ("perceel",)
    ga.opslaan(api, PID, lichaam, getoond, ga.haal_basis(api, PID))
    assert dienst.patch_lichamen == [ga.opslaan_lichaam(lichaam, vast.updated_at, ("perceel",))]


def test_een_dienst_die_de_toetsen_nog_niet_kent_weigert_het_opslaan_met_een_gewone_zin():
    dienst = NepDienst()
    dienst.toets_velden = ()  # vóór backend v0.259.4
    lichaam = twee_projecten(dienst)
    api = nep_api(dienst)
    with pytest.raises(ApiError) as fout:
        ga.opslaan(api, PID, lichaam, catalog.area_preview(api, PID, lichaam), ga.haal_basis(api, PID))
    assert fout.value.status == 400 and dienst.patch_lichamen == []
    w = ga.weigering(fout.value)
    assert w.tekst == f"{ga.EIGEN_ZIN[400]} {NIETS_GEWIJZIGD}" and not w.onzeker


@pytest.mark.parametrize(
    "velden",
    [
        {"expectedUpdatedAt": None},
        {"expectedUpdatedAt": "2026-12-01T09:00:00.000"},  # zonder zone
        {"confirmedLoss": None},
        {"confirmedLoss": "perceel"},
    ],
)
def test_de_nepdienst_weigert_een_lege_of_ongeldige_toets_met_400(velden):
    dienst = NepDienst()
    twee_projecten(dienst)
    api = nep_api(dienst)
    data = json.dumps({"area": {"kind": "areas", "areas": [ZEIST]}, **velden}).encode()
    with pytest.raises(ApiError) as fout:
        catalog.patch_area(api, PID, data)
    assert fout.value.status == 400 and dienst.patch_lichamen == []


def test_wijzigt_een_collega_het_gebied_na_het_openen_dan_draait_de_plugin_dat_niet_terug():
    """K1: het venster opende op A; een collega maakte er A + Zeist van. De plugin stuurt A + Binnenstad (wat de
    gebruiker zag en koos) niet: Zeist zou verdwijnen terwijl het nergens in het venster stond."""
    dienst = NepDienst()
    dienst.gebieden = [UTRECHT, ZEIST, {k: v for k, v in BUURT.items() if k != "vintage"}]
    dienst.projecten = [
        {
            "id": PID,
            "name": "A",
            "area": {"kind": "areas", "areas": [UTRECHT]},
            "entities": ["pand"],
            "level": "wijzigen",
        },
    ]
    api = nep_api(dienst)
    vast = ga.haal_basis(api, PID)
    lichaam = ga.lichaam(Gebied({"kind": "areas", "areas": [UTRECHT, BUURT]}, "lijst"))
    getoond = catalog.area_preview(api, PID, lichaam)
    dienst.wijzig_gebied(PID, {"kind": "areas", "areas": [UTRECHT, ZEIST]})
    with pytest.raises(ga.StandVeranderd) as fout:
        ga.opslaan(api, PID, lichaam, getoond, vast)
    assert dienst.patch_lichamen == []
    assert fout.value.basis.project.area == {"kind": "areas", "areas": [UTRECHT, ZEIST]}


def test_de_nepdienst_geeft_area_empty_op_een_lege_vorm():
    dienst = NepDienst()
    dienst.projecten = [{"id": PID, "name": "A", "area": {"kind": "none"}, "entities": [], "level": "wijzigen"}]
    api = nep_api(dienst)
    with pytest.raises(ApiError) as fout:
        catalog.area_preview(api, PID, b'{"area":{"kind":"shape","geometry":{"type":"Polygon","coordinates":[]}}}')
    assert (fout.value.status, fout.value.code) == (400, "AREA_EMPTY")
    assert "leeg" in ga.proef_mislukt(fout.value)


# -- de zinnen -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fout", "deel"),
    [
        (ApiError(0, None, "Geen verbinding met motomo."), "geen verbinding"),
        (
            ApiError(503, "AREA_UNAVAILABLE", "Het gebied kon nu niet worden gecontroleerd."),
            "niet worden gecontroleerd",
        ),
        (ApiError(500, None, "Internal server error"), "kon de gevolgen nu niet nagaan"),
        (ApiError(200, catalog.GEEN_BEVESTIGING, "x"), "geen bruikbaar antwoord"),
        (ApiError(429, None, "Too Many Requests"), "te veel verzoeken"),
        (ApiError(409, "WORK_AREA_FIXED", "Het werkgebied pas je aan in de instellingen."), "werkgebied pas je aan"),
        (ApiError(403, "PROJECT_NOT_EDITABLE", "Je mag dit project niet wijzigen."), "niet wijzigen"),
        (ApiError(400, None, "Bad Request"), "nam dit gebied niet aan"),
        (NotLoggedIn(), "Niet ingelogd"),
        (OngeldigVerzoek(catalog.ONGELDIG_PROJECT), "niet herkennen"),
        (ValueError("token abc"), "fout in de plugin"),
    ],
)
def test_een_mislukte_proefstand_zegt_waarom_en_dat_er_niet_kan_worden_opgeslagen(fout, deel):
    tekst = ga.proef_mislukt(fout)
    assert deel.lower() in tekst.lower()
    assert tekst.endswith(ga.ZONDER_PROEFSTAND)
    assert "token abc" not in tekst


def test_weigeringen_van_het_opslaan():
    w = ga.weigering(ApiError(402, "DATABASE_FULL", "Dit past niet in je database."))
    assert (w.tekst, w.abonnement, w.onzeker, w.vervallen) == (
        "Dit past niet in je database. Er is niets gewijzigd.",
        True,
        False,
        False,
    )
    assert ga.weigering(ApiError(402, None, "Payment Required")).tekst.startswith(ga.EIGEN_ZIN[402])
    w = ga.weigering(ApiError(409, "AREA_CHANGED", "Het gebied van dit project is intussen …"))
    assert w.vervallen and w.herbouw and not w.onzeker and w.tekst == ga.ANDER_GEWIJZIGD
    w = ga.weigering(ga.StandVeranderd())
    assert w.vervallen and w.tekst == ga.VERANDERD
    w = ga.weigering(ga.ControleMislukt(ApiError(0, None, "Geen verbinding met motomo.")))
    assert w.vervallen and not w.onzeker and "niets gewijzigd" in w.tekst and "geen verbinding" in w.tekst.lower()
    w = ga.weigering(ApiError(403, "PROJECT_NOT_EDITABLE", "Je mag dit project niet wijzigen."))
    assert w.tekst == "Je mag dit project niet wijzigen. Er is niets gewijzigd." and not w.onzeker
    w = ga.weigering(ApiError(409, "WORK_AREA_FIXED", "Het werkgebied pas je aan in de instellingen."))
    assert "werkgebied" in w.tekst and not w.onzeker
    w = ga.weigering(ApiError(503, "shape_unavailable", "De vorm is nu niet te verwerken."))
    assert not w.onzeker  # vóór de transactie: zeker niets opgeslagen
    assert ga.weigering(ApiError(429, None, "x")).tekst == ga.TE_VEEL


@pytest.mark.parametrize(
    "fout",
    [
        ApiError(0, None, "Geen verbinding met motomo."),
        ApiError(500, None, "Internal server error"),
        ApiError(503, None, "Service Unavailable"),
        ApiError(200, catalog.GEEN_BEVESTIGING, "x"),
        ApiError(302, None, "x"),
        NietUitgevoerd(ACTIE_AFGEBROKEN),
        RuntimeError("iets"),
    ],
)
def test_elk_ander_antwoord_is_niet_zeker_en_ververst(fout):
    w = ga.weigering(fout)
    assert w.onzeker
    assert "aangepast" not in w.tekst or "niet zeker" in w.tekst or "Afgebroken" in w.tekst
    assert ga.bereikte_de_dienst(fout)


def test_niet_uitgevoerd_en_niet_ingelogd_zijn_zeker_niets():
    for fout in (NietUitgevoerd("Je koos Annuleren. Er is niets gewijzigd."), NotLoggedIn()):
        w = ga.weigering(fout)
        assert not w.onzeker and w.tekst == fout.message
        assert not ga.bereikte_de_dienst(fout)


def test_gelukt_noemt_wat_de_dienst_teruggaf():
    opgeslagen = project({"kind": "areas", "areas": [BUURT]})
    assert ga.gelukt_tekst(project(), opgeslagen) == (
        "Het gebied van Alpha is nu Binnenstad (buurt, Utrecht). Hoe ver de levering is, zie je in Mijn projecten."
    )
    vorm = project({"kind": "shape"}, km2=3.2)
    assert ga.gelukt_tekst(project(), vorm).startswith("Het gebied van Alpha is nu een eigen vorm (ongeveer 3,2 km²)")
    for onleesbaar in (None, {"kind": "raar"}, {"kind": "areas", "areas": [{"x": 1}]}):
        assert ga.gelukt_tekst(project(), project(onleesbaar)) == ga.OPGESLAGEN.format(project="Alpha")


def test_past_zegt_niet_dat_het_in_de_database_past():
    assert ga.PAST == "Je abonnement houdt dit opslaan niet tegen."


# -- de lijst met een opgeslagen gebied boven de 500 ---------------------------------------------------------------


def test_een_opgeslagen_gebied_boven_500_mag_terug_en_kleiner_maar_niet_groter():
    alle = [Treffer("buurt", f"BU{i:08d}", f"Buurt {i}", None) for i in range(612)]
    opgeslagen = {t.sleutel for t in alle}
    assert len(gz.gebied(alle, opgeslagen=opgeslagen).area["areas"]) == 612
    assert len(gz.gebied(alle[:600], opgeslagen=opgeslagen).area["areas"]) == 600
    nieuw = Treffer("buurt", "BU99999999", "Nieuw", None)
    with pytest.raises(GebiedFout):
        gz.gebied([*alle[:600], nieuw], opgeslagen=opgeslagen)
    with pytest.raises(GebiedFout):
        gz.gebied(alle)  # zonder opgeslagen gebied blijft de grens 500


@pytest.mark.parametrize(
    ("fout", "reden"),
    [
        (ApiError(0, None, "Geen verbinding met motomo."), "er is geen verbinding met motomo."),
        (ApiError(200, catalog.GEEN_BEVESTIGING, "x"), "motomo gaf geen bruikbaar antwoord."),
        (ApiError(500, None, "Internal server error"), "motomo heeft nu een storing."),
        (ApiError(429, None, "Too Many Requests"), "motomo krijgt nu te veel verzoeken."),
        (ApiError(404, "PROJECT_NOT_FOUND", "Dit project bestaat niet."), "Dit project bestaat niet."),
        (ValueError("token abc"), "er ging iets mis in de plugin (zie het logboek)."),
    ],
)
def test_ophalen_en_de_controle_hebben_eigen_redenen_zonder_de_zin_van_de_proefstand(fout, reden):
    tekst = ga.ophalen_mislukt(fout)
    assert tekst == f"Het huidige gebied van dit project ophalen lukt nu niet: {reden} " + (
        "Zonder dat kan de plugin het niet aanpassen."
    )
    controle = ga.weigering(ga.ControleMislukt(fout)).tekst
    for zin in (tekst, controle):
        assert "gevolgen bekijken" not in zin.lower() and "token abc" not in zin
    assert reden in controle


def test_ander_gewijzigd_noemt_het_project_en_dat_er_niets_is_opgeslagen():
    assert ga.ANDER_GEWIJZIGD.startswith("Iemand anders heeft dit project intussen gewijzigd.")
    assert "Er is niets opgeslagen." in ga.ANDER_GEWIJZIGD
