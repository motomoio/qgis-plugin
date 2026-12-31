# SPDX-License-Identifier: GPL-2.0-or-later
from qgis.core import QgsProject
from qgis.PyQt.QtCore import Qt

from . import config
from .api.client import ApiClient
from .api.transport import QgisTransport
from .auth.oauth import OAuthSession
from .auth.store import QgsAuthStore
from .core.layers import RemovalTracker
from .core.netwerkcache import ruim_cache_op
from .core.tls import ensure_tls_roots
from .ui.dock import MotomoDock
from .ui.login_panel import BrowserOpener
from .ui.projects_tab import zoom_naar_wgs84
from .ui.register_tab import kaartbeeld_wgs84


class MotomoPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.dock = None
        self.session = None
        self._browser = None
        self._volger = None

    def initGui(self):
        ensure_tls_roots()  # vóór de eerste verbinding van een laag
        # Wat versie 0.1.0 in de netwerkcache liet (wachtwoord, token, uitsneden) gaat eruit; de rest blijft.
        ruim_cache_op([config.API_URL, config.RASTER_URL])
        self._volger = RemovalTracker(QgsProject.instance())
        self._browser = BrowserOpener()
        transport = QgisTransport()
        self.session = OAuthSession(transport, QgsAuthStore(), self._browser)
        self.dock = MotomoDock(
            self.session,
            ApiClient(transport, self.session),
            self._melding,
            self._kaartbeeld,
            self._toon_op_kaart,
            self.iface.mainWindow(),
            succes=self._succes,
            kaartbrug=self.iface.layerTreeCanvasBridge,
            kaart=self._kaart,
            geselecteerde_lagen=lambda: self.iface.layerTreeView().selectedLayers(),
            open_project=self._open_project,
        )
        self.iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock)
        QgsProject.instance().readProject.connect(self._project_geopend)
        # Een nieuw leeg project geeft alleen `cleared`, geen `readProject`.
        QgsProject.instance().cleared.connect(self._project_gesloten)

    def _melding(self, tekst):
        self.iface.messageBar().pushWarning("motomo", tekst)

    def _succes(self, tekst):
        self.iface.messageBar().pushSuccess("motomo", tekst)

    def _open_project(self, pad):
        """Opent een project zoals QGIS zelf. `addProject` alleen vraagt niets en gooit niet-opgeslagen werk weg
        (gemeten op 3.44 en 4.4); `newProject(True)` vraagt eerst om op te slaan en geeft False bij annuleren."""
        if self.iface.newProject(True):
            self.iface.addProject(pad)

    def _project_geopend(self, *_):
        if self.dock is not None:
            self.dock.project_geopend()

    def _project_gesloten(self):
        if self.dock is not None:
            self.dock.project_gesloten()

    def _kaartbeeld(self):
        return kaartbeeld_wgs84(self.iface.mapCanvas())

    def _kaart(self):
        """De kaart van QGIS, of None (een iface zonder kaart, zoals in de tests)."""
        kaart = getattr(self.iface, "mapCanvas", None)
        return kaart() if kaart is not None else None

    def _toon_op_kaart(self, extent):
        zoom_naar_wgs84(self.iface.mapCanvas(), extent)

    def unload(self):
        if self._volger is not None:
            self._volger.detach()
            self._volger = None
        if self.dock is None:
            return
        project = QgsProject.instance()
        for signaal, ontvanger in (
            (project.readProject, self._project_geopend),
            (project.cleared, self._project_gesloten),
        ):
            try:
                signaal.disconnect(ontvanger)
            except (TypeError, RuntimeError):
                pass
        self.dock.shutdown()
        self.iface.removeDockWidget(self.dock)
        self.dock.setParent(None)
        self.dock.deleteLater()
        self.dock = None
        self.session = None
        self._browser = None
