#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
# ruff: noqa: E501 - de uitvoerregels van deze meting staan op één regel
"""Meting: het aantal rijen en de uitsnede van een laag nadat een andere laag in hetzelfde GeoPackage in bewerking
ging (motomoio/core#4904).

Draait zonder venster (QT_QPA_PLATFORM=offscreen) met de Python van een QGIS-app of in qgis/qgis:<versie>:

  meet-telling.py

Geen plugincode en geen database. Per geval een vers GeoPackage met de tabellen `a` en `b` (zes rijen, punten en
lijnen door elkaar). Deel 1 is alleen GDAL: een bestand dat zonder vergrendeling is geopend (`NOLOCK=YES`, zoals QGIS
een GeoPackage opent om te lezen) en dat daarna door een andere verbinding in WAL wordt gezet. Deel 2 is QGIS: een laag
op `a`, een laag op `b` die in bewerking gaat, en wat `featureCount()`, `getFeatures()` en `extent()` van de laag op
`a` daarna geven. Deel 3: welke handeling de laag op `a` herstelt.
"""

import gc
import os
import sqlite3
import tempfile

from osgeo import gdal, ogr, osr
from qgis.core import Qgis, QgsApplication, QgsVectorLayer

gdal.UseExceptions()
gdal.PushErrorHandler("CPLQuietErrorHandler")
app = QgsApplication([], False)
app.initQgis()

BRONNEN = {
    "geometrietype": "|layername=a|geometrytype=Point",
    "filter": "|layername=a|subset=\"soort\" = 'x'",
    "hele tabel": "|layername=a",
}


def maak():
    pad = os.path.join(tempfile.mkdtemp(), "k.gpkg")
    bestand = ogr.GetDriverByName("GPKG").CreateDataSource(pad)
    rd = osr.SpatialReference()
    rd.ImportFromEPSG(28992)
    for naam in ("a", "b"):
        laag = bestand.CreateLayer(naam, rd, ogr.wkbUnknown)
        laag.CreateField(ogr.FieldDefn("soort", ogr.OFTString))
        for i in range(6):
            rij = ogr.Feature(laag.GetLayerDefn())
            rij.SetField("soort", "x")
            rij.SetGeometry(ogr.CreateGeometryFromWkt(f"POINT({i} {i})" if i % 3 else f"LINESTRING({i} {i}, 9 9)"))
            laag.CreateFeature(rij)
    bestand = None
    return pad


def lagen(pad, bron):
    a = QgsVectorLayer(pad + bron, "a", "ogr")
    b = QgsVectorLayer(f"{pad}|layername=b|geometrytype=Point", "b", "ogr")
    assert a.isValid() and b.isValid()
    return a, b


def stand(laag):
    uitsnede = laag.extent()
    leeg = uitsnede.isNull() or uitsnede.isEmpty()
    gelezen = sum(1 for _ in laag.getFeatures())
    return f"telling {laag.featureCount():>2}, gelezen {gelezen}, uitsnede {'leeg' if leeg else uitsnede.toString(0)}"


def deel_1():
    print("\n1. GDAL: een open bestand dat daarna in WAL gaat")
    for nolock in ("NO", "YES"):
        pad = maak()
        bestand = gdal.OpenEx(pad, gdal.OF_VECTOR, open_options=[f"NOLOCK={nolock}"])
        voor = sum(1 for _ in bestand.GetLayer(0))
        ander = sqlite3.connect(pad)
        ander.execute("PRAGMA journal_mode=WAL")
        ander.execute("CREATE TABLE t(x)")
        ander.commit()
        try:
            laag = bestand.GetLayer(0)
            laag.ResetReading()
            na = sum(1 for _ in laag)
        except RuntimeError as fout:
            na = "FOUT: " + str(fout).split("\n")[0].strip()[-60:]
        tweede = gdal.OpenEx(pad, gdal.OF_VECTOR, open_options=[f"NOLOCK={nolock}"])
        nieuw = sum(1 for _ in tweede.GetLayer(0))
        print(f"  NOLOCK={nolock:<3} | vóór WAL {voor} | na WAL, zelfde verbinding: {na} | nieuwe verbinding: {nieuw}")
        ander.close()


def deel_2():
    print("\n2. QGIS: laag op a, daarna gaat de laag op b in bewerking")
    for naam, bron in BRONNEN.items():
        for geteld in (False, True):
            pad = maak()
            a, b = lagen(pad, bron)
            begin = a.featureCount()
            a.reload()  # zoals de plugin na het vervangen van een tabel
            if geteld:
                a.featureCount()
                a.extent()
            assert b.startEditing()
            print(f"  {naam:<13} | herladen, {'wel ' if geteld else 'niet'} geteld, dan bewerken | begin {begin} | {stand(a)}")
        pad = maak()
        a, b = lagen(pad, bron)
        begin = stand(a)
        assert b.startEditing() and b.rollBack()
        a.reload()
        print(f"  {naam:<13} | bewerken aan en uit, dan herladen     | begin {begin[8:10].strip()} | {stand(a)}")


def deel_3():
    print("\n3. QGIS: wat herstelt de laag op a na 'bewerken aan en uit, dan herladen'?")
    remedies = {
        "reload()": lambda a: a.reload(),
        "dataProvider().reloadData()": lambda a: a.dataProvider().reloadData(),
        "setDataSource() met dezelfde bron": lambda a: a.setDataSource(a.source(), a.name(), "ogr"),
        "provider in en uit bewerkstand, reload()": lambda a: (
            a.dataProvider().enterUpdateMode(),
            a.dataProvider().leaveUpdateMode(),
            a.reload(),
        ),
    }
    for andere in ("bestaat nog", "is weg"):
        for naam, remedie in remedies.items():
            pad = maak()
            a, b = lagen(pad, BRONNEN["geometrietype"])
            a.featureCount()
            assert b.startEditing() and b.rollBack()
            a.reload()
            if andere == "is weg":
                del b
                gc.collect()
            remedie(a)
            print(f"  laag op b {andere:<11} | {naam:<41} | {stand(a)}")


print(f"QGIS {Qgis.QGIS_VERSION}, GDAL {gdal.__version__}")
deel_1()
deel_2()
deel_3()
