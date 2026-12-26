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

PID = "6f1c1d6a-0000-4000-8000-000000000001"
UTRECHT = {"type": "gemeente", "ref": "GM0344", "label": "Utrecht", "context": "Utrecht"}
BUURT = {"type": "buurt", "ref": "BU03440000", "label": "Binnenstad", "context": "Utrecht", "vintage": "2023"}


@pytest.fixture(autouse=True)
def nep_hosts(monkeypatch):
    monkeypatch.setattr(config, "API_URL", "https://api.example")


def project(area=None, km2=None, naam="Alpha"):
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
    assert ga.TWIJFEL in g.waarschuwing


def test_verdwijnt_er_niets_dan_geen_dreigende_tekst():
    g = ga.gevolgen(stand(entities=[("pand", False, True)]), {})
    assert g.kan_opslaan and g.waarschuwing == ""
    assert ga.NIETS_WEG in g.tekst and "Let op" not in g.tekst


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
PROJECT = {"id": PID, "name": "Alpha", "area": {"kind": "none"}, "entities": ["pand"], "level": "wijzigen"}


def test_opslaan_controleert_eerst_dezelfde_proefstand_met_dezelfde_bytes():
    transport = FakeTransport(json_response(200, PROEF), json_response(200, PROJECT))
    api = ApiClient(transport, FakeTokens())
    getoond = catalog._proefstand(PROEF)
    uitkomst = ga.opslaan(api, PID, b'{"area":{"kind":"none"}}', getoond)
    assert uitkomst.id == PID
    assert [(c.method, c.body) for c in transport.calls] == [
        ("POST", b'{"area":{"kind":"none"}}'),
        ("PATCH", b'{"area":{"kind":"none"}}'),
    ]


def test_is_de_stand_intussen_anders_dan_slaat_de_plugin_niet_op():
    meer = {**PROEF, "entities": [*PROEF["entities"], {"entity": "perceel", "loses": True, "gains": False}]}
    transport = FakeTransport(json_response(200, meer))
    api = ApiClient(transport, FakeTokens())
    with pytest.raises(ga.StandVeranderd):
        ga.opslaan(api, PID, b"{}", catalog._proefstand(PROEF))
    assert [c.method for c in transport.calls] == ["POST"]  # geen PATCH


@pytest.mark.parametrize(
    "antwoord",
    [ApiError(0, None, "Geen verbinding met motomo."), json_response(500, {}), json_response(200, {"changed": True})],
)
def test_mislukt_de_controle_dan_slaat_de_plugin_niet_op(antwoord):
    transport = FakeTransport(antwoord)
    api = ApiClient(transport, FakeTokens())
    with pytest.raises(ga.ControleMislukt):
        ga.opslaan(api, PID, b"{}", catalog._proefstand(PROEF))
    assert [c.method for c in transport.calls] == ["POST"]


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
    getoond = catalog.area_preview(api, PID, lichaam)
    assert getoond.verdwijnt == ()  # project B houdt Utrecht voor perceel
    dienst.projecten[1]["entities"] = []
    with pytest.raises(ga.StandVeranderd):
        ga.opslaan(api, PID, lichaam, getoond)
    assert dienst.patch_lichamen == []
    # Zonder verandering gaat precies het voorvertoonde lichaam weg.
    getoond = catalog.area_preview(api, PID, lichaam)
    ga.opslaan(api, PID, lichaam, getoond)
    assert dienst.patch_lichamen == [lichaam]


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
    assert w.vervallen and not w.onzeker and w.tekst == ga.VERANDERD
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


def test_gelukt():
    gebied = Gebied({"kind": "none"}, "het kaartbeeld", 3.2)
    assert ga.gelukt_tekst(project(), gebied) == (
        "Het gebied van Alpha is nu het kaartbeeld (ongeveer 3,2 km²). "
        "Hoe ver de levering is, zie je in Mijn projecten."
    )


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
