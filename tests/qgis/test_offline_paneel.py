# SPDX-License-Identifier: GPL-2.0-or-later
"""Het paneel "Offline kopie" in Mijn projecten, zonder en met sessie (motomoio/core#4839). Zonder database:
`offline_lagen` en `leesbaar` zijn hier nagemaakt; een echte map en een ingetrokken leesrecht staan in
test_offline_herkennen.py."""

import json
import sys
import threading

import pytest
from fakes import FakeTokens, json_response
from qgis.core import QgsApplication, QgsProject, QgsVectorLayer
from qgis.PyQt import sip
from qgis.PyQt.QtCore import QCoreApplication, QEvent, Qt
from qgis.PyQt.QtWidgets import QMenu, QPushButton
from test_projects_tab import (
    ENTITEITEN,
    PID,
    Opzet,
    pomp,
    tabs_sluiten,  # noqa: F401 - autouse: de tabs na elke test sluiten
)
from test_zet_op import DB_URL, LOGIN, ZetOpRoutes

from motomo.api.catalog import NO_DB_LOGIN
from motomo.api.errors import ApiError, NotLoggedIn
from motomo.core import layers, stijlopslag
from motomo.core.offline_inventaris import REDEN_BESTAAT_NIET, REDEN_GEEN_LEESRECHT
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
from motomo.ui import offline_venster as ov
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
    """Een offline kopie als het open project, met vier lagen. `offline_lagen` geeft de lagen die er nog in staan, en
    de login mag elke tabel nog lezen."""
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
    monkeypatch.setattr(projects_tab.layers, "ensure_db_authcfg", lambda login, database_id: "cfg0001")
    monkeypatch.setattr(projects_tab.tls, "service_for", lambda authcfg: "motomo-cfg0001")
    monkeypatch.setattr(projects_tab, "leesbaar", lambda tabellen, authcfg, service, login: {})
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


# -- de knop, het menu per rij en de voortgang (motomoio/core#4840) ---------------------------------------


def ontvangen(signaal):
    waarden = []
    signaal.connect(lambda *args: waarden.append(args))
    return waarden


def toon_menu(paneel, rij):
    """Rechtsklik op `rij` (None: onder de laatste rij); geeft de menu's die daarna open staan."""
    boom = paneel.boom
    plek = (
        boom.visualItemRect(boom.topLevelItem(rij)).center() if rij is not None else boom.viewport().rect().bottomLeft()
    )
    boom.customContextMenuRequested.emit(plek)
    return [menu for menu in paneel.findChildren(QMenu) if menu.isVisible()]


@pytest.fixture
def getoond(paneel):
    paneel.toon([PAND, PERCEEL], None, op.NIET_VERGELEKEN)
    paneel.resize(320, 400)
    paneel.show()
    QCoreApplication.processEvents()
    return paneel


def test_knop_volgt_zet_verversen(paneel):
    assert paneel.ververs.text() == "Ververs verouderde lagen"
    assert not paneel.ververs.isEnabled() and paneel.ververs.toolTip() == op.TIP_NIET_VERGELEKEN

    paneel.zet_verversen(op.TIP_GEEN_SESSIE, ())
    assert not paneel.ververs.isEnabled() and paneel.ververs.toolTip() == "Log in om lagen te verversen."
    paneel.toon([PAND], None, op.NIET_VERGELEKEN)
    assert not paneel.ververs.isEnabled() and paneel.ververs.toolTip() == op.TIP_GEEN_SESSIE

    paneel.zet_verversen("", ("l1",))
    tip = "Haal de stand van nu op voor de lagen waarvan de bron nieuwer is."
    assert paneel.ververs.isEnabled() and paneel.ververs.toolTip() == op.TIP_VERVERS == tip
    paneel.toon([PAND, PERCEEL], None, op.NIET_VERGELEKEN)
    assert paneel.ververs.isEnabled() and paneel.ververs.toolTip() == tip


def test_klik_geeft_het_signaal_uitgesteld(paneel):
    waarden = ontvangen(paneel.ververs_gevraagd)
    paneel.zet_verversen("", ())
    paneel.ververs.click()
    assert waarden == []  # niets binnen de afhandeling van de klik
    pomp(lambda: waarden)
    QCoreApplication.processEvents()
    assert waarden == [(None,)]


def test_menu_per_rij(getoond):
    waarden = ontvangen(getoond.ververs_gevraagd)
    getoond.zet_verversen("", ("l2",))
    assert getoond.boom.contextMenuPolicy() == Qt.ContextMenuPolicy.CustomContextMenu

    (menu,) = toon_menu(getoond, 1)  # de aanroep is meteen terug: geen geneste lus
    assert menu.parent() is getoond
    (actie,) = menu.actions()
    assert actie.text() == "Ververs deze laag" and actie.isEnabled()
    actie.trigger()
    assert waarden == []
    pomp(lambda: waarden)
    assert waarden == [(("l2",),)]
    menu.close()

    (menu,) = toon_menu(getoond, 0)
    (actie,) = menu.actions()
    assert actie.text() == op.ACTIE_VERVERS and not actie.isEnabled()
    menu.close()

    assert toon_menu(getoond, None) == []


def test_menu_na_opnieuw_vullen(getoond):
    waarden = ontvangen(getoond.ververs_gevraagd)
    getoond.zet_verversen("", ("l2",))
    (menu,) = toon_menu(getoond, 1)
    getoond.toon([PAND], {"l1": VEROUDERD}, op.VERGELEKEN)  # de rij van het menu is weg
    menu.actions()[0].trigger()
    pomp(lambda: waarden)
    assert waarden == [(("l2",),)]
    menu.close()


def test_een_gesloten_menu_blijft_niet_hangen(getoond):
    getoond.zet_verversen("", ("l1",))
    (menu,) = toon_menu(getoond, 0)
    menu.close()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert sip.isdeleted(menu)


@pytest.mark.parametrize("bron", ["knop", "menu"])
def test_geen_signaal_van_een_vernietigd_paneel(bron):
    paneel = op.OfflinePaneel()
    paneel.toon([PAND], None, op.NIET_VERGELEKEN)
    paneel.zet_verversen("", ("l1",))
    paneel.show()
    waarden = ontvangen(paneel.ververs_gevraagd)
    fouten = []
    oud, sys.excepthook = sys.excepthook, lambda *fout: fouten.append(fout[0])
    try:
        if bron == "knop":
            paneel.ververs.click()
        else:
            toon_menu(paneel, 0)[0].actions()[0].trigger()
        sip.delete(paneel)
        for _ in range(3):
            QCoreApplication.processEvents()
    finally:
        sys.excepthook = oud
    assert waarden == [] and fouten == []


def test_voortgang(paneel):
    waarden = ontvangen(paneel.annuleren_gevraagd)
    paneel.show()
    assert not paneel.voortgang.isVisible() and not paneel.annuleren.isVisible()

    paneel.zet_bezig("Tabel 1 van 2: pand")
    assert paneel.voortgang.isVisible() and paneel.voortgang.text() == "Tabel 1 van 2: pand"
    assert paneel.annuleren.isVisible() and paneel.annuleren.isEnabled()
    assert paneel.annuleren.text() == "Annuleren"
    paneel.toon([PAND], None, op.NIET_VERGELEKEN)  # een nieuwe inhoud laat de voortgang staan
    assert paneel.voortgang.isVisible() and paneel.voortgang.text() == "Tabel 1 van 2: pand"
    paneel.annuleren.click()
    assert waarden == [()]

    paneel.zet_bezig(ov.WORDT_GEANNULEERD, annuleerbaar=False)
    assert paneel.annuleren.isVisible() and not paneel.annuleren.isEnabled()
    paneel.zet_bezig(None)
    assert not paneel.voortgang.isVisible() and not paneel.annuleren.isVisible()


def test_smal_dock(getoond):
    """De knop en een lange tabelnaam drijven de minimale breedte van het paneel niet op."""
    smal = getoond.minimumSizeHint().width()
    assert smal < getoond.ververs.sizeHint().width()
    lang = "Tabel 1 van 2: " + "een_hele_lange_tabelnaam_" * 6
    getoond.zet_bezig(lang)
    QCoreApplication.processEvents()
    assert getoond.minimumSizeHint().width() < 200
    assert getoond.width() == 320
    assert getoond.voortgang.toolTip() == lang
    assert getoond.annuleren.width() >= getoond.annuleren.sizeHint().width()  # de tekst duwt de knop niet weg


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
    o = Opzet(ZetOpRoutes())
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
    """Een ingelogd tabblad dat klaar is met laden, vergelijken en het nagaan van de leesrechten."""
    antwoorden.setdefault("entities", entiteiten())
    o = Opzet(ZetOpRoutes(**antwoorden))
    wacht_tot_klaar(o)
    return o


def wacht_tot_klaar(o):
    """De volgende taak start in de terugroep van de vorige: zonder taken is alles klaar."""
    pomp(lambda: not o.tab.bezig and not o.tab._beheer.taken)


def ververs(o):
    o.tab.vernieuwen_knop.click()
    assert o.tab.bezig
    wacht_tot_klaar(o)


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
    wacht_tot_klaar(o)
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


@pytest.mark.parametrize("volgende", ["leeg", "online", "offline"])
def test_antwoord_na_sluiten_van_het_project(offline_open, wacht, volgende):
    o = Opzet(ZetOpRoutes(entities=na(wacht, entiteiten())))
    pomp(lambda: gevraagd(o, "/entities"))
    if volgende != "offline":
        QgsProject.instance().clear()
    o.tab.project_gesloten()
    if volgende == "online":
        motomo_laag("Panden")
        o.tab.project_geopend()
    assert o.tab.bezig and not gevraagd(o, "/qgis")
    wacht.set()
    wacht_tot_klaar(o)
    assert o.tab.boom.topLevelItemCount() > 0  # de projecten zelf zijn wel geladen
    assert o.tab._offline_standen is None
    if volgende == "offline":
        assert toont_datums(o)
    else:
        assert o.tab.kopie_paneel.isHidden()
    assert gevraagd(o, "/qgis") is (volgende == "online")  # de gewone zoektocht naar nieuwe lagen
    assert o.meldingen == [] and DB_URL not in o.routes.calls


def test_uitloggen_haalt_de_standen_weg(offline_open):
    o = vergeleken()
    assert rijen(o.tab.kopie_paneel) == STANDEN
    o.ingelogd = False
    o.tab.sessie_bijgewerkt()
    assert toont_datums(o) and o.meldingen == []


def test_inloggen_vergelijkt(offline_open):
    o = Opzet(ZetOpRoutes(entities=entiteiten()), ingelogd=False)
    o.tab.project_geopend()
    assert toont_datums(o) and o.routes.calls == []
    o.ingelogd = True
    o.tab.sessie_bijgewerkt()
    wacht_tot_klaar(o)
    assert rijen(o.tab.kopie_paneel) == STANDEN


def geen_nieuwe_lagen(o):
    return not o.tab.controle_bezig and o.tab._nieuw == {} and o.tab.nieuw.isHidden() and o.tab.toevoegen.isHidden()


def test_offline_zoekt_niet_naar_nieuwe_lagen(offline_open):
    o = Opzet(ZetOpRoutes(entities=entiteiten()))
    o.laad()
    o.tab.project_geopend()
    wacht_tot_klaar(o)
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
    wacht_tot_klaar(o)
    assert geen_nieuwe_lagen(o)
    project.clear()


@pytest.mark.parametrize(
    ("offline", "waar"),
    [(True, "/entities"), (False, "/entities"), (True, "leesbaar")],
    ids=["catalogus", "gewoon project", "leesrecht"],
)
def test_een_vergelijking_die_het_dichte_dock_afbrak_begint_bij_het_tonen_opnieuw(
    offline_open, monkeypatch, wacht, offline, waar
):
    o = vergeleken()
    if not offline:
        QgsProject.instance().clear()
    antwoord, bezig = o.routes.antwoorden["/entities"], threading.Event()

    def lees(*_args):
        bezig.set()
        assert wacht.wait(10)
        return {}

    if waar == "leesbaar":
        monkeypatch.setattr(projects_tab, "leesbaar", lees)
    else:
        o.routes.antwoorden["/entities"] = na(wacht, antwoord)
    o.tab.project_geopend()
    if not offline:
        o.tab.vernieuwen()
    if waar == "leesbaar":
        pomp(bezig.is_set)
    assert o.tab.bezig is (waar != "leesbaar")  # de catalogus is dan al binnen
    o.tab.annuleer()
    wacht.set()
    pomp(lambda: not o.tab._beheer.taken)
    o.routes.antwoorden["/entities"] = antwoord

    o.tab.ververs_als_nodig()
    assert o.tab.bezig is offline  # in een gewoon project staat de lijst er nog
    wacht_tot_klaar(o)
    if offline:
        assert rijen(o.tab.kopie_paneel) == STANDEN and o.tab.kopie_paneel.regel.text() == op.VERGELEKEN

    o.tab.annuleer()  # er liep niets
    o.tab.ververs_als_nodig()
    assert not o.tab.bezig


# -- lagen toevoegen en herstellen kan niet in een offline kopie -----------------------------------------


def entiteitknoppen(o):
    """De knoppen "Toevoegen" en "Herstellen" in de boom, op hun tekst."""
    boom = o.tab.boom
    items = [ouder.child(i) for ouder in o.projecten() for i in range(ouder.childCount())]
    widgets = [boom.itemWidget(item, projects_tab.STAND_KOLOM) for item in items]
    return {knop.text(): knop for knop in widgets if isinstance(knop, QPushButton)}


def test_knoppen_uit_in_een_offline_project(offline_open, monkeypatch):
    percelen = QgsProject.instance().mapLayer(offline_open[1].laag_id)
    percelen.setCustomProperty(layers.KEY_PROPERTY, "perceel|geometrie|")
    monkeypatch.setattr(layers, "is_valid", lambda laag: laag.id() != percelen.id())
    o = vergeleken()
    o.kies(0)
    tip = "Dit is een offline kopie. Open het online project om lagen toe te voegen of te herstellen."
    assert projects_tab.OFFLINE_TIP == tip
    in_boom = entiteitknoppen(o)
    assert set(in_boom) == {"Toevoegen", "Herstellen"}
    for knop in (o.tab.zet_op, o.tab.toevoegen, o.tab.terugzetten, o.tab.offline, *in_boom.values()):
        assert not knop.isEnabled() and knop.toolTip() == tip, knop.text()
    for knop in (o.tab.vernieuwen_knop, o.tab.toon_gebied, o.tab.ahn):
        assert knop.isEnabled() and knop.toolTip() != tip, knop.text()

    QgsProject.instance().removeMapLayer(offline_open[0].laag_id)  # de knoppen in de boom volgen de lagen
    pomp(lambda: not o.tab._lagen_timer.isActive())
    assert all(not knop.isEnabled() and knop.toolTip() == tip for knop in entiteitknoppen(o).values())

    QgsProject.instance().clear()
    o.tab.project_gesloten()
    assert o.tab.zet_op.isEnabled() and o.tab.zet_op.toolTip() == ""
    assert o.tab.offline.toolTip() == ov.TIP_GEEN_LAGEN
    knop = entiteitknoppen(o)["Toevoegen"]
    assert knop.isEnabled() and knop.toolTip() == projects_tab.EEN_LAAG_TIP
    assert o.tab.toevoegen.isEnabled() and o.tab.terugzetten.isEnabled()
    assert o.tab.toevoegen.toolTip() == o.tab.terugzetten.toolTip() == ""


def test_zonder_gekozen_project_zegt_zet_op_ook_offline_waarom(offline_open):
    o = vergeleken()
    o.tab.boom.clearSelection()
    o.tab.boom.setCurrentItem(None)
    assert not o.tab.zet_op.isEnabled() and o.tab.zet_op.toolTip() == projects_tab.OFFLINE_TIP


def test_zet_op_doet_niets_in_een_offline_project(offline_open):
    o = vergeleken()
    o.kies(0)
    o.routes.calls.clear()
    o.tab._zet_op()
    o.tab._entiteit_toevoegen("pand")
    o.tab._offline_voorbereiden()
    assert not o.tab.zet_op_bezig and o.tab.offline_stand == "rust" and not o.tab._beheer.taken
    assert o.routes.calls == [] and o.meldingen == []


@pytest.mark.parametrize("entiteit", [None, "pand"])
def test_offline_geopend_tijdens_zet_op(monkeypatch, wacht, entiteit):
    bezig, geimporteerd = threading.Event(), []

    def controleer(_qgz, _authcfg):
        bezig.set()
        assert wacht.wait(10)

    monkeypatch.setattr(layers, "ensure_db_authcfg", lambda login, database_id: "cfg0001")
    monkeypatch.setattr(layers, "check_database", controleer)
    monkeypatch.setattr(layers, "import_layers", lambda *args, **kwargs: geimporteerd.append(args))
    project = QgsProject.instance()
    project.clear()
    o = Opzet(ZetOpRoutes())
    wacht_tot_klaar(o)
    o.kies(0)
    o.tab._zet_op(entiteit=entiteit)
    pomp(bezig.is_set)
    zet_projecten(PID)
    o.tab.project_geopend()
    wacht.set()
    wacht_tot_klaar(o)
    assert geimporteerd == [] and project.mapLayers() == {}
    assert o.meldingen == [projects_tab.OFFLINE_NIET_TOEGEVOEGD]
    assert o.meldingen == ["Geen lagen toegevoegd: het open project is een offline kopie."]
    assert not o.tab.zet_op_bezig and not o.tab.zet_op.isEnabled()
    project.clear()


# -- mag het lid de tabellen nog lezen? ------------------------------------------------------------------

GEHEIM = "geheim"


@pytest.fixture
def logboek():
    regels = []

    def ontvang(tekst, _tag, _niveau):
        regels.append(tekst)

    QgsApplication.messageLog().messageReceived.connect(ontvang)
    yield regels
    QgsApplication.messageLog().messageReceived.disconnect(ontvang)


def toont_catalogus_zonder_leesrecht(o):
    """De standen uit de catalogus staan er, met de regel dat het leesrecht niet is nagegaan."""
    return rijen(o.tab.kopie_paneel) == STANDEN and o.tab.kopie_paneel.regel.text() == op.LEESRECHT_ONBEKEND


@pytest.mark.parametrize("reden", [REDEN_GEEN_LEESRECHT, REDEN_BESTAAT_NIET])
def test_onleesbare_tabel_is_niet_beschikbaar(offline_open, monkeypatch, reden):
    tweede = motomo_laag("Percelen op naam")  # een tweede laag op hetzelfde paar
    offline_open.append(offline_laag(tweede.id(), "Percelen op naam", VROEG, tabel="perceel"))
    aanroepen = []

    def nep(tabellen, authcfg, service, login):
        aanroepen.append((threading.current_thread(), tabellen, authcfg, service, login))
        return {("perceel", "geometrie"): reden}

    monkeypatch.setattr(projects_tab, "leesbaar", nep)
    o = vergeleken()

    weg = "bron niet meer beschikbaar"
    assert rijen(o.tab.kopie_paneel) == [
        STANDEN[0],
        ("Percelen", weg),
        *STANDEN[2:],
        ("Percelen op naam", weg),
    ]
    assert o.tab.kopie_paneel.regel.text() == op.VERGELEKEN and o.meldingen == []
    ((thread, tabellen, authcfg, service, login),) = aanroepen
    assert thread is not threading.main_thread()
    assert [(b.tabel, b.geometriekolom, b.gpkg_tabel) for b in tabellen] == [
        (tabel, "geometrie", tabel) for tabel in ("pand", "perceel", "drone", "weg")
    ]
    assert (authcfg, service) == ("cfg0001", "motomo-cfg0001")
    assert (login.username, login.database) == (LOGIN["username"], LOGIN["database"])


@pytest.mark.parametrize(
    ("waar", "fout"),
    [
        ("leesbaar", stijlopslag.Onbereikbaar(GEHEIM)),
        ("leesbaar", stijlopslag.AndereLogin(GEHEIM)),
        ("leesbaar", RuntimeError(f"password={GEHEIM}")),
        ("hoofdwachtwoord", layers.AuthStoreError(GEHEIM)),
        ("login", ApiError(404, NO_DB_LOGIN, GEHEIM)),
        ("service", None),
    ],
    ids=["onbereikbaar", "andere login", "onverwacht", "geen hoofdwachtwoord", "geen databaselogin", "geen service"],
)
def test_controle_mislukt(offline_open, monkeypatch, logboek, waar, fout):
    def gooi(*_args):
        raise fout

    routes = ZetOpRoutes(entities=entiteiten())
    if waar == "leesbaar":
        monkeypatch.setattr(projects_tab, "leesbaar", gooi)
    elif waar == "hoofdwachtwoord":
        monkeypatch.setattr(projects_tab.layers, "ensure_db_authcfg", gooi)
    elif waar == "login":
        routes.login = json_response(404, {"statusCode": 404, "code": fout.code, "message": GEHEIM})
    else:
        monkeypatch.setattr(projects_tab.tls, "service_for", lambda authcfg: None)
    o = Opzet(routes)
    wacht_tot_klaar(o)

    assert toont_catalogus_zonder_leesrecht(o) and o.meldingen == []
    soort = "KopieFout" if fout is None else type(fout).__name__
    assert [regel for regel in logboek if soort in regel]
    assert not [regel for regel in logboek if GEHEIM in regel]

    o.tab.annuleer()  # de controle is klaar, ook al mislukte ze: er is niets afgebroken
    o.tab.ververs_als_nodig()
    assert not o.tab.bezig


@pytest.mark.parametrize(
    "levering", [{"state": "not-delivering", "reason": "no-right"}, {"state": "not-delivering", "databaseId": "db1"}]
)
def test_zonder_levering_geen_controle(offline_open, levering):
    o = vergeleken(delivery=json_response(200, levering))
    assert toont_catalogus_zonder_leesrecht(o) and o.meldingen == []
    assert DB_URL not in o.routes.calls


def test_andere_organisatie_geen_controle(offline_open):
    zet_projecten("6f1c1d6a-0000-4000-8000-00000000000a")
    o = vergeleken()
    assert toont_datums(o, op.ANDERE_ORGANISATIE) and DB_URL not in o.routes.calls


def test_zonder_leesbare_kopie_geen_controle(offline_open):
    offline_open[:] = [OfflineLaag(laag.laag_id, laag.naam, None) for laag in offline_open]
    o = vergeleken()
    assert o.tab.kopie_paneel.regel.text() == op.KOPIE_ONLEESBAAR and DB_URL not in o.routes.calls


@pytest.mark.parametrize("waar", ["login", "hoofdwachtwoord", "leesbaar"])
def test_project_dicht_tijdens_de_controle(offline_open, monkeypatch, wacht, waar):
    """Er gaat een andere offline kopie open; het antwoord hoort bij de vorige."""
    routes, bezig, gelezen = ZetOpRoutes(entities=entiteiten()), threading.Event(), []

    def houd_vast(antwoord):
        bezig.set()
        assert wacht.wait(10)
        return antwoord

    def lees(*_args):
        gelezen.append(1)
        return houd_vast({}) if waar == "leesbaar" else {}

    monkeypatch.setattr(projects_tab, "leesbaar", lees)
    if waar == "login":
        login = routes.login
        routes.login = lambda: houd_vast(login)
    o = Opzet(routes)
    if waar == "hoofdwachtwoord":  # het venster draait een eigen lus: het project kan intussen dichtgaan

        def vraag(_login, _database_id):
            o.tab.project_gesloten()
            return "cfg0001"

        monkeypatch.setattr(projects_tab.layers, "ensure_db_authcfg", vraag)
    else:
        pomp(bezig.is_set)
        assert not o.tab.bezig and toont_catalogus_zonder_leesrecht(o)  # de vergelijking staat er meteen
        o.tab.project_gesloten()
    wacht.set()
    wacht_tot_klaar(o)
    assert toont_datums(o) and o.meldingen == []
    assert len(gelezen) == (1 if waar == "leesbaar" else 0)


def test_tabblad_dicht_tijdens_het_hoofdwachtwoord(offline_open, monkeypatch, logboek):
    o = Opzet(ZetOpRoutes(entities=entiteiten()))
    gevraagd_om = []

    def vraag(_login, _database_id):
        gevraagd_om.append(1)
        o.tab.sluit()
        return "cfg0001"

    monkeypatch.setattr(projects_tab.layers, "ensure_db_authcfg", vraag)
    monkeypatch.setattr(projects_tab, "leesbaar", lambda *_args: pytest.fail("leest na het sluiten"))
    pomp(lambda: gevraagd_om and not o.tab._beheer.taken)
    assert logboek == [] and o.meldingen == []
