# SPDX-License-Identifier: GPL-2.0-or-later
from qgis.gui import QgsDockWidget
from qgis.PyQt.QtWidgets import QTabWidget


class MotomoDock(QgsDockWidget):
    def __init__(self, parent=None):
        super().__init__("motomo", parent)
        self.setObjectName("MotomoDock")
        self.tabs = QTabWidget(self)
        self.setWidget(self.tabs)
