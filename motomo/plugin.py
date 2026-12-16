# SPDX-License-Identifier: GPL-2.0-or-later
from qgis.PyQt.QtCore import Qt

from .api.client import ApiClient
from .api.transport import QgisTransport
from .auth.oauth import OAuthSession
from .auth.store import QgsAuthStore
from .ui.dock import MotomoDock
from .ui.login_panel import BrowserOpener
from .ui.register_tab import kaartbeeld_wgs84


class MotomoPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.dock = None
        self.session = None
        self._browser = None

    def initGui(self):
        self._browser = BrowserOpener()
        transport = QgisTransport()
        self.session = OAuthSession(transport, QgsAuthStore(), self._browser)
        self.dock = MotomoDock(
            self.session,
            ApiClient(transport, self.session),
            self._melding,
            self._kaartbeeld,
            self.iface.mainWindow(),
        )
        self.iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock)

    def _melding(self, tekst):
        self.iface.messageBar().pushWarning("motomo", tekst)

    def _kaartbeeld(self):
        return kaartbeeld_wgs84(self.iface.mapCanvas())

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
