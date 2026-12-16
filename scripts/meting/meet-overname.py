# SPDX-License-Identifier: GPL-2.0-or-later
"""Meting (Task 7, stap 1): lagen uit een motomo-`.qgz` overnemen in het open project, op drie wegen.

    python3 meet-overname.py <fixture.qgz> <host> <sslmode> <weg>       (weg: clone | clone-na-patch | qlr)

In de QGIS-image, zie meet.sh. De bronnen in de fixture krijgen `host=<host>` en `sslmode=<sslmode>`; één laag krijgt
een filter (` sql=...`) zoals de schrijver van core dat zet. Een auth-configuratie (Basic) met de login uit
`MEET_GEBRUIKER`/`MEET_WACHTWOORD` wordt als `authcfg` in de bron gezet; het wachtwoord komt nooit in de uitvoer.

- clone:          tweede QgsProject inlezen met DontResolveLayers, per laag `clone()`, dan `setDataSource` met authcfg
- clone-na-patch: eerst authcfg in de XML van het bronproject, dan inlezen met DontResolveLayers en per laag `clone()`
- qlr:            tweede QgsProject inlezen met DontResolveLayers, `QgsLayerDefinition.exportLayerDefinition` van de
                  boom, authcfg in de DOM, `QgsLayerDefinition.loadLayerDefinition` in het hoofdproject

Schrijft één regel JSON op stdout.
"""

import json
import os
import re
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile

from qgis.core import (
    Qgis,
    QgsApplication,
    QgsAuthMethodConfig,
    QgsDataSourceUri,
    QgsLayerDefinition,
    QgsLayerTreeGroup,
    QgsLayerTreeLayer,
    QgsProject,
    QgsReadWriteContext,
)
from qgis.PyQt.QtXml import QDomDocument

app = QgsApplication([], False)
app.initQgis()

fixture, host, sslmode, weg = sys.argv[1:5]
gebruiker = os.environ.get("MEET_GEBRUIKER", "meting")
wachtwoord = os.environ.get("MEET_WACHTWOORD", "geheim-meting")
FILTER = {
    "zonder-when": ("motomo_bgt_wegdeel_geometrie", "\"identificatie\" <> 'w3'"),
    "referentie-4.4": ("Meetpunt_9dbd85b8_6505_4897_a6ec_a8bae8f6d1f3", "\"soort\" = 'peil'"),
}

logs = []
QgsApplication.messageLog().messageReceived.connect(lambda m, tag, lvl: logs.append((tag, m)))


def postgis_meldingen(vanaf):
    return [m for tag, m in logs[vanaf:] if tag == "PostGIS"]


def schoon(t):
    return t.replace(wachtwoord, "<geheim>")


# -- auth-configuratie ---------------------------------------------------------------------------------------
manager = QgsApplication.authManager()
manager.setMasterPassword("meting", True)
cfg = QgsAuthMethodConfig("Basic")
cfg.setName(f"motomo {host}")
cfg.setConfig("username", gebruiker)
cfg.setConfig("password", wachtwoord)
opslaan = manager.storeAuthenticationConfig(cfg)
authcfg = cfg.id()

# -- bronproject voorbereiden ----------------------------------------------------------------------------------
naam = os.path.basename(fixture).rsplit(".", 1)[0]
with zipfile.ZipFile(fixture) as z:
    [qgs_naam] = [n for n in z.namelist() if n.endswith(".qgs")]
    qgs = z.read(qgs_naam).decode("utf-8")
qgs = re.sub(r"host=\S+", f"host={host}", qgs)
qgs = re.sub(r"sslmode=\S+", f"sslmode={sslmode}", qgs)
boom = ET.fromstring(qgs)
filter_id, filter_sql = FILTER[naam]
for ml in boom.iter("maplayer"):
    if ml.findtext("id") == filter_id:
        ds = ml.find("datasource")
        ds.text = f"{ds.text} sql={filter_sql}"
for ltl in boom.iter("layer-tree-layer"):
    if ltl.get("id") == filter_id:
        ltl.set("source", f"{ltl.get('source')} sql={filter_sql}")
verwacht = {}
for ml in boom.iter("maplayer"):
    lid = ml.findtext("id")
    r = ml.find("renderer-v2")
    stijlen = [s.get("name") for s in ml.findall("map-layer-style-manager/map-layer-style")]
    verwacht[lid] = {"renderer": r.get("type") if r is not None else None, "stijlen": stijlen}


def met_authcfg(bron):
    uri = QgsDataSourceUri(bron)
    uri.setAuthConfigId(authcfg)
    return uri.uri(False)


if weg == "clone-na-patch":
    for ml in boom.iter("maplayer"):
        ds = ml.find("datasource")
        if ds is not None and ds.text and "table=" in ds.text:
            ds.text = met_authcfg(ds.text)
    for ltl in boom.iter("layer-tree-layer"):
        ltl.set("source", met_authcfg(ltl.get("source")))

tmp = tempfile.mkdtemp()
pad = os.path.join(tmp, "bron.qgz")
with zipfile.ZipFile(pad, "w") as z:
    z.writestr("motomo.qgs", ET.tostring(boom, encoding="unicode"))

flags = Qgis.ProjectReadFlag.DontResolveLayers
bron = QgsProject()
n0 = len(logs)
gelezen = bron.read(pad, Qgis.ProjectReadFlags(flags))
uit = {
    "versie": Qgis.version(),
    "fixture": naam,
    "weg": weg,
    "host": host,
    "auth_opgeslagen": bool(opslaan if not isinstance(opslaan, tuple) else opslaan[0]),
    "bron_gelezen": gelezen,
    "postgis_meldingen_bij_inlezen": len(postgis_meldingen(n0)),
    "bron_lagen": {
        la.id(): {
            "geldig": la.isValid(),
            "renderer": la.renderer().type() if la.type() == Qgis.LayerType.Vector and la.renderer() else None,
            "subset": la.subsetString(),
        }
        for la in bron.mapLayers().values()
    },
    "bron_custom_order": [la.id() for la in bron.layerTreeRoot().customLayerOrder()],
    "bron_has_custom_order": bron.layerTreeRoot().hasCustomLayerOrder(),
}

hoofd = QgsProject.instance()
hoofd.clear()
doel = hoofd.layerTreeRoot().addGroup("motomo-proef")
n1 = len(logs)
fout = None

if weg in ("clone", "clone-na-patch"):
    groepen = {}

    def kopieer(knoop, ouder):
        for kind in knoop.children():
            if isinstance(kind, QgsLayerTreeGroup):
                kopieer(kind, ouder.addGroup(kind.name()))
            elif isinstance(kind, QgsLayerTreeLayer):
                la = kind.layer()
                kopie = la.clone()
                if weg == "clone":
                    uit.setdefault("postgis_meldingen_na_clone_voor_authcfg", 0)
                    uit["postgis_meldingen_na_clone_voor_authcfg"] += len(postgis_meldingen(n1))
                    from qgis.core import QgsDataProvider

                    kopie.setDataSource(
                        met_authcfg(kopie.source()),
                        kopie.name(),
                        kopie.providerType(),
                        QgsDataProvider.ProviderOptions(),
                    )
                hoofd.addMapLayer(kopie, False)
                ouder.addLayer(kopie)

    kopieer(bron.layerTreeRoot(), doel)
elif weg == "qlr":
    doc = QDomDocument("qgis-layer-definition")
    ok_export = QgsLayerDefinition.exportLayerDefinition(doc, bron.layerTreeRoot().children(), QgsReadWriteContext())
    uit["qlr_export"] = repr(ok_export)
    bronnen = doc.elementsByTagName("datasource")
    for i in range(bronnen.count()):
        el = bronnen.at(i).toElement()
        tekst = el.text()
        if "table=" in tekst:
            while el.hasChildNodes():
                el.removeChild(el.firstChild())
            el.appendChild(doc.createTextNode(met_authcfg(tekst)))
    boomlagen = doc.elementsByTagName("layer-tree-layer")
    for i in range(boomlagen.count()):
        el = boomlagen.at(i).toElement()
        el.setAttribute("source", met_authcfg(el.attribute("source")))
    uit["qlr_heeft_custom_order"] = "custom-order" in doc.toString()
    resultaat = QgsLayerDefinition.loadLayerDefinition(doc, hoofd, doel, QgsReadWriteContext())
    uit["qlr_load"] = repr(resultaat)
else:
    fout = f"onbekende weg {weg}"

uit["fout"] = fout
uit["postgis_meldingen_na_overname"] = [schoon(m)[:200] for m in postgis_meldingen(n1)][:5]
uit["aantal_postgis_meldingen_na_overname"] = len(postgis_meldingen(n1))


def boom_als_lijst(knoop, pad=()):
    regels = []
    for kind in knoop.children():
        if isinstance(kind, QgsLayerTreeGroup):
            regels.append({"groep": "/".join(pad + (kind.name(),))})
            regels += boom_als_lijst(kind, pad + (kind.name(),))
        else:
            regels.append({"laag": kind.layer().name() if kind.layer() else None, "pad": "/".join(pad)})
    return regels


lagen = {}
naam_naar_bron = {la.name(): la.id() for la in bron.mapLayers().values()}
for la in hoofd.mapLayers().values():
    bron_id = naam_naar_bron.get(la.name())
    sm = la.styleManager()
    info = {
        "geldig": la.isValid(),
        "renderer": la.renderer().type() if la.type() == Qgis.LayerType.Vector and la.renderer() else None,
        "verwacht_renderer": verwacht.get(bron_id, {}).get("renderer"),
        "stijlen": sm.styles(),
        "verwacht_stijlen": verwacht.get(bron_id, {}).get("stijlen"),
        "huidige_stijl": sm.currentStyle(),
        "subset": la.subsetString(),
        "authcfg_in_bron": f"authcfg={authcfg}" in la.source(),
        "user_of_password_in_bron": bool(re.search(r"\b(user|password)=", la.source())),
        "wachtwoord_in_bron": wachtwoord in la.source(),
        "zelfde_id_als_bron": la.id() == bron_id,
    }
    if la.type() == Qgis.LayerType.Vector:
        info["features"] = la.featureCount() if la.isValid() else None
        widgets = {f.name(): la.editorWidgetSetup(i).type() for i, f in enumerate(la.fields())}
        info["editor_widgets"] = {k: v for k, v in widgets.items() if v}
        if la.renderer() and la.renderer().type() == "RuleRenderer":
            info["regels"] = len(la.renderer().rootRule().children())
    lagen[la.name()] = info
uit["lagen"] = lagen
uit["boom"] = boom_als_lijst(hoofd.layerTreeRoot())
uit["hoofd_has_custom_order"] = hoofd.layerTreeRoot().hasCustomLayerOrder()
uit["hoofd_layer_order"] = [la.name() for la in hoofd.layerTreeRoot().layerOrder()]
uit["bron_layer_order"] = [la.name() for la in bron.layerTreeRoot().layerOrder()]
uit["relaties_hoofd"] = len(hoofd.relationManager().relations())
uit["relaties_bron"] = len(bron.relationManager().relations())
opslag = os.path.join(tmp, "opgeslagen.qgs")
hoofd.write(opslag)
with open(opslag, encoding="utf-8") as f:
    inhoud = f.read()
uit["wachtwoord_in_opgeslagen_project"] = wachtwoord in inhoud
uit["gebruiker_in_opgeslagen_project"] = f"user='{gebruiker}'" in inhoud or f"user={gebruiker}" in inhoud
print(json.dumps(uit))
