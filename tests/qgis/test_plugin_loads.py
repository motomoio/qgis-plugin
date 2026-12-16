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


def test_initgui_maakt_dock_met_het_register_en_mijn_projecten(iface):
    plugin = classFactory(iface)
    plugin.initGui()
    dock = find_dock(iface)
    assert dock is not None
    assert isinstance(dock.tabs, QTabWidget)
    assert dock.tabs.count() == 2
    assert dock.tabs.tabText(0) == "Register"
    assert dock.tabs.tabText(1) == "Mijn projecten"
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
    register = dock.register
    register._volgnummer = 5
    dock.closeEvent(QCloseEvent())
    assert register._volgnummer == 6  # geannuleerd: een lopende aanvraag is ingehaald
    plugin.unload()
    assert register._beheer.gesloten
