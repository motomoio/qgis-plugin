# SPDX-License-Identifier: GPL-2.0-or-later
"""Van de klik op "Maak offline map…" tot de map op schijf, tegen een echte PostGIS met TLS (motomoio/core#4838).

Alles vanaf de klik is echt: de login en de service van de plugin, de leesrechten, de kopietaak en het offline project.
Nagemaakt zijn alleen de dienst van motomo (die wel de echte databaselogin geeft), het kiezen van een map en het openen
van het resultaat in QGIS (`_open_project` van de plugin; zie test_offline_ui.py).

Draait met dezelfde database als test_herverbinden.py (CI-job `herverbinden`, `scripts/ci/postgis-tls.sh`); zonder
die omgeving wordt de module overgeslagen.
"""

import os
import threading

import pytest
from fakes import json_response
from qgis.core import QgsApplication, QgsProject, QgsVectorLayer
from qgis.PyQt.QtWidgets import QFileDialog
from test_herverbinden import BEHEER, HOST, WACHTWOORD, qgz_voor
from test_offline_project import projectbestand, stand
from test_ongeldige_laag import (
    beheer,
    db,  # noqa: F401 - fixture
    maak_drones,
)
from test_projects_tab import (
    ENTITEITEN,
    PID,
    pomp,
    tabs_sluiten,  # noqa: F401 - autouse: de tabs na elke test sluiten
)
from test_projects_tab import stand as levering
from test_zet_op import LOGIN, ZetOpOpzet, ZetOpRoutes, qgz_antwoord, zet_op

from motomo.core import layers
from motomo.core.offline_inventaris import REDEN_GEEN_LEESRECHT
from motomo.tasks.offline_kopie import MOTOMO_KOPIE
from motomo.ui import offline_venster as ov

pytestmark = [
    pytest.mark.skipif(not (HOST and WACHTWOORD and BEHEER), reason="geen PostGIS (scripts/ci/postgis-tls.sh)"),
    pytest.mark.echte_lagen,
]

NAAM = "Proefproject"
BIJGEWERKT = "2026-12-10T08:00:00.000Z"
DB_LOGIN = {**LOGIN, "username": "meting", "password": WACHTWOORD, "host": HOST, "database": "klant"}
PERCEEL = {**ENTITEITEN[1], "table": "perceel", "state": levering(updatedAt=BIJGEWERKT, rows=1)}
AANTALLEN = {"Perceel": 1, "Meetpunt": 2, "Eigendom": 2, "Vlakken": 2, "Eén vlak": 1, "Hulplijnen": 2}


def voeg_toe(naam, tabel, kolom, soort, filter_="", sleutel="id"):
    """Nog een laag van motomo, op dezelfde verbinding als de lagen van "Zet op in QGIS"."""
    qgis_project = QgsProject.instance()
    (perceel,) = qgis_project.mapLayersByName("Perceel")
    verbinding = perceel.source().split(" key=")[0]
    bron = f"{verbinding} key='{sleutel}' srid=4326 type={soort} table=\"motomo_data\".\"{tabel}\" ({kolom})"
    laag = QgsVectorLayer(bron, naam, "postgres")
    assert laag.isValid() and laag.setSubsetString(filter_)
    laag.setCustomProperty(layers.PROJECT_PROPERTY, PID)
    laag.setCustomProperty(layers.KEY_PROPERTY, f"{tabel}|{kolom}|{soort}")
    laag.setCustomProperty(layers.ENTITY_PROPERTY, tabel)
    qgis_project.addMapLayer(laag)


@pytest.fixture
def o(db, spion):  # noqa: F811
    """Een project met de lagen van "Zet op in QGIS", en lagen op een tabel met gemengde geometrie."""
    vragen = len(spion.vragen)
    routes = ZetOpRoutes(
        qgz=qgz_antwoord(qgz_voor(HOST)),
        login=json_response(200, DB_LOGIN),
        entities=json_response(200, [PERCEEL]),
    )
    o = ZetOpOpzet(routes)
    o.laad()
    zet_op(o)
    assert o.meldingen == []
    voeg_toe("Vlakken", "gemengd", "geometrie", "CurvePolygon")
    voeg_toe("Eén vlak", "gemengd", "geometrie", "Polygon", "\"id\" = 'vlak'")
    voeg_toe("Hulplijnen", "gemengd", "hulplijn", "LineString")
    QgsProject.instance().setTitle(NAAM)
    o.succes.clear()
    yield o
    authcfg = authcfg_van("Perceel")
    if authcfg in QgsApplication.authManager().configIds():
        QgsApplication.authManager().removeAuthenticationConfig(authcfg)
    assert len(spion.vragen) == vragen  # QGIS vroeg nergens om een login


def authcfg_van(naam):
    (laag,) = QgsProject.instance().mapLayersByName(naam)
    return laag.dataProvider().uri().authConfigId()


def open_overzicht(o):
    pomp(lambda: o.tab.offline.isEnabled())
    o.tab.offline.click()
    pomp(lambda: o.tab.offline_stand != "voorbereiden", 30)
    assert o.meldingen == [] and o.tab.offline_stand == "kiezen"
    return o.tab.offline_venster


def bevestig(venster, monkeypatch, map_):
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_args: str(map_))
    venster.kies_map.click()
    assert venster.gekozen_map() == str(map_)
    venster.maken.click()


def wacht_op_het_einde(o):
    pomp(lambda: o.tab.offline_stand == "rust" and not o.tab._beheer.taken, 60)


def assert_ongewijzigd(voor):
    na = stand(QgsProject.instance())
    for onderdeel, waarde in voor.items():
        assert na[onderdeel] == waarde, onderdeel


def aantal(laag):
    return sum(1 for _ in laag.getFeatures())


@pytest.mark.parametrize("opgeslagen", [True, False])
def test_van_knop_tot_map(o, tmp_path, monkeypatch, opgeslagen):
    project = QgsProject.instance()
    kopie = tmp_path / "kopie"
    kopie.mkdir()
    maak_drones()
    voeg_toe("Drones", "drone", "geometry", "Point", sleutel="identificatie")
    beheer("REVOKE SELECT ON motomo_data.drone FROM meting")  # de laag staat er, maar de login mag hem niet meer lezen
    if opgeslagen:
        assert project.write(str(tmp_path / "open.qgz"))
    assert project.isDirty() is not opgeslagen and bool(project.fileName()) is opgeslagen
    online = {i: aantal(laag) for i, laag in project.mapLayers().items() if laag.name() != "Drones"}
    assert {project.mapLayer(i).name(): n for i, n in online.items()} == AANTALLEN
    voor = stand(project)
    assert all(bron for bron, _provider in voor["bronnen"].values())
    geopend = []
    o.tab._open_project = geopend.append

    venster = open_overzicht(o)
    assert_ongewijzigd(voor)
    bevestig(venster, monkeypatch, kopie)
    wacht_op_het_einde(o)

    assert o.meldingen == []
    map_ = kopie / f"{NAAM} offline"
    qgz, gpkg = map_ / f"{NAAM}.qgz", map_ / f"{NAAM}.gpkg"
    assert os.listdir(kopie) == [map_.name]
    assert sorted(os.listdir(map_)) == sorted([qgz.name, gpkg.name])
    (melding,) = o.succes
    assert str(map_) in melding and "gemengd.details" in melding and "Drones" in melding
    assert f"Drones: {REDEN_GEEN_LEESRECHT}" in o.tab.offline_vraag.text()
    assert_ongewijzigd(voor)
    o.tab.offline_vraag.openen.click()
    pomp(lambda: geopend == [str(qgz)])
    assert_ongewijzigd(voor)

    # De map kan naar een ander gaan: er staat niets van de verbinding in.
    inhoud = projectbestand(qgz).toString()
    assert not [tekst for tekst in (WACHTWOORD, "authcfg=", "service=") if tekst in inhoud]
    assert WACHTWOORD.encode() not in gpkg.read_bytes()

    # Een andere computer: geen login en geen service van motomo.
    assert QgsApplication.authManager().removeAuthenticationConfig(authcfg_van("Perceel"))
    monkeypatch.delenv("PGSYSCONFDIR", raising=False)
    monkeypatch.delenv("PGSERVICEFILE", raising=False)
    offline = QgsProject()
    try:
        assert offline.read(str(qgz))
        assert all(laag.isValid() for laag in offline.mapLayers().values())
        van_motomo = {
            i: laag for i, laag in offline.mapLayers().items() if laag.customProperty(layers.PROJECT_PROPERTY)
        }
        assert {i: aantal(laag) for i, laag in van_motomo.items()} == online
        assert all(laag.providerType() == "ogr" and laag.readOnly() for laag in van_motomo.values())
        (over,) = [laag for laag in offline.mapLayers().values() if f"layername={MOTOMO_KOPIE}" in laag.source()]
        assert {r["bron_bijgewerkt"] for r in over.getFeatures() if r["brontabel"] == "perceel"} == {BIJGEWERKT}
    finally:
        offline.clear()


def test_annuleren_via_de_knop(o, tmp_path, monkeypatch):
    kopie = tmp_path / "kopie"
    kopie.mkdir()
    voor = stand(QgsProject.instance())
    venster = open_overzicht(o)
    entiteiten, vragen = o.routes.antwoorden["/entities"], []
    geschreven, poort = threading.Event(), threading.Event()

    def antwoord():
        """De taak vraagt de tijden aan het begin en na elke tabel: de tweede keer staat de eerste in het bestand."""
        vragen.append(1)
        if len(vragen) == 2:
            geschreven.set()
            poort.wait(30)
        return entiteiten

    o.routes.antwoorden["/entities"] = antwoord
    try:
        bevestig(venster, monkeypatch, kopie)
        pomp(geschreven.is_set, 30)
        pomp(lambda: o.tab.offline_regel.text().startswith("Tabel 1 van "))
        assert os.listdir(kopie / f"{NAAM} offline") == [f"{NAAM}.gpkg.part"]
        o.tab.offline_annuleren.click()
        assert o.tab.offline_regel.text() == ov.WORDT_GEANNULEERD
    finally:
        poort.set()
    wacht_op_het_einde(o)

    assert os.listdir(kopie) == []
    assert o.meldingen == o.succes == [] and o.tab.offline_vraag is None
    assert o.tab.offline.isEnabled()
    assert_ongewijzigd(voor)
