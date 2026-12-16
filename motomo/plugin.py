# SPDX-License-Identifier: GPL-2.0-or-later
from qgis.PyQt.QtCore import Qt

from .api.transport import QgisTransport
from .auth.oauth import OAuthSession
from .auth.store import QgsAuthStore
from .ui.dock import MotomoDock
from .ui.login_panel import BrowserOpener


class MotomoPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.dock = None
        self.session = None
        self._browser = None

    def initGui(self):
        self._browser = BrowserOpener()
        self.session = OAuthSession(QgisTransport(), QgsAuthStore(), self._browser)
        self.dock = MotomoDock(self.session, self.iface.mainWindow())
        self.iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock)

    def unload(self):
        if self.dock is None:
            return
        self.dock.login.shutdown()
        self.iface.removeDockWidget(self.dock)
        self.dock.setParent(None)
        self.dock.deleteLater()
        self.dock = None
        self.session = None
        self._browser = None
