# SPDX-License-Identifier: GPL-2.0-or-later
"""De knop "Toevoegen" bij één entiteit in Mijn projecten: alleen de lagen van die entiteit in het open project."""

import threading

from fakes import json_response
from qgis.core import QgsProject
from qgis.PyQt.QtCore import QCoreApplication
from qgis.PyQt.QtWidgets import QPushButton
from test_layers import met_extra_laag
from test_projects_tab import (
    PID,
    ZONDER,
    pomp,
    project,
    stand,
    tabs_sluiten,  # noqa: F401 - autouse: de tabs na elke test sluiten
)
from test_zet_op import (
    ZetOpOpzet,
    ZetOpRoutes,
    eigen_stijlen,
    motomo_lagen,
    pand,
    qgz_antwoord,
    rood,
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
    kw.setdefault("projects", json_response(200, PROJECTEN))
    return ZetOpRoutes(**kw)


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
    # Het QGIS-project is nog nooit opgehaald: of er een laag voor "weg" is, weet het tabblad nog niet.
    assert knop(o, "weg").isEnabled()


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
    pomp(lambda: isinstance(widget(o, "meetpunt"), QPushButton))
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
    # Nu het QGIS-project bekend is: geen knop die alleen kan mislukken, wel waarom.
    assert widget(o, "weg") is None
    assert item(o, "weg").text(1) == projects_tab.GEEN_LAAG == "geen laag"
    tip = item(o, "weg").toolTip(1)
    assert tip.startswith("gevuld, 1.200 rijen") and "QGIS-project van motomo heeft hier (nog) geen laag" in tip


def test_na_zet_op_heeft_een_entiteit_zonder_laag_geen_knop():
    o = opzet()
    zet_op(o)
    assert widget(o, "weg") is None and item(o, "weg").text(1) == projects_tab.GEEN_LAAG


def test_een_weigering_bij_toevoegen_is_een_melding_zoals_bij_zet_op():
    o = opzet(**{f"projects__{PID}__qgis": json_response(503, {"statusCode": 503, "code": "DB_UNAVAILABLE"})})
    klik(o, "pand")
    assert o.meldingen == ["De database is nu niet bereikbaar. Probeer het straks opnieuw."]
    assert motomo_lagen() == []
    assert knop(o, "pand").isEnabled()


def test_toevoegen_telt_een_nieuwe_laag_uit_de_controle_af():
    extra = entiteit("extra", "Extra", "meetpunt_extra", stand())
    ents = json_response(200, [*ENTITEITEN, extra])
    projecten = json_response(200, [project(entiteiten=("pand", "meetpunt", "extra"))])
    o = ZetOpOpzet(routes(entities=ents, projects=projecten))
    o.laad()
    zet_op(o)
    o.routes.antwoorden[f"/projects/{PID}/qgis"] = qgz_antwoord(met_extra_laag(qgz_antwoord().body))
    o.tab.vernieuwen()
    pomp(lambda: "nieuwe laag" in o.projecten()[0].text(1))
    o.kies(0)
    assert not o.tab.toevoegen.isHidden()
    klik(o, "extra")
    assert o.succes[-1] == "Extra: 1 laag toegevoegd"
    assert o.projecten()[0].text(1) == ""
    assert o.tab.toevoegen.isHidden()


def test_toevoegen_haalt_teruggezette_lagen_van_de_knop_terugzetten_af():
    o = opzet()
    zet_op(o)
    pand = [la for la in motomo_lagen() if la.customProperty(layers.ENTITY_PROPERTY) == "pand"]
    QgsProject.instance().removeMapLayers([la.id() for la in pand])
    zet_op(o, aantal_meldingen=2)  # biedt de weggehaalde lagen aan om terug te zetten
    assert o.tab.terugzetten.text() == "2 eerder verwijderde lagen terugzetten"
    klik(o, "pand")
    assert o.succes[-1] == "Pand: 2 lagen toegevoegd"
    assert o.tab.terugzetten.isHidden()


# -- twee lagen op één tabel, aspecten en andere projecten ----------------------------------------------

EIGENDOM = {"aspect": "eigendom", "title": "Eigendom", "table": "perceel__eigendom", "state": stand()}
MET_PERCEEL = [entiteit("perceel", "Perceel", "perceel", stand(), [EIGENDOM]), *ENTITEITEN[2:]]


def perceel_opzet():
    o = opzet(entities=json_response(200, MET_PERCEEL))
    klik(o, "perceel")
    assert o.succes == ["Perceel: 3 lagen toegevoegd"]
    return o


def namen():
    return sorted(la.name() for la in motomo_lagen())


def test_een_van_twee_lagen_op_een_tabel_weghalen_brengt_de_knop_terug():
    o = perceel_opzet()
    assert item(o, "perceel").text(1) == projects_tab.AL_IN_PROJECT
    [nummer] = [la for la in motomo_lagen() if la.name() == "Perceelnummer"]
    QgsProject.instance().removeMapLayer(nummer.id())
    pomp(lambda: isinstance(widget(o, "perceel"), QPushButton))
    klik(o, "perceel")
    assert o.succes[-1] == "Perceel: 1 laag toegevoegd"
    assert namen() == ["Perceel", "Perceelnummer", "eigendom"]


def test_alleen_de_aspectlaag_weghalen_brengt_de_knop_terug_voor_alleen_het_aspect():
    o = perceel_opzet()
    [eigendom] = [la for la in motomo_lagen() if la.name() == "eigendom"]
    QgsProject.instance().removeMapLayer(eigendom.id())
    pomp(lambda: isinstance(widget(o, "perceel"), QPushButton))
    klik(o, "perceel")
    assert o.succes[-1] == "Perceel: 1 laag toegevoegd"
    assert namen() == ["Perceel", "Perceelnummer", "eigendom"]


def test_een_ander_project_met_dezelfde_entiteit_houdt_de_knop():
    o = opzet()
    klik(o, "meetpunt")
    assert item(o, "meetpunt").text(1) == projects_tab.AL_IN_PROJECT
    o.kies(1)
    assert knop(o, "meetpunt", project=1).isEnabled()


# -- bijwerken na lagen in het project ------------------------------------------------------------------


def test_veel_lagen_tegelijk_geven_een_bijwerking_en_na_sluiten_geen(monkeypatch):
    from qgis.core import QgsVectorLayer

    o = opzet()
    keer = []
    monkeypatch.setattr(o.tab, "_entiteitknoppen_bijwerken", lambda project: keer.append(project))
    for n in range(50):
        QgsProject.instance().addMapLayer(QgsVectorLayer("Point?crs=EPSG:4326", f"eigen {n}", "memory"))
    assert keer == []  # nog niets in de signalen zelf
    pomp(lambda: keer)
    for _ in range(10):
        QCoreApplication.processEvents()
    assert len(keer) == 1
    o.tab.sluit()
    QgsProject.instance().addMapLayer(QgsVectorLayer("Point?crs=EPSG:4326", "na sluiten", "memory"))
    for _ in range(10):
        QCoreApplication.processEvents()
    assert len(keer) == 1


def test_lagen_wijzigen_zonder_sessie_doet_niets(monkeypatch):
    from qgis.core import QgsVectorLayer

    o = opzet()
    keer = []
    monkeypatch.setattr(o.tab, "_entiteitknoppen_bijwerken", lambda project: keer.append(project))
    o.ingelogd = False
    QgsProject.instance().addMapLayer(QgsVectorLayer("Point?crs=EPSG:4326", "eigen", "memory"))
    for _ in range(10):
        QCoreApplication.processEvents()
    assert keer == []


# -- lagen die niet geladen kunnen worden (motomoio/core#4431) ---------------------------------------------

VERBINDING = ("db.example", "5432", "o'brien", "")


def test_toevoegen_op_een_tabel_die_er_nog_niet_is_zet_niets_neer_en_houdt_de_knop(monkeypatch):
    uitkomsten = [
        layers.DatabaseCheck(True, frozenset(), VERBINDING),
        layers.DatabaseCheck(True, frozenset({("motomo_data", "meetpunt")}), VERBINDING),
    ]
    monkeypatch.setattr(layers, "check_database", lambda qgz, authcfg: uitkomsten.pop(0))
    o = opzet()
    klik(o, "meetpunt")
    assert o.meldingen == ["Meetpunt: niet toegevoegd; de data staat nog niet in je database."]
    assert motomo_lagen() == []
    assert knop(o, "meetpunt").isEnabled()
    klik(o, "meetpunt")
    assert o.succes == ["Meetpunt: 1 laag toegevoegd"]
    assert tabellen() == ["meetpunt"]
    assert layers.removed_keys(QgsProject.instance(), PID) == []


def test_een_ongeldige_laag_krijgt_de_knop_herstellen_en_blijft_dezelfde_laag(monkeypatch):
    o = opzet()
    klik(o, "meetpunt")
    [oud] = motomo_lagen()
    kapot = {oud.id()}
    monkeypatch.setattr(layers, "is_valid", lambda laag: laag.id() not in kapot)
    monkeypatch.setattr(
        layers,
        "check_database",
        lambda qgz, authcfg: layers.DatabaseCheck(True, frozenset({("motomo_data", "meetpunt")}), VERBINDING),
    )
    o.tab._lagen_bijwerken()
    assert knop(o, "meetpunt").text() == projects_tab.HERSTELLEN
    assert knop(o, "meetpunt").toolTip() == projects_tab.HERSTEL_TIP
    klik(o, "meetpunt")  # db.example bestaat niet: het herstel lukt niet
    assert o.meldingen[-1] == "Meetpunt: niet hersteld; de laag staat er nog maar laadt niet."
    assert [la.id() for la in motomo_lagen()] == [oud.id()]
    assert layers.removed_keys(QgsProject.instance(), PID) == []


def test_herstellen_bij_een_entiteit_meldt_het_herstel(monkeypatch):
    o = opzet()
    klik(o, "meetpunt")
    [oud] = motomo_lagen()
    kapot = {oud.id()}
    monkeypatch.setattr(layers, "is_valid", lambda laag: laag.id() not in kapot)
    monkeypatch.setattr(layers, "_herstel", lambda lagen, *a: (kapot.clear() or ("meetpunt|geometrie|",), (), ()))
    o.tab._lagen_bijwerken()
    klik(o, "meetpunt")
    assert o.succes[-1] == "Meetpunt: 1 laag hersteld"
    assert item(o, "meetpunt").text(1) == projects_tab.AL_IN_PROJECT


def test_een_geldige_laag_blijft_staan_als_een_andere_laag_ongeldig_is(monkeypatch):
    o = opzet()
    klik(o, "pand")
    klik(o, "meetpunt")
    voor = {la.customProperty(layers.KEY_PROPERTY): la.id() for la in motomo_lagen()}
    kapot = {voor["meetpunt|geometrie|"]}
    monkeypatch.setattr(layers, "is_valid", lambda laag: laag.id() not in kapot)
    n = len(o.meldingen) + len(o.succes)
    o.tab._zet_op()
    pomp(lambda: len(o.meldingen) + len(o.succes) > n and not o.tab.zet_op_bezig)
    na = {la.customProperty(layers.KEY_PROPERTY): la.id() for la in motomo_lagen()}
    assert {k: na[k] for k in voor} == voor  # elke laag die er stond staat er nog, met hetzelfde id


def ongeldig(monkeypatch, *namen):
    """De lagen van deze entiteiten gelden vanaf hier als ongeldig."""
    kapot = {la.id() for la in motomo_lagen() if la.customProperty(layers.ENTITY_PROPERTY) in namen}
    monkeypatch.setattr(layers, "is_valid", lambda laag: laag.id() not in kapot)
    return kapot


def test_herstellen_bij_een_onbereikbare_database_zegt_niet_hersteld(monkeypatch):
    o = opzet()
    klik(o, "meetpunt")
    ongeldig(monkeypatch, "meetpunt")
    monkeypatch.setattr(layers, "check_database", lambda qgz, authcfg: layers.DatabaseCheck(reachable=False))
    o.tab._lagen_bijwerken()
    klik(o, "meetpunt")
    assert o.meldingen[-1] == f"Meetpunt: niet hersteld; {projects_tab.REDEN_ONBEREIKBAAR}."


def test_herstellen_zonder_tabel_noemt_de_reden(monkeypatch):
    o = opzet()
    klik(o, "meetpunt")
    ongeldig(monkeypatch, "meetpunt")
    monkeypatch.setattr(
        layers, "check_database", lambda qgz, authcfg: layers.DatabaseCheck(True, frozenset(), VERBINDING)
    )
    o.tab._lagen_bijwerken()
    klik(o, "meetpunt")
    assert o.meldingen[-1] == "Meetpunt: niet hersteld; de data staat nog niet in je database."


def test_ontbrekend_en_ongeldig_samen_geeft_een_knop_die_zegt_wat_hij_doet(monkeypatch):
    o = opzet()
    klik(o, "pand")
    [gebruik] = [la for la in motomo_lagen() if la.customProperty(layers.KEY_PROPERTY) == "pand_actueel__gebruik||"]
    QgsProject.instance().removeMapLayer(gebruik.id())
    ongeldig(monkeypatch, "pand")
    o.tab._lagen_bijwerken()
    assert knop(o, "pand").text() == projects_tab.TOEVOEGEN
    assert knop(o, "pand").toolTip() == projects_tab.TOEVOEGEN_EN_HERSTEL_TIP


def test_toevoegen_geeft_de_laag_de_eigen_standaard_en_noemt_hem(monkeypatch):
    eigen_stijlen(monkeypatch, rood())
    o = opzet()
    klik(o, "pand")
    assert o.succes == ["Pand: 2 lagen toegevoegd; 1 laag met je eigen stijl."] and o.meldingen == []
    assert pand().styleManager().currentStyle() == "rood"
