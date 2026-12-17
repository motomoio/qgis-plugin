# SPDX-License-Identifier: GPL-2.0-or-later
import os
import sys
from pathlib import Path

import pytest
from qgis.PyQt.QtWidgets import QMainWindow
from qgis.testing import start_app

# De qgis-tests hergebruiken de testdubbels uit tests/unit (FakeTokens, json_response).
sys.path.append(str(Path(__file__).parents[1] / "unit"))

start_app()


@pytest.fixture(autouse=True)
def eigen_pg_map(tmp_path):
    """Elke test een eigen map voor de services van de plugin en geen PGSYSCONFDIR van een vorige test (initGui in
    test_plugin_loads zet hem): anders krijgen lagen een service naar de host uit de testlogin en maakt QGIS echt
    verbinding met die host. Zonder de fixture `monkeypatch`: die zou anders vóór de fixtures van een testmodule
    opgezet worden en pas ná hun opruimen terugzetten (test_store)."""
    from motomo.core import tls

    echt, oud = tls.pg_map, os.environ.pop("PGSYSCONFDIR", None)
    tls.pg_map = lambda: str(tmp_path / "motomo-pg")
    yield
    tls.pg_map = echt
    os.environ.pop("PGSYSCONFDIR", None)
    if oud is not None:
        os.environ["PGSYSCONFDIR"] = oud


class FakeIface:
    """Net genoeg van QgisInterface voor de plugin: een hoofdvenster waar docks aan hangen."""

    def __init__(self):
        self.window = QMainWindow()
        self.brug = None  # de QgsLayerTreeMapCanvasBridge; geen kaart in de meeste tests

    def layerTreeCanvasBridge(self):
        return self.brug

    def mainWindow(self):
        return self.window

    def addDockWidget(self, area, dock):
        self.window.addDockWidget(area, dock)

    def removeDockWidget(self, dock):
        self.window.removeDockWidget(dock)


@pytest.fixture
def iface():
    return FakeIface()
