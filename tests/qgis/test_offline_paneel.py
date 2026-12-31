# SPDX-License-Identifier: GPL-2.0-or-later
"""Het paneel "Offline kopie" in Mijn projecten, zonder en met sessie (motomoio/core#4839). Zonder database:
`offline_lagen` is hier nagemaakt; het teruglezen van een echte map staat in test_offline_herkennen.py."""

import json
import threading

import pytest
from fakes import FakeTokens, json_response
from qgis.core import QgsProject, QgsVectorLayer
from qgis.PyQt.QtCore import QCoreApplication
from test_projects_tab import (
    ENTITEITEN,
    PID,
    Opzet,
    Routes,
    pomp,
    tabs_sluiten,  # noqa: F401 - autouse: de tabs na elke test sluiten
)
from test_zet_op import ZetOpRoutes

from motomo.api.errors import ApiError, NotLoggedIn
from motomo.core import layers
from motomo.core.offline_project import EIGENSCHAP
from motomo.core.offline_stand import (
    ACTUEEL,
    MOMENTOPNAME,
    NIET_BESCHIKBAAR,
    ONBEKEND,
    VEROUDERD,
    Kopie,
    OfflineLaag,
    tijd_tekst,
)
from motomo.ui import offline_paneel as op
from motomo.ui import projects_tab

VROEG, LAAT = "2026-12-29T10:00:00.000Z", "2026-12-30T11:30:00.000Z"
BRON = "2026-12-20T08:00:00.000Z"
NIEUWER = "2026-12-28T08:00:00.000Z"


def offline_laag(laag_id, naam, gekopieerd_op=LAAT, bron_bijgewerkt=BRON, tabel="pand"):
    return OfflineLaag(laag_id, naam, Kopie(tabel, "geometrie", gekopieerd_op, bron_bijgewerkt, 3))


PAND, PERCEEL = offline_laag("l1", "Panden"), offline_laag("l2", "Percelen", VROEG, None)


def rijen(paneel):
    return [
        (paneel.boom.topLevelItem(i).text(0), paneel.boom.topLevelItem(i).text(1))
        for i in range(paneel.boom.topLevelItemCount())
    ]


def gekopieerd(tijdstip):
    return f"gekopieerd op {tijd_tekst(tijdstip)}"


DATUMS = [
    ("Panden", gekopieerd(LAAT)),
    ("Percelen", gekopieerd(VROEG)),
    ("Drones", gekopieerd(LAAT)),
    ("Wegen", gekopieerd(LAAT)),
]


@pytest.fixture
def paneel():
    p = op.OfflinePaneel()
    yield p
    p.deleteLater()


LAGEN = (("Panden", "pand", LAAT), ("Percelen", "perceel", VROEG), ("Drones", "drone", LAAT), ("Wegen", "weg", LAAT))


def motomo_laag(naam):
    """Een laag in het open project die bij project PID hoort, zoals na Zet op en in een offline kopie."""
    laag = QgsVectorLayer("Point?crs=EPSG:4326", naam, "memory")
    laag.setCustomProperty(layers.PROJECT_PROPERTY, PID)
    assert QgsProject.instance().addMapLayer(laag) is not None
    return laag


@pytest.fixture
def offline_open(monkeypatch):
    """Een offline kopie als het open project, met vier lagen. `offline_lagen` geeft de lagen die er nog in staan."""
    project = QgsProject.instance()
    project.clear()
    lagen = []
    for naam, tabel, tijdstip in LAGEN:
        laag = motomo_laag(naam)
        lagen.append(offline_laag(laag.id(), naam, tijdstip, tabel=tabel))
    zet_projecten(PID)
    monkeypatch.setattr(
        projects_tab, "offline_lagen", lambda project: tuple(la for la in lagen if project.mapLayer(la.laag_id))
    )
    yield lagen
    project.clear()


def zet_projecten(*ids):
    waarde = json.dumps({"projecten": [{"id": pid, "naam": "Utrecht"} for pid in ids]})
    assert QgsProject.instance().writeEntry(*EIGENSCHAP, waarde)


# -- het paneel zelf -------------------------------------------------------------------------------------


def test_stand_tekst():
    assert op.stand_tekst(PAND, None) == gekopieerd(LAAT)
    assert op.stand_tekst(OfflineLaag("l3", "Weg", None), None) == "onbekend"
    assert op.stand_tekst(OfflineLaag("l3", "Weg", None), ONBEKEND) == "onbekend"
    assert op.stand_tekst(PERCEEL, MOMENTOPNAME) == "momentopname van " + tijd_tekst(VROEG)
    for stand in (ACTUEEL, VEROUDERD, ONBEKEND, NIET_BESCHIKBAAR):
        assert op.stand_tekst(PAND, stand) == stand


def test_paneel_per_laag(paneel):
    paneel.toon([PAND, PERCEEL], None, op.NIET_VERGELEKEN)
    assert paneel.kop.text() == "Offline kopie" and paneel.regel.text() == op.NIET_VERGELEKEN
    assert [paneel.boom.headerItem().text(i) for i in range(paneel.boom.columnCount())] == ["Laag", "Stand"]
    assert rijen(paneel) == [("Panden", gekopieerd(LAAT)), ("Percelen", gekopieerd(VROEG))]
    assert [paneel.boom.topLevelItem(i).data(0, op.LAAG_ID) for i in range(2)] == ["l1", "l2"]
    assert paneel.boom.topLevelItem(0).toolTip(0) == "Panden"  # in een smal dock valt de naam weg
    assert not paneel.oudste.isHidden()
    assert paneel.oudste.text() == f"Oudste laag: gekopieerd op {tijd_tekst(VROEG)}."

    paneel.toon([PERCEEL, PAND], {"l1": VEROUDERD}, "Een regel.")
    assert rijen(paneel) == [("Percelen", gekopieerd(VROEG)), ("Panden", VEROUDERD)]  # zonder stand: de datum
    assert paneel.regel.text() == "Een regel."
    percelen, panden = (paneel.boom.topLevelItem(i).toolTip(1) for i in range(2))
    assert percelen == gekopieerd(VROEG)  # geen tijd van de bron
    assert gekopieerd(LAAT) in panden and tijd_tekst(BRON) in panden


def test_paneel_als_het_geopackage_weg_is(paneel):
    paneel.toon([PAND], None, op.NIET_VERGELEKEN)
    paneel.toon([OfflineLaag("l1", "Panden", None), OfflineLaag("l2", "Percelen", None)], None, op.NIET_VERGELEKEN)
    assert rijen(paneel) == [("Panden", "onbekend"), ("Percelen", "onbekend")]
    assert paneel.regel.text() == op.KOPIE_ONLEESBAAR
    assert paneel.oudste.isHidden()

    paneel.toon([OfflineLaag("l1", "Panden", None), PERCEEL], None, op.NIET_VERGELEKEN)
    assert paneel.regel.text() == op.NIET_VERGELEKEN and not paneel.oudste.isHidden()  # één rij ontbreekt

    paneel.toon([], None, op.NIET_VERGELEKEN)
    assert rijen(paneel) == [] and paneel.regel.text() == op.GEEN_LAGEN
    assert paneel.oudste.isHidden()


# -- in Mijn projecten -----------------------------------------------------------------------------------


def test_uitgelogd_staat_het_paneel_boven_de_uitleg(offline_open):
    o = Opzet(ingelogd=False)
    o.ouder.show()
    o.tab.project_geopend()
    QCoreApplication.processEvents()
    paneel, kolom = o.tab.kopie_paneel, o.tab.layout()
    assert not paneel.isHidden() and not o.tab.uitleg.isHidden()
    assert kolom.indexOf(paneel) == 0 < kolom.indexOf(o.tab.uitleg)
    assert rijen(paneel) == DATUMS
    assert paneel.regel.text() == op.NIET_VERGELEKEN
    assert o.tab.boom.isHidden() and o.tab._knoppen.isHidden() and o.tab._opzetten.isHidden()
    assert o.meldingen == [] and o.routes.calls == []


def test_een_gewoon_project_heeft_geen_paneel():
    QgsProject.instance().clear()
    o = Opzet(ingelogd=False)
    o.tab.project_geopend()
    assert o.tab.kopie_paneel.isHidden()


def test_na_het_sluiten_van_het_project_is_het_paneel_weg(offline_open):
    o = Opzet(ingelogd=False)
    o.tab.project_geopend()
    assert not o.tab.kopie_paneel.isHidden()
    QgsProject.instance().clear()
    o.tab.project_gesloten()
    assert o.tab.kopie_paneel.isHidden()


@pytest.mark.parametrize("wissel", ["project_geopend", "project_gesloten"])
def test_een_ander_project_begint_zonder_standen(offline_open, wissel):
    o = Opzet(ingelogd=False)
    o.tab._offline_standen, o.tab._offline_regel = {offline_open[0].laag_id: ACTUEEL}, "Oude regel."
    o.tab._offline_bijwerken()
    assert rijen(o.tab.kopie_paneel)[0] == ("Panden", ACTUEEL)
    getattr(o.tab, wissel)()
    assert o.tab._offline_standen is None and o.tab._offline_regel == op.NIET_VERGELEKEN
    assert rijen(o.tab.kopie_paneel)[0] == ("Panden", gekopieerd(LAAT))


def test_een_tabblad_dat_later_komt_toont_het_paneel_meteen(offline_open):
    o = Opzet(ingelogd=False)
    assert not o.tab.kopie_paneel.isHidden() and rijen(o.tab.kopie_paneel) == DATUMS


def test_een_laag_weghalen_werkt_de_rijen_bij_ook_uitgelogd(offline_open):
    o = Opzet(ingelogd=False)
    QgsProject.instance().removeMapLayer(offline_open[0].laag_id)
    assert o.tab._lagen_timer.isActive()
    pomp(lambda: len(rijen(o.tab.kopie_paneel)) == 3)
    assert rijen(o.tab.kopie_paneel) == DATUMS[1:]
    assert o.routes.calls == [] and o.meldingen == []


def test_met_sessie_staat_het_paneel_boven_de_boom(offline_open):
    o = Opzet()
    o.laad()
    assert not o.tab.kopie_paneel.isHidden() and not o.tab.boom.isHidden()
    QgsProject.instance().removeMapLayer(offline_open[0].laag_id)
    pomp(lambda: len(rijen(o.tab.kopie_paneel)) == 3)


# -- met sessie: vergelijken met de catalogus ------------------------------------------------------------

STANDEN = [
    ("Panden", "verouderd"),
    ("Percelen", "actueel"),
    ("Drones", "momentopname van " + tijd_tekst(LAAT)),
    ("Wegen", "bron niet meer beschikbaar"),
]


def entiteit(naam, bijgewerkt, refresh="monthly"):
    state = {**ENTITEITEN[0]["state"], "updatedAt": bijgewerkt}
    return {**ENTITEITEN[0], "entity": naam, "table": naam, "refresh": refresh, "state": state, "aspects": []}


def entiteiten(perceel="2026-12-20T08:00:00Z"):
    """De catalogus van nu: `pand` is nieuwer dan de kopie, `perceel` gelijk (anders geschreven), `weg` ontbreekt."""
    return json_response(
        200, [entiteit("pand", NIEUWER), entiteit("perceel", perceel), entiteit("drone", NIEUWER, "direct")]
    )


def vergeleken(**antwoorden):
    """Een ingelogd tabblad dat klaar is met laden."""
    antwoorden.setdefault("entities", entiteiten())
    o = Opzet(Routes(**antwoorden))
    pomp(lambda: not o.tab.bezig)
    return o


def ververs(o):
    o.tab.vernieuwen_knop.click()
    assert o.tab.bezig
    pomp(lambda: not o.tab.bezig)


def toont_datums(o, regel=op.NIET_VERGELEKEN):
    paneel = o.tab.kopie_paneel
    return (
        not paneel.isHidden()
        and rijen(paneel) == DATUMS
        and paneel.regel.text() == regel
        and o.tab._offline_standen is None
    )


def test_met_sessie_per_laag_de_stand(offline_open):
    o = vergeleken()
    QgsProject.instance().setDirty(False)
    o.tab.project_geopend()
    assert toont_datums(o) and o.tab.bezig  # eerst de datums, de vergelijking loopt
    pomp(lambda: not o.tab.bezig)
    paneel = o.tab.kopie_paneel
    assert rijen(paneel) == STANDEN
    assert paneel.regel.text() == op.VERGELEKEN == "Vergeleken met motomo."
    assert gekopieerd(LAAT) in paneel.boom.topLevelItem(0).toolTip(1)
    assert paneel.oudste.text() == f"Oudste laag: gekopieerd op {tijd_tekst(VROEG)}."
    assert o.meldingen == [] and not QgsProject.instance().isDirty()


def test_vernieuwen_vergelijkt_opnieuw(offline_open):
    o = vergeleken()
    assert rijen(o.tab.kopie_paneel) == STANDEN
    o.routes.antwoorden["/entities"] = entiteiten(perceel=NIEUWER)
    ververs(o)
    assert rijen(o.tab.kopie_paneel)[1] == ("Percelen", "verouderd")


@pytest.fixture(params=["geen antwoord", "geen sessie"])
def geen_verbinding(request, monkeypatch):
    """(wat `/projects` geeft, de fout die de client daarvan maakt). Een 401 met een token dat niet te verversen is,
    wordt `NotLoggedIn`."""
    if request.param == "geen sessie":
        monkeypatch.setattr(FakeTokens, "refresh", lambda self: False)
        return json_response(401, {}), NotLoggedIn()
    fout = ApiError(0, None, "Geen verbinding met motomo.")
    return fout, fout


def test_zonder_verbinding_geen_melding(offline_open, geen_verbinding):
    antwoord, _fout = geen_verbinding
    o = vergeleken(projects=antwoord)
    assert toont_datums(o) and o.meldingen == []

    o = vergeleken()
    assert rijen(o.tab.kopie_paneel) == STANDEN
    o.routes.antwoorden["/projects"] = antwoord
    ververs(o)
    assert toont_datums(o) and o.meldingen == []


def test_een_andere_fout_blijft_een_melding(offline_open):
    o = vergeleken()
    o.routes.antwoorden["/projects"] = json_response(500, {"statusCode": 500, "message": "stuk"})
    ververs(o)
    assert toont_datums(o) and len(o.meldingen) == 1


def test_in_een_gewoon_project_blijft_geen_verbinding_een_melding(geen_verbinding):
    antwoord, fout = geen_verbinding
    QgsProject.instance().clear()
    o = vergeleken(projects=antwoord)
    assert o.meldingen == [str(fout)] and o.tab.kopie_paneel.isHidden()


def test_andere_organisatie(offline_open):
    onbekend = ("6f1c1d6a-0000-4000-8000-00000000000a", "6f1c1d6a-0000-4000-8000-00000000000b")
    zet_projecten(*onbekend)
    o = vergeleken()
    assert toont_datums(o, op.ANDERE_ORGANISATIE) and o.meldingen == []

    zet_projecten(onbekend[0], PID)  # één bekend project is genoeg
    ververs(o)
    assert rijen(o.tab.kopie_paneel) == STANDEN and o.tab.kopie_paneel.regel.text() == op.VERGELEKEN

    zet_projecten(*onbekend)  # wat eerder was vergeleken blijft niet staan
    ververs(o)
    assert toont_datums(o, op.ANDERE_ORGANISATIE)

    zet_projecten()  # niet te zeggen van welke projecten de kopie is
    ververs(o)
    assert rijen(o.tab.kopie_paneel) == STANDEN


@pytest.fixture
def wacht():
    """Een antwoord dat pas komt als de test het vrijgeeft; na de test altijd, zodat de taak niet blijft hangen."""
    vrij = threading.Event()
    yield vrij
    vrij.set()


def na(wacht, antwoord):
    def geef():
        assert wacht.wait(10)
        return antwoord

    return geef


def gevraagd(o, pad):
    return any(url.endswith(pad) for url in o.routes.calls)


@pytest.mark.parametrize("leeg", [True, False], ids=["leeg", "het volgende is al offline"])
def test_antwoord_na_sluiten_van_het_project(offline_open, wacht, leeg):
    o = Opzet(Routes(entities=na(wacht, entiteiten())))
    pomp(lambda: gevraagd(o, "/entities"))
    if leeg:
        QgsProject.instance().clear()
    o.tab.project_gesloten()
    wacht.set()
    pomp(lambda: not o.tab.bezig)
    assert o.tab.boom.topLevelItemCount() > 0  # de projecten zelf zijn wel geladen
    assert o.tab._offline_standen is None
    if leeg:
        assert o.tab.kopie_paneel.isHidden()
    else:
        assert toont_datums(o)


def test_uitloggen_haalt_de_standen_weg(offline_open):
    o = vergeleken()
    assert rijen(o.tab.kopie_paneel) == STANDEN
    o.ingelogd = False
    o.tab.sessie_bijgewerkt()
    assert toont_datums(o) and o.meldingen == []


def test_inloggen_vergelijkt(offline_open):
    o = Opzet(Routes(entities=entiteiten()), ingelogd=False)
    o.tab.project_geopend()
    assert toont_datums(o) and o.routes.calls == []
    o.ingelogd = True
    o.tab.sessie_bijgewerkt()
    pomp(lambda: not o.tab.bezig)
    assert rijen(o.tab.kopie_paneel) == STANDEN


def geen_nieuwe_lagen(o):
    return not o.tab.controle_bezig and o.tab._nieuw == {} and o.tab.nieuw.isHidden() and o.tab.toevoegen.isHidden()


def test_offline_zoekt_niet_naar_nieuwe_lagen(offline_open):
    o = Opzet(ZetOpRoutes(entities=entiteiten()))
    o.laad()
    o.tab.project_geopend()
    pomp(lambda: not o.tab.bezig)
    assert rijen(o.tab.kopie_paneel) == STANDEN
    assert geen_nieuwe_lagen(o) and not gevraagd(o, "/qgis")


def test_een_lopende_zoektocht_naar_nieuwe_lagen_vervalt_als_een_offline_project_opengaat(wacht):
    project = QgsProject.instance()
    project.clear()
    motomo_laag("Panden")
    routes = ZetOpRoutes()
    pad = f"/projects/{PID}/qgis"
    routes.antwoorden[pad] = na(wacht, routes.antwoorden[pad])
    o = Opzet(routes)
    pomp(lambda: gevraagd(o, "/qgis"))
    zet_projecten(PID)
    o.tab.project_geopend()
    wacht.set()
    pomp(lambda: not o.tab.bezig and not o.tab._beheer.taken)
    assert geen_nieuwe_lagen(o)
    project.clear()
