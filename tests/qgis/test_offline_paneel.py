# SPDX-License-Identifier: GPL-2.0-or-later
"""Het paneel "Offline kopie" in Mijn projecten, zonder sessie (motomoio/core#4839). Zonder database: `offline_lagen` is
hier nagemaakt; het teruglezen van een echte map staat in test_offline_herkennen.py."""

import json

import pytest
from qgis.core import QgsProject, QgsVectorLayer
from qgis.PyQt.QtCore import QCoreApplication
from test_projects_tab import (
    PID,
    Opzet,
    pomp,
    tabs_sluiten,  # noqa: F401 - autouse: de tabs na elke test sluiten
)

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


def offline_laag(laag_id, naam, gekopieerd_op=LAAT, bron_bijgewerkt=BRON):
    return OfflineLaag(laag_id, naam, Kopie(laag_id, "geometrie", gekopieerd_op, bron_bijgewerkt, 3))


PAND, PERCEEL = offline_laag("l1", "Panden"), offline_laag("l2", "Percelen", VROEG, None)


def rijen(paneel):
    return [
        (paneel.boom.topLevelItem(i).text(0), paneel.boom.topLevelItem(i).text(1))
        for i in range(paneel.boom.topLevelItemCount())
    ]


def gekopieerd(tijdstip):
    return f"gekopieerd op {tijd_tekst(tijdstip)}"


@pytest.fixture
def paneel():
    p = op.OfflinePaneel()
    yield p
    p.deleteLater()


@pytest.fixture
def offline_open(monkeypatch):
    """Een offline kopie als het open project, met twee lagen. `offline_lagen` geeft de lagen die er nog in staan."""
    project = QgsProject.instance()
    project.clear()
    lagen = []
    for naam, tijdstip in (("Panden", LAAT), ("Percelen", VROEG)):
        laag = QgsVectorLayer("Point?crs=EPSG:4326", naam, "memory")
        assert project.addMapLayer(laag) is not None
        lagen.append(offline_laag(laag.id(), naam, tijdstip))
    zet_eigenschap()
    monkeypatch.setattr(
        projects_tab, "offline_lagen", lambda project: tuple(la for la in lagen if project.mapLayer(la.laag_id))
    )
    yield lagen
    project.clear()


def zet_eigenschap():
    waarde = json.dumps({"projecten": [{"id": PID, "naam": "Utrecht"}]})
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
    assert rijen(paneel) == [("Panden", gekopieerd(LAAT)), ("Percelen", gekopieerd(VROEG))]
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
    assert not o.tab.kopie_paneel.isHidden() and len(rijen(o.tab.kopie_paneel)) == 2


def test_een_laag_weghalen_werkt_de_rijen_bij_ook_uitgelogd(offline_open):
    o = Opzet(ingelogd=False)
    QgsProject.instance().removeMapLayer(offline_open[0].laag_id)
    assert o.tab._lagen_timer.isActive()
    pomp(lambda: len(rijen(o.tab.kopie_paneel)) == 1)
    assert rijen(o.tab.kopie_paneel) == [("Percelen", gekopieerd(VROEG))]
    assert o.routes.calls == [] and o.meldingen == []


def test_met_sessie_staat_het_paneel_boven_de_boom(offline_open):
    o = Opzet()
    o.laad()
    assert not o.tab.kopie_paneel.isHidden() and not o.tab.boom.isHidden()
    QgsProject.instance().removeMapLayer(offline_open[0].laag_id)
    pomp(lambda: len(rijen(o.tab.kopie_paneel)) == 1)
