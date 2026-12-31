# SPDX-License-Identifier: GPL-2.0-or-later
from pathlib import Path

from qgis.PyQt.QtWidgets import QDockWidget, QTabWidget

from motomo import classFactory

METADATA = Path(__file__).parents[2] / "motomo" / "metadata.txt"


def find_dock(iface):
    return iface.mainWindow().findChild(QDockWidget, "MotomoDock")


def test_classfactory_geeft_plugin(iface):
    plugin = classFactory(iface)
    assert hasattr(plugin, "initGui")
    assert hasattr(plugin, "unload")


def test_initgui_maakt_dock_met_het_register_mijn_projecten_en_stijlen(iface):
    plugin = classFactory(iface)
    plugin.initGui()
    dock = find_dock(iface)
    assert dock is not None
    assert isinstance(dock.tabs, QTabWidget)
    assert dock.tabs.count() == 3
    assert dock.tabs.tabText(0) == "Register"
    assert dock.tabs.tabText(1) == "Mijn projecten"
    assert dock.tabs.tabText(2) == "Stijlen"
    plugin.unload()


def test_unload_haalt_dock_weg(iface):
    plugin = classFactory(iface)
    plugin.initGui()
    plugin.unload()
    assert find_dock(iface) is None


def test_metadata_bevat_vaste_waarden():
    regels = METADATA.read_text(encoding="utf-8").splitlines()
    for verwacht in ("qgisMinimumVersion=3.44", "experimental=True", "license=GPL-2.0-or-later"):
        assert verwacht in regels


def test_dock_heeft_de_statusregel_onderin_onder_de_tabs(iface):
    plugin = classFactory(iface)
    plugin.initGui()
    dock = find_dock(iface)
    kolom = dock.widget().layout()
    assert kolom.itemAt(0).widget() is dock.tabs
    assert kolom.itemAt(kolom.count() - 1).widget() is dock.login
    assert dock.login.status.text() == "Niet ingelogd"
    plugin.unload()


def test_unload_sluit_de_taken_en_het_sluiten_van_het_dock_annuleert_ze(iface):
    from qgis.PyQt.QtGui import QCloseEvent

    plugin = classFactory(iface)
    plugin.initGui()
    dock = find_dock(iface)
    register, stijlen = dock.register, dock.stijlen
    register._volgnummer = 5
    dock.closeEvent(QCloseEvent())
    assert register._volgnummer == 6  # geannuleerd: een lopende aanvraag is ingehaald
    plugin.unload()
    assert register._beheer.gesloten and stijlen._beheer.gesloten


def test_initgui_zet_de_tls_wortels_voor_de_eerste_verbinding(iface, monkeypatch):
    import motomo.plugin

    aanroepen = []
    monkeypatch.setattr(motomo.plugin, "ensure_tls_roots", lambda: aanroepen.append("tls"))
    plugin = classFactory(iface)
    plugin.initGui()
    assert aanroepen == ["tls"]
    plugin.unload()


def test_de_plugin_houdt_weggehaalde_motomo_lagen_bij_tot_unload(iface):
    from qgis.core import QgsProject, QgsVectorLayer

    from motomo.core import layers

    project = QgsProject.instance()
    project.clear()

    def motomo_laag(sleutel):
        laag = QgsVectorLayer("Point?crs=EPSG:4326", sleutel, "memory")
        laag.setCustomProperty(layers.PROJECT_PROPERTY, "p1")
        laag.setCustomProperty(layers.KEY_PROPERTY, sleutel)
        project.addMapLayer(laag)
        return laag

    plugin = classFactory(iface)
    plugin.initGui()
    project.removeMapLayer(motomo_laag("a||").id())
    assert layers.removed_keys(project, "p1") == ["a||"]
    plugin.unload()
    project.removeMapLayer(motomo_laag("b||").id())
    assert layers.removed_keys(project, "p1") == ["a||"]
    project.clear()


def test_een_project_openen_laat_mijn_projecten_naar_nieuwe_lagen_kijken(iface, monkeypatch, tmp_path):
    from qgis.core import QgsProject

    from motomo.ui.projects_tab import ProjectsTab

    geopend = []
    monkeypatch.setattr(ProjectsTab, "project_geopend", lambda self: geopend.append(self))
    pad = tmp_path / "leeg.qgz"
    QgsProject.instance().clear()
    assert QgsProject.instance().write(str(pad))
    plugin = classFactory(iface)
    plugin.initGui()
    assert QgsProject.instance().read(str(pad))
    assert len(geopend) == 1
    plugin.unload()
    assert QgsProject.instance().read(str(pad))
    assert len(geopend) == 1
    QgsProject.instance().clear()


def test_een_project_openen_en_sluiten_komt_bij_mijn_projecten_tot_unload(iface, monkeypatch, tmp_path):
    from qgis.core import QgsProject

    from motomo.ui.projects_tab import ProjectsTab

    gezien = []
    monkeypatch.setattr(ProjectsTab, "project_geopend", lambda self: gezien.append("geopend"))
    monkeypatch.setattr(ProjectsTab, "project_gesloten", lambda self: gezien.append("gesloten"), raising=False)
    project, pad = QgsProject.instance(), tmp_path / "leeg.qgz"
    project.clear()
    assert project.write(str(pad))
    plugin = classFactory(iface)
    plugin.initGui()
    assert project.read(str(pad))
    assert gezien.count("geopend") == 1 and gezien[-1] == "geopend"  # sluiten van het vorige komt eerst
    gezien.clear()
    project.clear()
    assert set(gezien) == {"gesloten"}  # QGIS mag het signaal vaker geven
    gezien.clear()
    plugin.unload()
    assert project.read(str(pad))
    project.clear()
    assert gezien == []


def test_mijn_projecten_krijgt_de_brug_tussen_lagenboom_en_kaart_van_qgis(iface):
    iface.brug = object()
    plugin = classFactory(iface)
    plugin.initGui()
    try:
        assert plugin.dock.projecten._kaartbrug() is iface.brug
    finally:
        plugin.unload()


def test_het_tabblad_stijlen_krijgt_de_geselecteerde_lagen_van_de_lagenboom_van_qgis(iface):
    class Lagenboom:
        def selectedLayers(self):
            return ["laag"]

    iface.layerTreeView = lambda: Lagenboom()
    plugin = classFactory(iface)
    plugin.initGui()
    try:
        assert plugin.dock.stijlen._geselecteerde_lagen() == ["laag"]
    finally:
        plugin.unload()
