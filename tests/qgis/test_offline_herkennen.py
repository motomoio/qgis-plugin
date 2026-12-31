# SPDX-License-Identifier: GPL-2.0-or-later
"""Een echte offline map openen en `motomo_kopie` teruglezen (motomoio/core#4839).

De map komt uit de kopietaak en `schrijf_offline_project`, tegen een echte PostGIS met TLS; daar wordt ook nagegaan
of de login de tabellen nog mag lezen. Draait met dezelfde database
als test_herverbinden.py (CI-job `herverbinden`, `scripts/ci/postgis-tls.sh`); zonder die omgeving wordt de module
overgeslagen.
"""

import os

import pytest
from fakes import json_response
from osgeo import gdal
from qgis.core import QgsApplication, QgsProject
from test_herverbinden import (
    BEHEER,
    HOST,
    PID,
    WACHTWOORD,
    opgezet,  # noqa: F401 - fixture, voor `opzet`
)
from test_offline_project import NIEUWE_NAAM, opzet  # noqa: F401 - fixture
from test_ongeldige_laag import beheer
from test_projects_tab import (
    ENTITEITEN,
    pomp,
    stand,
    tabs_sluiten,  # noqa: F401 - autouse: de tabs na elke test sluiten
)
from test_projects_tab import Opzet as TabOpzet
from test_projects_tab import project as catalogusproject
from test_zet_op import LOGIN, ZetOpRoutes

from motomo.core import layers, offline_lezen
from motomo.core.offline_lezen import is_offline, lees_kopie, offline_lagen, offline_projecten
from motomo.core.offline_project import LAAG_OVER
from motomo.core.offline_stand import ACTUEEL, NIET_BESCHIKBAAR, tijd_tekst
from motomo.tasks.offline_kopie import MOTOMO_KOPIE, _gdal_stil
from motomo.ui.offline_paneel import VERGELEKEN

pytestmark = [
    pytest.mark.skipif(not (HOST and WACHTWOORD and BEHEER), reason="geen PostGIS (scripts/ci/postgis-tls.sh)"),
    pytest.mark.echte_lagen,
]

TOEN = "2026-12-29T10:00:00.000Z"


@pytest.fixture
def geopend(opzet):  # noqa: F811
    """De offline map van `opzet`, geopend als het open project. Geeft `opzet`."""
    assert opzet.maak(bijgewerkt=lambda: {"gemengd": TOEN}) == ()
    assert QgsProject.instance().read(opzet.paden.qgz)
    return opzet


def bewerk(gpkg, doe):
    """Wijzigt het GeoPackage met GDAL terwijl QGIS het niet open heeft."""
    QgsProject.instance().clear()
    with _gdal_stil():  # een fout van GDAL laat de test falen
        bestand = gdal.OpenEx(gpkg, gdal.OF_VECTOR | gdal.OF_UPDATE)
        doe(bestand)
        bestand = None


def test_lagen_van_een_echte_offline_map(opzet):  # noqa: F811
    opzet.laag("Hulplijnen", "gemengd", "hulplijn", "LineString")
    boom = [(knoop.layerId(), knoop.name()) for knoop in opzet.project.layerTreeRoot().findLayers()]
    assert boom != sorted(boom)  # de volgorde van de boom is niet toevallig die op id
    opzet.maak(bijgewerkt=lambda: {"gemengd": TOEN})
    project = QgsProject.instance()
    assert project.read(opzet.paden.qgz)

    assert is_offline(project)
    assert offline_projecten(project) == ((layers.project_ids_in(project).pop(), "Herverbinden"),)
    assert len(project.mapLayersByName(LAAG_OVER)) == 1
    lagen = offline_lagen(project)
    assert [(laag.laag_id, laag.naam) for laag in lagen] == boom  # dus zonder LAAG_OVER

    kopie = {laag.naam: laag.kopie for laag in lagen}
    vlakken = kopie["Vlakken"]
    assert (vlakken.brontabel, vlakken.geometriekolom) == ("gemengd", "geometrie")
    assert (vlakken.rijen, vlakken.bron_bijgewerkt) == (4, TOEN)
    assert vlakken.gekopieerd_op.endswith("Z")
    assert kopie["Lijnen"] == kopie["Eén vlak"] == vlakken
    hulplijnen = kopie["Hulplijnen"]
    assert (hulplijnen.brontabel, hulplijnen.geometriekolom, hulplijnen.rijen) == ("gemengd", "hulplijn", 4)
    eigendom = kopie["Eigendom"]
    assert (eigendom.brontabel, eigendom.geometriekolom, eigendom.rijen) == ("perceel__eigendom", "", 2)
    assert eigendom.bron_bijgewerkt is None


def test_elk_bestand_wordt_een_keer_gelezen(geopend, monkeypatch):
    gelezen = []

    def tel(gpkg):
        gelezen.append(os.path.realpath(gpkg))
        return lees_kopie(gpkg)

    monkeypatch.setattr(offline_lezen, "lees_kopie", tel)
    assert len(offline_lagen(QgsProject.instance())) > 1
    assert gelezen == [os.path.realpath(geopend.paden.gpkg)]


@pytest.mark.parametrize("gewijzigd", [True, False])
def test_lezen_verandert_niets(geopend, gewijzigd):
    project, gpkg = QgsProject.instance(), geopend.paden.gpkg
    project.setDirty(gewijzigd)
    voor = (os.stat(gpkg).st_mtime_ns, sorted(os.listdir(geopend.paden.map)))

    assert all(laag.kopie is not None for laag in offline_lagen(project))

    assert project.isDirty() is gewijzigd
    assert (os.stat(gpkg).st_mtime_ns, sorted(os.listdir(geopend.paden.map))) == voor


def test_geopackage_weg(geopend):
    project = QgsProject.instance()
    voor = [laag.laag_id for laag in offline_lagen(project)]
    project.clear()
    os.rename(geopend.paden.gpkg, geopend.paden.gpkg + ".weg")
    project.read(geopend.paden.qgz)

    lagen = offline_lagen(project)

    assert voor and [laag.laag_id for laag in lagen] == voor
    assert all(laag.kopie is None for laag in lagen)
    assert is_offline(project)
    assert not os.path.exists(geopend.paden.gpkg)


def test_geopackage_zonder_motomo_kopie(geopend):
    gpkg = geopend.paden.gpkg

    def haal_weg(bestand):
        namen = [bestand.GetLayer(i).GetName() for i in range(bestand.GetLayerCount())]
        assert bestand.DeleteLayer(namen.index(MOTOMO_KOPIE)) == 0

    bewerk(gpkg, haal_weg)
    assert lees_kopie(gpkg) is None


def test_motomo_kopie_zonder_een_verwachte_kolom(geopend):
    gpkg = geopend.paden.gpkg

    def haal_kolom_weg(bestand):
        tabel = bestand.GetLayerByName(MOTOMO_KOPIE)
        assert tabel.DeleteField(tabel.GetLayerDefn().GetFieldIndex("bron_bijgewerkt")) == 0
        tabel = None  # noqa: F841 - voor het bestand sluit

    bewerk(gpkg, haal_kolom_weg)
    assert lees_kopie(gpkg) is None


def test_null_in_geometriekolom_telt_als_leeg(geopend):
    gpkg = geopend.paden.gpkg
    voor = lees_kopie(gpkg)
    bewerk(gpkg, lambda b: b.ExecuteSQL(f"UPDATE {MOTOMO_KOPIE} SET geometriekolom = NULL WHERE geometriekolom = ''"))
    assert voor["perceel__eigendom"].geometriekolom == ""
    assert lees_kopie(gpkg) == voor


def test_afgebroken_geopackage(geopend, capfd):
    """Half gekopieerd naar een andere schijf: geen gok uit een half gelezen tabel, en geen melding van GDAL."""
    gpkg = geopend.paden.gpkg
    QgsProject.instance().clear()
    os.truncate(gpkg, os.path.getsize(gpkg) // 2)
    capfd.readouterr()
    assert lees_kopie(gpkg) is None
    assert capfd.readouterr() == ("", "")


def test_het_online_project_is_niet_offline(opzet):  # noqa: F811
    opzet.maak()
    assert not is_offline(opzet.project)
    assert offline_lagen(opzet.project) == ()


@pytest.mark.parametrize("gewijzigd", [True, False])
def test_paneel_van_een_echte_map(geopend, gewijzigd):
    """Uitgelogd: per motomo-laag de datum uit `motomo_kopie`, en het project is er niet door gewijzigd."""
    project, kopie = QgsProject.instance(), lees_kopie(geopend.paden.gpkg)
    project.setDirty(gewijzigd)

    o = TabOpzet(ingelogd=False)
    o.ouder.show()
    o.tab.project_geopend()

    boom = o.tab.kopie_paneel.boom
    rijen = [(boom.topLevelItem(i).text(0), boom.topLevelItem(i).text(1)) for i in range(boom.topLevelItemCount())]
    namen = [knoop.name() for knoop in project.layerTreeRoot().findLayers() if knoop.name() != LAAG_OVER]
    (gekopieerd_op,) = {rij.gekopieerd_op for rij in kopie.values()}
    assert o.tab.kopie_paneel.isVisible()
    assert len(rijen) > 1 and rijen == [(naam, f"gekopieerd op {tijd_tekst(gekopieerd_op)}") for naam in namen]
    assert o.meldingen == [] and o.routes.calls == []
    assert project.isDirty() is gewijzigd


TABELLEN = ("gemengd", "perceel", "perceel__eigendom", "meetpunt")


@pytest.fixture
def ingelogd():
    """Een ingelogd tabblad op de catalogus van `TABELLEN`, met de echte databaselogin en verbinding."""
    login = {**LOGIN, "username": "meting", "password": WACHTWOORD, "host": HOST, "database": "klant"}
    entiteiten = [
        {**ENTITEITEN[0], "entity": tabel, "table": tabel, "refresh": "monthly", "state": stand(updatedAt=TOEN)}
        for tabel in TABELLEN
    ]

    def maak():
        return TabOpzet(
            ZetOpRoutes(
                login=json_response(200, login),
                projects=json_response(200, [catalogusproject(id=PID, entiteiten=TABELLEN)]),
                entities=json_response(200, entiteiten),
            )
        )

    yield maak
    manager = QgsApplication.authManager()
    manager.removeAuthenticationConfig(manager.authSetting(layers.AUTHCFG_SETTING + "db1", "", False))


def test_ingetrokken_leesrecht(opzet, ingelogd):  # noqa: F811
    opzet.maak(bijgewerkt=lambda: dict.fromkeys(TABELLEN, TOEN))
    project = QgsProject.instance()
    assert project.read(opzet.paden.qgz)
    project.setDirty(False)
    lagen = {knoop.name() for knoop in project.layerTreeRoot().findLayers()}

    def standen(o):
        pomp(lambda: not o.tab.bezig and not o.tab._beheer.taken, 30)
        boom = o.tab.kopie_paneel.boom
        assert o.tab.kopie_paneel.regel.text() == VERGELEKEN and o.meldingen == []
        return {boom.topLevelItem(i).text(0): boom.topLevelItem(i).text(1) for i in range(boom.topLevelItemCount())}

    beheer("REVOKE SELECT ON motomo_data.gemengd FROM meting")
    try:
        o = ingelogd()
        nu = standen(o)
    finally:
        beheer("GRANT SELECT ON motomo_data.gemengd TO meting")
    assert set(nu) == lagen - {LAAG_OVER}
    van_gemengd = {"Vlakken", "Lijnen", "Eén vlak"}
    assert NIEUWE_NAAM in nu
    assert nu == {naam: NIET_BESCHIKBAAR if naam in van_gemengd else ACTUEEL for naam in nu}
    # De kopie zelf blijft staan en werkt.
    assert {knoop.name() for knoop in project.layerTreeRoot().findLayers()} == lagen
    assert all(laag.isValid() for laag in project.mapLayers().values())
    assert not project.isDirty()

    o.tab.vernieuwen()  # het recht is terug
    assert standen(o) == dict.fromkeys(nu, ACTUEEL)
