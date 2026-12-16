# SPDX-License-Identifier: GPL-2.0-or-later
import pytest
from qgis.PyQt.QtWidgets import QMainWindow
from qgis.testing import start_app

start_app()


class FakeIface:
    """Net genoeg van QgisInterface voor de plugin: een hoofdvenster waar docks aan hangen."""

    def __init__(self):
        self.window = QMainWindow()

    def mainWindow(self):
        return self.window

    def addDockWidget(self, area, dock):
        self.window.addDockWidget(area, dock)

    def removeDockWidget(self, dock):
        self.window.removeDockWidget(dock)


@pytest.fixture
def iface():
    return FakeIface()
