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


@pytest.fixture(autouse=True)
def lagen_zonder_database(request):
    """De meeste tests hebben geen database: hun lagen zijn ongeldig (host `.example` of `.invalid`) en de controle
    van de database zou mislukken. Ze kijken naar de boom, de stijl, de bron en de meldingen. Daarom telt hier elke
    laag als geldig en controleert Zet op de database niet (`check_database` geeft None, zoals na een onverwachte
    fout). Een test met `@pytest.mark.echte_lagen` krijgt het echte gedrag. Zonder `monkeypatch`, om dezelfde reden als
    `eigen_pg_map`."""
    if request.node.get_closest_marker("echte_lagen"):
        yield
        return
    from motomo.core import layers

    geldig, controle = layers.is_valid, layers.check_database
    layers.is_valid = lambda laag: True
    layers.check_database = lambda qgz, authcfg: None
    yield
    layers.is_valid, layers.check_database = geldig, controle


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
