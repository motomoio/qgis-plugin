# SPDX-License-Identifier: GPL-2.0-or-later
"""De knop "Toevoegen" bij één entiteit in Mijn projecten: alleen de lagen van die entiteit in het open project."""

import threading

import pytest
from fakes import json_response
from qgis.core import QgsProject
from qgis.PyQt.QtWidgets import QPushButton
from test_projects_tab import PID, ZONDER, pomp, project, stand
from test_zet_op import (
    ZetOpOpzet,
    ZetOpRoutes,
    motomo_lagen,
    qgz_antwoord,
    schoon_project,  # noqa: F401 - autouse: hoofdwachtwoord en een schoon project
    zet_op,
)

from motomo.core import layers
from motomo.ui import projects_tab


def entiteit(naam, titel, tabel, toestand, aspecten=()):
    return {
        "entity": naam,
        "known": True,
        "refresh": "auto",
        "title": titel,
        "projectIds": [PID],
        "table": tabel,
        "state": toestand,
        "aspects": list(aspecten),
    }


GEVULD_ASPECT = {"aspect": "gebruik", "title": "Gebruik", "table": "pand_actueel__gebruik", "state": stand()}
ENTITEITEN = [
    entiteit("pand", "Pand", "pand_actueel", stand(), [GEVULD_ASPECT]),
    entiteit("perceel", "Perceel", "perceel", stand(filled=False, update={"kind": "pending"})),
    entiteit("meetpunt", "Meetpunt", "meetpunt", stand()),
    entiteit("weg", "Weg", "weg_zonder_laag", stand()),
]
PROJECTEN = [
    project(entiteiten=("pand", "perceel", "meetpunt", "weg")),
    project(ZONDER, "Heel NL", "none", False, ("meetpunt",)),
]


def routes(**kw):
    kw.setdefault("entities", json_response(200, ENTITEITEN))
    return ZetOpRoutes(projects=json_response(200, PROJECTEN), **kw)


def opzet(**kw):
    o = ZetOpOpzet(routes(**kw))
    o.laad()
    o.kies(0)
    return o


def item(o, naam, project=0):
    ouder = o.projecten()[project]
    for i in range(ouder.childCount()):
        if ouder.child(i).data(0, projects_tab.ENTITEIT) == naam:
            return ouder.child(i)
    raise AssertionError(naam)


def widget(o, naam, project=0):
    return o.tab.boom.itemWidget(item(o, naam, project), projects_tab.STAND_KOLOM)


def knop(o, naam, project=0):
    w = widget(o, naam, project)
    assert isinstance(w, QPushButton), w
    return w


def klik(o, naam, aantal=1):
    voor = len(o.meldingen) + len(o.succes)
    knop(o, naam).click()
    pomp(lambda: len(o.meldingen) + len(o.succes) >= voor + aantal and not o.tab.zet_op_bezig)


def tabellen():
    return sorted(la.customProperty(layers.KEY_PROPERTY).split("|")[0] for la in motomo_lagen())


def qgis_aanvragen(o):
    return [c for c in o.routes.calls if c.endswith(f"/projects/{PID}/qgis")]


# -- de knop ---------------------------------------------------------------------------------------------


def test_een_gevulde_entiteit_die_er_nog_niet_staat_heeft_een_knop_toevoegen_met_uitleg():
    o = opzet()
    k = knop(o, "pand")
    assert k.text() == "Toevoegen" and k.isEnabled()
    assert item(o, "pand").text(1) == "" and item(o, "pand").toolTip(1) == "gevuld, 1.200 rijen"
    assert "alleen" in k.toolTip() and "Zet op in QGIS" in k.toolTip()
    assert knop(o, "meetpunt").isEnabled()


def test_een_entiteit_die_nog_wacht_heeft_geen_knop_en_de_stand_zegt_waarom():
    o = opzet()
    assert widget(o, "perceel") is None
    assert item(o, "perceel").text(1) == "wacht op vulling"


def test_alleen_het_gekozen_project_heeft_knoppen():
    o = opzet()
    assert widget(o, "meetpunt", project=1) is None
    assert item(o, "meetpunt", project=1).text(1) == "gevuld, 1.200 rijen"
    o.kies(1)
    assert widget(o, "pand") is None and item(o, "pand").text(1) == "gevuld, 1.200 rijen"
    assert isinstance(widget(o, "meetpunt", project=1), QPushButton)


def test_een_aspect_kiezen_telt_als_het_project_kiezen():
    o = opzet()
    o.tab.boom.setCurrentItem(item(o, "pand").child(0))
    assert knop(o, "pand").isEnabled()


def test_toevoegen_zet_alleen_de_lagen_van_die_entiteit_neer_ook_haar_aspecten():
    o = opzet()
    klik(o, "pand")
    assert o.meldingen == []
    assert o.succes == ["Pand: 2 lagen toegevoegd"]
    assert tabellen() == ["pand_actueel", "pand_actueel__gebruik"]
    assert {la.customProperty(layers.ENTITY_PROPERTY) for la in motomo_lagen()} == {"pand"}
    assert o.tab.regel.text() == "Pand: 2 lagen toegevoegd"


def test_een_aspect_dat_niet_gevuld_is_komt_niet_mee():
    fout = {**GEVULD_ASPECT, "state": stand(failed=True)}
    o = opzet(entities=json_response(200, [entiteit("pand", "Pand", "pand_actueel", stand(), [fout])]))
    klik(o, "pand")
    assert o.succes == ["Pand: 1 laag toegevoegd"]
    assert tabellen() == ["pand_actueel"]


def test_na_toevoegen_staat_de_entiteit_er_al_en_is_er_geen_knop_meer():
    o = opzet()
    klik(o, "pand")
    assert widget(o, "pand") is None
    assert item(o, "pand").text(1) == projects_tab.AL_IN_PROJECT == "staat al in het project"
    assert item(o, "pand").toolTip(1) == "gevuld, 1.200 rijen"  # de stand blijft te zien
    assert knop(o, "meetpunt").isEnabled()  # de andere entiteit blijft toe te voegen


def test_dezelfde_groep_stijl_en_verbinding_als_zet_op():
    o = opzet()
    klik(o, "meetpunt")
    [een] = motomo_lagen()
    een_bron, een_stijl, een_groep = een.source(), een.renderer().dump(), _groepen(een)
    QgsProject.instance().clear()  # telt niet als weghalen door de gebruiker
    o2 = ZetOpOpzet(routes())
    o2.laad()
    zet_op(o2)
    [via_zet_op] = [la for la in motomo_lagen() if la.customProperty(layers.KEY_PROPERTY).startswith("meetpunt|")]
    assert een_bron == via_zet_op.source() and "authcfg=" in een_bron
    assert een_stijl == via_zet_op.renderer().dump()
    assert een_groep == _groepen(via_zet_op)
    assert een_groep[0] == "Utrecht"


def _groepen(laag):
    knoop = QgsProject.instance().layerTreeRoot().findLayer(laag.id()).parent()
    pad = []
    while knoop is not None and knoop.parent() is not None:
        pad.insert(0, knoop.name())
        knoop = knoop.parent()
    return pad


def test_na_zet_op_staan_alle_gevulde_entiteiten_er_al():
    o = opzet()
    zet_op(o)
    for naam in ("pand", "meetpunt"):
        assert widget(o, naam) is None and item(o, naam).text(1) == projects_tab.AL_IN_PROJECT
    assert widget(o, "perceel") is None


def test_een_laag_weghalen_maakt_de_knop_weer_bruikbaar():
    o = opzet()
    klik(o, "meetpunt")
    [laag] = motomo_lagen()
    QgsProject.instance().removeMapLayer(laag.id())
    assert knop(o, "meetpunt").isEnabled()
    klik(o, "meetpunt")  # ook een weggehaalde laag komt op deze knop terug
    assert o.succes[-1] == "Meetpunt: 1 laag toegevoegd"
    assert tabellen() == ["meetpunt"]


def test_tijdens_het_ophalen_kan_niet_dubbel_geklikt_worden():
    los = threading.Event()

    def traag():
        los.wait(5)
        return qgz_antwoord()

    o = opzet(**{f"projects__{PID}__qgis": traag})
    k = knop(o, "pand")
    k.click()
    pomp(lambda: o.tab.zet_op_bezig)
    assert not knop(o, "pand").isEnabled() and not knop(o, "meetpunt").isEnabled()
    assert not o.tab.zet_op.isEnabled()
    knop(o, "pand").click()
    o.tab._entiteit_toevoegen("pand")  # ook buiten de knop om niet
    los.set()
    pomp(lambda: len(o.succes) >= 1 and not o.tab.zet_op_bezig)
    assert len(qgis_aanvragen(o)) == 1
    assert tabellen() == ["pand_actueel", "pand_actueel__gebruik"]


def test_zonder_laag_in_het_qgis_project_een_melding_en_niets_toegevoegd():
    o = opzet()
    klik(o, "weg")
    assert o.meldingen == ["Het QGIS-project van motomo heeft nog geen laag voor Weg."]
    assert motomo_lagen() == []
    assert o.tab.regel.text() == o.meldingen[0]
    assert widget(o, "weg") is not None  # de weergave blijft werken


def test_een_weigering_bij_toevoegen_is_een_melding_zoals_bij_zet_op():
    o = opzet(**{f"projects__{PID}__qgis": json_response(503, {"statusCode": 503, "code": "DB_UNAVAILABLE"})})
    klik(o, "pand")
    assert o.meldingen == ["De database is nu niet bereikbaar. Probeer het straks opnieuw."]
    assert motomo_lagen() == []
    assert knop(o, "pand").isEnabled()


@pytest.mark.parametrize("weggehaald", [False, True])
def test_toevoegen_houdt_de_tellingen_van_zet_op_bij(weggehaald):
    o = opzet()
    zet_op(o)
    pand = [la for la in motomo_lagen() if la.customProperty(layers.ENTITY_PROPERTY) == "pand"]
    QgsProject.instance().removeMapLayers([la.id() for la in pand])
    if not weggehaald:
        # Nieuwe lagen in plaats van weggehaalde: de controle telt ze als nieuw.
        QgsProject.instance().writeEntry(layers.SCOPE, layers._verwijderd_pad(PID), [])
        o.tab._nieuw[PID] = 2
    else:
        o.tab._opnieuw[PID] = tuple(layers.removed_keys(QgsProject.instance(), PID))
    o.tab._knoppen_bijwerken()
    klik(o, "pand")
    assert o.tab._nieuw.get(PID, 0) == 0
    assert o.tab._opnieuw.get(PID, ()) == ()
    assert o.tab.toevoegen.isHidden() and o.tab.terugzetten.isHidden()
