# SPDX-License-Identifier: GPL-2.0-or-later
"""Een echte offline map openen en `motomo_kopie` teruglezen (motomoio/core#4839).

De map komt uit de kopietaak en `schrijf_offline_project`, tegen een echte PostGIS met TLS; daar wordt ook nagegaan
of de login de tabellen nog mag lezen. Draait met dezelfde database
als test_herverbinden.py (CI-job `herverbinden`, `scripts/ci/postgis-tls.sh`); zonder die omgeving wordt de module
overgeslagen.
"""

import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fakes import FakeTokens, json_response
from osgeo import gdal, ogr
from qgis.core import QgsApplication, QgsProject, QgsVectorLayer
from test_herverbinden import (
    BEHEER,
    HOST,
    PID,
    WACHTWOORD,
    opgezet,  # noqa: F401 - fixture, voor `opzet`
)
from test_offline_project import FILTER, NIEUWE_NAAM, opzet  # noqa: F401 - fixture
from test_ongeldige_laag import beheer
from test_projects_tab import (
    ENTITEITEN,
    FakeSession,
    pomp,
    stand,
    tabs_sluiten,  # noqa: F401 - autouse: de tabs na elke test sluiten
)
from test_projects_tab import Opzet as TabOpzet
from test_projects_tab import project as catalogusproject
from test_zet_op import LOGIN, ZetOpRoutes

from motomo import classFactory
from motomo import plugin as plugin_module
from motomo.api.client import ApiClient
from motomo.auth.oauth import Session
from motomo.core import layers, offline_lezen
from motomo.core.offline_lezen import (
    herlaad,
    is_offline,
    kandidaten,
    lees_kopie,
    offline_lagen,
    offline_projecten,
)
from motomo.core.offline_project import LAAG_OVER
from motomo.core.offline_stand import ACTUEEL, NIET_BESCHIKBAAR, VEROUDERD, tijd_tekst
from motomo.tasks.offline_kopie import MOTOMO_KOPIE, _gdal_stil
from motomo.ui import projects_tab
from motomo.ui.offline_paneel import NIET_VERGELEKEN, VERGELEKEN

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


def laag_op(project, naam):
    (laag,) = project.mapLayersByName(naam)
    return laag


def test_kandidaten_van_een_echte_map(geopend):
    project = QgsProject.instance()

    uit = kandidaten(project)

    lagen = offline_lagen(project)
    assert [(k.laag_id, k.naam, k.kopie) for k in uit] == [(laag.laag_id, laag.naam, laag.kopie) for laag in lagen]
    assert all(k.kopie is not None for k in uit)
    assert {k.gpkg for k in uit} == {os.path.normcase(os.path.abspath(geopend.paden.gpkg))}
    assert {k.naam: k.filter for k in uit}["Eén vlak"] == FILTER


def test_kandidaten(geopend):
    """Project-id, sleutel, filter en bewerking komen van de laag zelf; het pad is voor elke laag dezelfde tekst."""
    project = QgsProject.instance()
    vlakken, lijnen, een_vlak = (laag_op(project, naam) for naam in ("Vlakken", "Lijnen", "Eén vlak"))
    map_, bestand = os.path.split(geopend.paden.gpkg)
    omweg = os.path.join(map_, ".", bestand)
    lijnen.setDataSource(lijnen.source().replace(lijnen.source().split("|")[0], omweg), "Lijnen", "ogr")
    assert lijnen.isValid() and lijnen.source().startswith(omweg)
    een_vlak.removeCustomProperty(layers.KEY_PROPERTY)
    laag_op(project, NIEUWE_NAAM).removeCustomProperty(layers.PROJECT_PROPERTY)
    vlakken.setReadOnly(False)
    assert vlakken.startEditing()

    uit = {k.naam: k for k in kandidaten(project)}

    assert vlakken.rollBack()
    assert NIEUWE_NAAM not in uit
    assert {naam: (uit[naam].project_id, uit[naam].sleutel) for naam in ("Vlakken", "Lijnen", "Eén vlak")} == {
        "Vlakken": (PID, "gemengd|geometrie|CurvePolygon"),
        "Lijnen": (PID, "gemengd|geometrie|MultiCurve"),
        "Eén vlak": (PID, ""),
    }
    assert (uit["Vlakken"].filter, uit["Eén vlak"].filter) == ("", FILTER)
    assert {naam for naam, k in uit.items() if k.in_bewerking} == {"Vlakken"}
    assert {k.gpkg for k in uit.values()} == {os.path.normcase(os.path.abspath(geopend.paden.gpkg))}


def voeg_toe(gpkg):
    """Terwijl QGIS het bestand open heeft: een vlak en een lijn erbij in `gemengd`, een rij in `motomo_kopie`."""
    with _gdal_stil():
        bestand = gdal.OpenEx(gpkg, gdal.OF_VECTOR | gdal.OF_UPDATE)
        tabel = bestand.GetLayerByName("gemengd")
        for wkt in ("POLYGON((5.1 52.1, 5.102 52.1, 5.102 52.1002, 5.1 52.1))", "LINESTRING(5.1 52.1, 5.102 52.1)"):
            rij = ogr.Feature(tabel.GetLayerDefn())
            rij["id"] = "vlak"
            rij.SetGeometry(ogr.CreateGeometryFromWkt(wkt))
            assert tabel.CreateFeature(rij) == 0
        kopie = bestand.GetLayerByName(MOTOMO_KOPIE)
        assert kopie.CreateFeature(ogr.Feature(kopie.GetLayerDefn())) == 0
        tabel = kopie = rij = bestand = None


def lagen_met_eigen_lagen(project, gpkg):
    """Naast de motomo-lagen: een eigen laag op `gemengd` en een op `motomo_kopie`, zonder eigenschappen."""
    for naam, tabel in (("Zelf", "gemengd"), ("Kopie", MOTOMO_KOPIE)):
        laag = QgsVectorLayer(f"{gpkg}|layername={tabel}", naam, "ogr")
        assert laag.isValid()
        project.addMapLayer(laag)
    return ("Vlakken", "Lijnen", "Eén vlak", "Zelf", "Kopie")


def toestand(project):
    """Wat herladen niet mag veranderen."""
    return (
        [knoop.layerId() for knoop in project.layerTreeRoot().findLayers()],
        {
            laag.id(): (laag.name(), laag.subsetString(), laag.readOnly(), laag.source(), laag.renderer().dump())
            for laag in project.mapLayers().values()
            if laag.isSpatial()
        },
    )


@pytest.mark.parametrize("gewijzigd", [True, False])
def test_herlaad_toont_de_nieuwe_inhoud(geopend, gewijzigd):
    project, gpkg = QgsProject.instance(), geopend.paden.gpkg
    namen = lagen_met_eigen_lagen(project, gpkg)
    aantallen = {naam: laag_op(project, naam).featureCount() for naam in namen}
    project.setDirty(gewijzigd)
    voor = toestand(project)
    voeg_toe(gpkg)
    assert {naam: laag_op(project, naam).featureCount() for naam in namen} == aantallen
    map_, bestand = os.path.split(gpkg)

    herlaad(project, os.path.join(map_, ".", bestand), "gemengd")

    erbij = {"Vlakken": 1, "Lijnen": 1, "Eén vlak": 1, "Zelf": 2, "Kopie": 1}
    assert {naam: laag_op(project, naam).featureCount() for naam in namen} == {
        naam: aantallen[naam] + erbij[naam] for naam in namen
    }
    assert toestand(project) == voor
    assert project.isDirty() is gewijzigd


def test_herlaad_zonder_zo_n_laag_doet_niets(geopend):
    project, gpkg = QgsProject.instance(), geopend.paden.gpkg
    namen = lagen_met_eigen_lagen(project, gpkg)
    aantallen = {naam: laag_op(project, naam).featureCount() for naam in namen}
    project.setDirty(False)
    voor = toestand(project)
    voeg_toe(gpkg)

    herlaad(project, gpkg + ".weg", "gemengd")
    assert {naam: laag_op(project, naam).featureCount() for naam in namen} == aantallen
    herlaad(project, gpkg, "bestaat_niet")

    # Een onbekende tabel herlaadt alleen de lagen op `motomo_kopie`; die op `gemengd` houden hun oude aantal.
    na = {naam: laag_op(project, naam).featureCount() for naam in namen}
    assert na == aantallen | {"Kopie": aantallen["Kopie"] + 1}
    assert toestand(project) == voor
    assert project.isDirty() is False


def datum_per_laag(project):
    """Wat het paneel per laag toont zonder vergelijking. Elke tabel heeft haar eigen tijd van kopiëren."""
    return {laag.naam: f"gekopieerd op {tijd_tekst(laag.kopie.gekopieerd_op)}" for laag in offline_lagen(project)}


@pytest.mark.parametrize("gewijzigd", [True, False])
def test_paneel_van_een_echte_map(geopend, gewijzigd):
    """Uitgelogd: per motomo-laag de datum uit `motomo_kopie`, en het project is er niet door gewijzigd."""
    project = QgsProject.instance()
    project.setDirty(gewijzigd)

    o = TabOpzet(ingelogd=False)
    o.ouder.show()
    o.tab.project_geopend()

    boom = o.tab.kopie_paneel.boom
    rijen = [(boom.topLevelItem(i).text(0), boom.topLevelItem(i).text(1)) for i in range(boom.topLevelItemCount())]
    namen = [knoop.name() for knoop in project.layerTreeRoot().findLayers() if knoop.name() != LAAG_OVER]
    datums = datum_per_laag(project)
    assert o.tab.kopie_paneel.isVisible()
    assert len(rijen) > 1 and rijen == [(naam, datums[naam]) for naam in namen]
    assert o.meldingen == [] and o.routes.calls == []
    assert project.isDirty() is gewijzigd


TABELLEN = ("gemengd", "perceel", "perceel__eigendom", "meetpunt")


NIEUWER = "2026-12-30T10:00:00.000Z"


def catalogus(**bijgewerkt):
    """`/entities` met `TABELLEN`; `bijgewerkt` geeft per tabel een andere tijd dan `TOEN`."""
    return json_response(
        200,
        [
            {
                **ENTITEITEN[0],
                "entity": tabel,
                "table": tabel,
                "refresh": "monthly",
                "state": stand(updatedAt=bijgewerkt.get(tabel, TOEN)),
            }
            for tabel in TABELLEN
        ],
    )


@pytest.fixture
def routes():
    """De dienst van motomo met de catalogus van `TABELLEN` en de echte databaselogin."""
    login = {**LOGIN, "username": "meting", "password": WACHTWOORD, "host": HOST, "database": "klant"}
    yield ZetOpRoutes(
        login=json_response(200, login),
        projects=json_response(200, [catalogusproject(id=PID, entiteiten=TABELLEN)]),
        entities=catalogus(),
    )
    manager = QgsApplication.authManager()
    manager.removeAuthenticationConfig(manager.authSetting(layers.AUTHCFG_SETTING + "db1", "", False))


def standen_in(tab):
    boom = tab.kopie_paneel.boom
    return {boom.topLevelItem(i).text(0): boom.topLevelItem(i).text(1) for i in range(boom.topLevelItemCount())}


def wacht_tot_vergeleken(tab):
    pomp(lambda: not tab.bezig and not tab._beheer.taken, 30)
    assert tab.kopie_paneel.regel.text() == VERGELEKEN


def test_ingetrokken_leesrecht(opzet, routes):  # noqa: F811
    opzet.maak(bijgewerkt=lambda: dict.fromkeys(TABELLEN, TOEN))
    project = QgsProject.instance()
    assert project.read(opzet.paden.qgz)
    project.setDirty(False)
    lagen = {knoop.name() for knoop in project.layerTreeRoot().findLayers()}

    def standen(o):
        wacht_tot_vergeleken(o.tab)
        assert o.meldingen == []
        return standen_in(o.tab)

    beheer("REVOKE SELECT ON motomo_data.gemengd FROM meting")
    try:
        o = TabOpzet(routes)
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


@pytest.fixture
def plugin(iface, routes, monkeypatch):
    """De plugin zoals QGIS hem laadt, uitgelogd. Nagemaakt: de dienst (`routes`), de sessie en de berichtenbalk."""
    meldingen, sessie = [], FakeSession()
    balk = SimpleNamespace(
        pushWarning=lambda _titel, tekst: meldingen.append(tekst),
        pushSuccess=lambda _titel, tekst: meldingen.append(tekst),
    )
    iface.messageBar = lambda: balk
    monkeypatch.setattr(plugin_module, "OAuthSession", lambda *_args: sessie)
    monkeypatch.setattr(plugin_module, "ApiClient", lambda *_args: ApiClient(routes, FakeTokens("t")))
    p = classFactory(iface)
    p.initGui()
    yield SimpleNamespace(dock=p.dock, sessie=sessie, meldingen=meldingen)
    p.unload()


def test_echte_map_van_begin_tot_eind(opzet, routes, plugin):  # noqa: F811
    """Een offline map van de kopietaak, geopend in QGIS met de plugin: alles van herkennen tot vergelijken is echt."""
    opzet.maak(bijgewerkt=lambda: dict.fromkeys(TABELLEN, TOEN))
    bestanden = [Path(opzet.paden.qgz), Path(opzet.paden.gpkg)]
    voor = [bestand.read_bytes() for bestand in bestanden]
    project, dock, tab = QgsProject.instance(), plugin.dock, plugin.dock.projecten
    assert tab.kopie_paneel.isHidden() and dock.stijlen.offline.isHidden()  # het online project

    # Uitgelogd: het signaal van QGIS is genoeg.
    assert project.read(opzet.paden.qgz)
    namen = {knoop.name() for knoop in project.layerTreeRoot().findLayers()} - {LAAG_OVER}
    assert {"Vlakken", "Lijnen", NIEUWE_NAAM, "Eigendom"} <= namen == set(datum_per_laag(project))
    assert standen_in(tab) == datum_per_laag(project)
    assert not tab.kopie_paneel.isHidden() and tab.kopie_paneel.regel.text() == NIET_VERGELEKEN
    assert not dock.stijlen.offline.isHidden()
    assert routes.calls == [] and plugin.meldingen == [] and not project.isDirty()

    # Ingelogd: `gemengd` is sinds de kopie bijgewerkt.
    routes.antwoorden["/entities"] = catalogus(gemengd=NIEUWER)
    plugin.sessie.huidig = Session("t", time.time() + 3600, "Gemeente Utrecht", "Mila")
    dock.login.sessie_gewijzigd.emit()
    wacht_tot_vergeleken(tab)
    van_gemengd = {"Vlakken", "Lijnen", "Eén vlak"}
    assert standen_in(tab) == {naam: VEROUDERD if naam in van_gemengd else ACTUEEL for naam in namen}
    assert not tab.zet_op.isEnabled() and tab.zet_op.toolTip() == projects_tab.OFFLINE_TIP
    assert not project.isDirty()

    # De bron is gelijk aan de kopie. Een project met wijzigingen houdt die.
    routes.antwoorden["/entities"] = catalogus()
    project.setDirty(True)
    tab.vernieuwen_knop.click()
    wacht_tot_vergeleken(tab)
    assert standen_in(tab) == dict.fromkeys(namen, ACTUEEL)
    assert project.isDirty()
    assert all(laag.isValid() for laag in project.mapLayers().values())

    project.clear()
    assert tab.kopie_paneel.isHidden() and dock.stijlen.offline.isHidden()
    assert tab.zet_op.isEnabled() and tab.zet_op.toolTip() == ""
    assert plugin.meldingen == []
    assert [bestand.read_bytes() for bestand in bestanden] == voor
    assert sorted(os.listdir(opzet.paden.map)) == sorted(bestand.name for bestand in bestanden)
