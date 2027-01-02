# SPDX-License-Identifier: GPL-2.0-or-later
import pytest

from motomo.core.offline_stand import ACTUEEL, MOMENTOPNAME, NIET_BESCHIKBAAR, ONBEKEND, VEROUDERD, Kopie
from motomo.core.offline_verversen import (
    REDEN_ANDER_BESTAND,
    REDEN_GEEN_RIJ,
    REDEN_IN_BEWERKING,
    REDEN_NIET_BESCHIKBAAR,
    REDEN_PROJECT_WEG,
    REDEN_UIT_PROJECT,
    Kandidaat,
    Overgeslagen,
    aanbouw_tabel,
    verdwenen_kolom,
    verversplan,
)

GPKG = "/map/motomo.gpkg"
BRONLAGEN = {"p1": (("sleutel", "Panden"),)}


def kopie(brontabel="pand", geometriekolom="geometrie"):
    return Kopie(brontabel, geometriekolom, "2026-01-02T10:00:00Z", "2026-01-01T10:00:00Z", 3)


def kandidaat(laag_id, **anders):
    waarden = {
        "naam": f"Laag {laag_id}",
        "project_id": "p1",
        "sleutel": "sleutel",
        "gpkg": GPKG,
        "filter": "",
        "kopie": kopie(),
        "in_bewerking": False,
    }
    return Kandidaat(laag_id, **{**waarden, **anders})


def test_de_knop_neemt_alleen_verouderd():
    standen = {"verouderd": VEROUDERD, "actueel": ACTUEEL, "onbekend": ONBEKEND, "momentopname": MOMENTOPNAME}
    plan = verversplan([kandidaat(i) for i in standen], standen, BRONLAGEN, {})
    assert plan.laag_ids == ("verouderd",)
    assert plan.overgeslagen == ()


@pytest.mark.parametrize("gekozen", ["actueel", "onbekend"])
def test_per_laag_mag_elke_stand(gekozen):
    standen = {"verouderd": VEROUDERD, "actueel": ACTUEEL, "onbekend": ONBEKEND}
    plan = verversplan([kandidaat(i) for i in standen], standen, BRONLAGEN, {}, alleen={gekozen})
    assert plan.laag_ids == (gekozen,)
    assert plan.overgeslagen == ()


def test_volgorde_van_de_kandidaten():
    plan = verversplan([kandidaat("b"), kandidaat("a")], {}, BRONLAGEN, {}, alleen={"a", "b"})
    assert plan.laag_ids == ("b", "a")


@pytest.mark.parametrize(
    ("anders", "stand", "bronlagen", "reden"),
    [
        ({"kopie": None}, VEROUDERD, BRONLAGEN, REDEN_GEEN_RIJ),
        ({"gpkg": "/elders.gpkg"}, VEROUDERD, BRONLAGEN, REDEN_ANDER_BESTAND),
        ({}, NIET_BESCHIKBAAR, BRONLAGEN, REDEN_NIET_BESCHIKBAAR),
        ({}, VEROUDERD, {"p1": None}, REDEN_PROJECT_WEG),
        ({}, VEROUDERD, {}, REDEN_PROJECT_WEG),
        ({"sleutel": "weg"}, VEROUDERD, BRONLAGEN, REDEN_UIT_PROJECT),
        ({"in_bewerking": True}, VEROUDERD, BRONLAGEN, REDEN_IN_BEWERKING),
        # Twee redenen passen: de eerste telt.
        ({"kopie": None, "gpkg": "/elders.gpkg"}, VEROUDERD, BRONLAGEN, REDEN_GEEN_RIJ),
        ({"gpkg": "/elders.gpkg"}, NIET_BESCHIKBAAR, BRONLAGEN, REDEN_ANDER_BESTAND),
        ({}, NIET_BESCHIKBAAR, {"p1": None}, REDEN_NIET_BESCHIKBAAR),
        ({"in_bewerking": True}, VEROUDERD, {"p1": None}, REDEN_PROJECT_WEG),
        ({"sleutel": "weg", "in_bewerking": True}, VEROUDERD, BRONLAGEN, REDEN_UIT_PROJECT),
    ],
)
def test_redenen_in_volgorde(anders, stand, bronlagen, reden):
    eerste = kandidaat("eerste", kopie=kopie("weg"))  # doet niet mee, bepaalt wel het bestand
    plan = verversplan([eerste, kandidaat("a", **anders)], {"a": stand}, bronlagen, {}, alleen={"a"})
    assert plan.laag_ids == ()
    assert plan.overgeslagen == (Overgeslagen("a", "Laag a", reden),)


def test_in_bewerking_geldt_voor_de_hele_tabel():
    kandidaten = [
        kandidaat("gekozen"),
        kandidaat("open", in_bewerking=True),
        kandidaat("andere_kolom", kopie=kopie("pand", "hoogtelijn")),
    ]
    standen = {"gekozen": VEROUDERD, "open": ACTUEEL, "andere_kolom": VEROUDERD}
    plan = verversplan(kandidaten, standen, BRONLAGEN, {})
    assert plan.laag_ids == ("andere_kolom",)
    assert plan.overgeslagen == (Overgeslagen("gekozen", "Laag gekozen", REDEN_IN_BEWERKING),)


def test_laag_uit_het_motomo_project():
    kandidaten = [kandidaat("weg", sleutel="weg"), kandidaat("er_nog")]
    plan = verversplan(kandidaten, {"weg": VEROUDERD, "er_nog": VEROUDERD}, BRONLAGEN, {})
    assert plan.laag_ids == ("er_nog",)
    assert plan.overgeslagen == (Overgeslagen("weg", "Laag weg", REDEN_UIT_PROJECT),)


def test_niet_in_kopie():
    bronlagen = {"p1": (("sleutel", "Panden"), ("nieuw", "Wegen")), "p2": None}
    kandidaten = [kandidaat("a"), kandidaat("b", project_id="p2", sleutel="x")]
    assert verversplan(kandidaten, {}, bronlagen, {}).niet_in_kopie == ("Wegen",)
    assert verversplan(kandidaten, {}, bronlagen, {"p1": {"nieuw"}}).niet_in_kopie == ()
    assert verversplan(kandidaten, {}, bronlagen, {}, alleen={"a"}).niet_in_kopie == ()


def test_niet_in_kopie_kijkt_per_project():
    bronlagen = {"p1": (("sleutel", "Panden"),), "p2": (("sleutel", "Panden van twee"),)}
    assert verversplan([kandidaat("a")], {}, bronlagen, {}).niet_in_kopie == ("Panden van twee",)


def test_een_genoemde_laag_met_een_ander_filter_is_niet_ook_niet_in_de_kopie():
    """In motomo kreeg de laag een ander filter, dus een andere sleutel."""
    lagen = (("pand|geometrie|nieuw", "Panden"), ("pand|geometrie|x", "Wegen"), ("weg|geometrie|", "Panden"))
    bronlagen = {"p1": lagen}
    kandidaten = [kandidaat("a", naam="Panden", sleutel="pand|geometrie|oud")]
    plan = verversplan(kandidaten, {"a": VEROUDERD}, bronlagen, {})
    assert plan.overgeslagen == (Overgeslagen("a", "Panden", REDEN_UIT_PROJECT),)
    assert plan.niet_in_kopie == ("Wegen", "Panden")  # de laatste op een andere tabel
    # Wordt de laag niet genoemd, dan hoort die van motomo in de melding.
    assert verversplan(kandidaten, {"a": ACTUEEL}, bronlagen, {}).niet_in_kopie == ("Panden", "Wegen", "Panden")


def test_een_laag_die_er_in_motomo_nog_zo_is_verbergt_geen_ontbrekende_laag():
    """Twee lagen met dezelfde naam op één tabel, met een ander filter: de ene is in bewerking, de andere ontbreekt."""
    bronlagen = {"p1": (("pand|geometrie|x", "Panden"), ("pand|geometrie|y", "Panden"))}
    kandidaten = [kandidaat("a", naam="Panden", sleutel="pand|geometrie|x", in_bewerking=True)]
    plan = verversplan(kandidaten, {"a": VEROUDERD}, bronlagen, {})
    assert plan.overgeslagen == (Overgeslagen("a", "Panden", REDEN_IN_BEWERKING),)
    assert plan.niet_in_kopie == ("Panden",)


def test_aanbouw_tabel():
    assert aanbouw_tabel("pand__hoogtelijn") == "pand__hoogtelijn__motomo_nieuw"


@pytest.mark.parametrize("filter_, verdwenen", [
    ("\"soort\" = 'a'", True),
    ("\"SOORT\" = 'a'", True),
    ("\"naam\" = 'soort'", False),
    ("\"naam\" = '\"soort\"'", False),
    ("\"naam\" = 'd''Or' AND \"soort\" IS NULL", True),
    ('"met ""aanhaling""" = 1', True),
    ('"naam" = "nooit een kolom"', False),
    ("", False),
])
def test_verdwenen_kolom(filter_, verdwenen):
    oud, nieuw = ("fid", "naam", "Soort", 'met "aanhaling"'), ("fid", "Naam")
    assert verdwenen_kolom(filter_, oud, nieuw) is verdwenen
    assert verdwenen_kolom(filter_, oud, oud) is False
