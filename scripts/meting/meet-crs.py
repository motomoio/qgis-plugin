# SPDX-License-Identifier: GPL-2.0-or-later
"""Meting (Task 7, fix-ronde 2): het project-CRS na "Zet op in QGIS" in een echt gestarte QGIS.

    xvfb-run -a qgis --nologo --noversioncheck --code /repo/scripts/meting/meet-crs.py   (via meet-crs.sh)

Start de plugin (classFactory + initGui), leest de startstand van QgsProject.instance() (lagen, CRS, isDirty, de
instelling voor het CRS van een nieuw project) en zet na 2 s de fixture zonder-when op zoals de knop dat doet
(import_layers binnen zonder_crs_van_eerste_laag met de brug van de plugin). Legt het CRS vast direct erna, na 3 s
(na de uitgestelde bijwerkingen van de kaart) en nadat er daarna een eigen laag in EPSG:3857 bij komt. Elke
crsChanged komt met de Python-stapel in de uitkomst (een lege stapel = vanuit de event loop, dus C++). Een venster
dat op de gebruiker wacht (keuze van een transformatie) wordt vastgelegd en met OK gesloten.
Varianten via de omgeving: MOTOMO_METING_OUDE_WEG=1 (import_layers zonder de bescherming, zoals vóór de fix),
MOTOMO_METING_GEDRAG=<newProjectCrsBehavior>, MOTOMO_METING_GEEN_KEUZE=1 (niet vragen welke transformatie).
Schrijft /uit/crs.json en sluit QGIS.
"""

import json
import os
import sys

sys.path.insert(0, "/repo")


def spoor(tekst):
    """Voortgang, ook als QGIS blijft hangen (een venster dat op de gebruiker wacht)."""
    with open("/uit/spoor.txt", "a") as f:
        f.write(tekst + "\n")


spoor("script gestart")

from qgis.core import QgsApplication, QgsAuthMethodConfig, QgsProject, QgsSettings  # noqa: E402
from qgis.PyQt.QtCore import QTimer  # noqa: E402
from qgis.utils import iface  # noqa: E402

from motomo import classFactory  # noqa: E402
from motomo.core import layers  # noqa: E402
from motomo.ui.projects_tab import zonder_crs_van_eerste_laag  # noqa: E402

# Het hoofdwachtwoord vóór de plugin: die leest bij het starten de opgeslagen sessie uit QgsAuthManager, en in een
# vers profiel vraagt QGIS anders in een venster om een nieuw hoofdwachtwoord.
QgsApplication.authManager().setMasterPassword("meting", True)
try:
    plugin = classFactory(iface)
    plugin.initGui()
except Exception:
    import traceback

    spoor(traceback.format_exc())
    raise
spoor("plugin gestart")

project = QgsProject.instance()
if os.environ.get("MOTOMO_METING_GEDRAG"):  # variant: een ander gedrag voor het CRS van een nieuw project
    QgsSettings().setValue("app/projections/newProjectCrsBehavior", os.environ["MOTOMO_METING_GEDRAG"])
if os.environ.get("MOTOMO_METING_GEEN_KEUZE"):  # variant: QGIS vraagt niet welke transformatie
    QgsSettings().setValue("app/projections/promptWhenMultipleTransformsExist", False)
uit = {
    "voor": {
        "lagen": len(project.mapLayers()),
        "crs": project.crs().authid(),
        "isDirty": project.isDirty(),
        "canvas_crs": iface.mapCanvas().mapSettings().destinationCrs().authid(),
        "newProjectCrsBehavior": QgsSettings().value("app/projections/newProjectCrsBehavior"),
    }
}


def stand():
    return {
        "geldig": sum(1 for laag in project.mapLayers().values() if laag.isValid()),
        "lagen": len(project.mapLayers()),
        "crs": project.crs().authid(),
        "canvas_crs": iface.mapCanvas().mapSettings().destinationCrs().authid(),
    }


def klaar():
    uit["na_3s"] = stand()
    from qgis.core import QgsVectorLayer

    project.addMapLayer(QgsVectorLayer("Point?crs=EPSG:3857", "eigen laag", "memory"))
    QTimer.singleShot(1500, einde)


def einde():
    uit["na_eigen_laag"] = stand()
    with open("/uit/crs.json", "w") as f:
        json.dump(uit, f)
    QgsApplication.exit(0)


def vensters():
    """Een venster dat op de gebruiker wacht (keuze van een transformatie) vastleggen en met OK sluiten."""
    from qgis.PyQt.QtWidgets import QApplication, QDialog

    for w in QApplication.topLevelWidgets():
        if isinstance(w, QDialog) and w.isVisible():
            spoor(f"venster {w.windowTitle()!r} bij project-CRS {project.crs().authid()}")
            uit.setdefault("vensters", []).append({"titel": w.windowTitle(), **stand()})
            w.accept()
    QTimer.singleShot(500, vensters)


def crs_gewijzigd():
    import traceback

    stapel = [f"{r.name}:{r.lineno}" for r in traceback.extract_stack()[:-1]][-6:]
    spoor(f"crsChanged -> {project.crs().authid()} via {stapel}")
    uit.setdefault("crs_wijzigingen", []).append({"crs": project.crs().authid(), "stapel": stapel})


project.crsChanged.connect(crs_gewijzigd)


def meet():
    spoor("meet")
    manager = QgsApplication.authManager()
    cfg = QgsAuthMethodConfig("Basic")
    cfg.setName("motomo meting")
    cfg.setConfig("username", "meting")
    cfg.setConfig("password", os.environ["MOTOMO_METING_WACHTWOORD"])
    manager.storeAuthenticationConfig(cfg)
    spoor(f"auth {cfg.id()}")
    qgz = open("/repo/tests/qgis/fixtures/zonder-when.qgz", "rb").read()
    uit["vlak_voor_import"] = {**stand(), "isDirty": project.isDirty()}
    if os.environ.get("MOTOMO_METING_OUDE_WEG"):
        layers.import_layers(qgz, project, "p1", "Proef", cfg.id())
    else:
        with zonder_crs_van_eerste_laag(plugin.dock.projecten._kaartbrug()):
            layers.import_layers(qgz, project, "p1", "Proef", cfg.id())
    uit["direct_na_import"] = stand()
    spoor("geimporteerd")
    QTimer.singleShot(3000, klaar)


QTimer.singleShot(500, vensters)
QTimer.singleShot(2000, meet)  # na het opstarten, zoals een klik
