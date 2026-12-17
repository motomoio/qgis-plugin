# SPDX-License-Identifier: GPL-2.0-or-later
import sys
from pathlib import Path

import pytest
from qgis.PyQt.QtWidgets import QMainWindow
from qgis.testing import start_app

# De qgis-tests hergebruiken de testdubbels uit tests/unit (FakeTokens, json_response).
sys.path.append(str(Path(__file__).parents[1] / "unit"))

start_app()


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
