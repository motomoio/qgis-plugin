# SPDX-License-Identifier: GPL-2.0-or-later
from qgis.gui import QgsDockWidget
from qgis.PyQt.QtWidgets import QTabWidget, QVBoxLayout, QWidget

from .login_panel import LoginPanel


class MotomoDock(QgsDockWidget):
    def __init__(self, session, parent=None):
        super().__init__("motomo", parent)
        self.setObjectName("MotomoDock")
        self.tabs = QTabWidget(self)
        self.login = LoginPanel(session, self)
        inhoud = QWidget(self)
        kolom = QVBoxLayout(inhoud)
        kolom.setContentsMargins(0, 0, 0, 0)
        kolom.addWidget(self.tabs, 1)
        kolom.addWidget(self.login)  # de statusregel onderin
        self.setWidget(inhoud)
