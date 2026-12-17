# SPDX-License-Identifier: GPL-2.0-or-later


def classFactory(iface):
    # Pas hier importeren: motomo.config moet buiten QGIS bruikbaar blijven (unit-tests).
    from .plugin import MotomoPlugin

    return MotomoPlugin(iface)
