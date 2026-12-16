# SPDX-License-Identifier: GPL-2.0-or-later
from qgis.PyQt.QtCore import Qt

from .ui.dock import MotomoDock


class MotomoPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.dock = None

    def initGui(self):
        self.dock = MotomoDock(self.iface.mainWindow())
        self.iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock)

    def unload(self):
        if self.dock is None:
            return
        self.iface.removeDockWidget(self.dock)
        self.dock.setParent(None)
        self.dock.deleteLater()
        self.dock = None
