#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
# ruff: noqa: E501 - de SQL en de uitvoerregels van deze meting staan op één regel
"""Meting voor stap 4 van offline werken: een tabel verversen in een open GeoPackage (motomoio/core#4840).

Draait zonder venster (QT_QPA_PLATFORM=offscreen) met de Python van een QGIS-app of in qgis/qgis:<versie>:

  meet-verversen.py <werkmap> [<punt> ...]     # punten 1 t/m 7; zonder punt: alle

Geen database: de "bron" is een tweede GeoPackage in de werkmap. Per geval een vers GeoPackage met `a` (5.000 rijen,
vlakken en punten door elkaar), `b`, `t` (zonder geometrie) en `motomo_kopie`, open in `QgsProject.instance()`. De
nieuwe inhoud (7.000 rijen; kolom `weg` eraf, `extra` erbij, `soort` van getal naar tekst) komt met
`gdal.VectorTranslate` als `<tabel>__motomo_nieuw` in hetzelfde bestand en wordt dan gewisseld:

  hernoemen       DROP TABLE + ALTER TABLE ... RENAME TO + UPDATE motomo_kopie, in één transactie
  vullen          de kolommen bijwerken, DELETE + INSERT ... SELECT + DROP van de aanbouwtabel + UPDATE, in één transactie
  vullen-zelfde   als vullen, met nieuwe inhoud die dezelfde kolommen heeft

Elke uitkomst is één JSON-regel op stdout. Het pad van de werkmap staat er als <werkmap> in.
"""

import json
import os
import shutil
import sqlite3
import sys
import time

from osgeo import gdal, ogr, osr
from qgis.core import (
    Qgis,
    QgsApplication,
    QgsFeatureRequest,
    QgsMapRendererSequentialJob,
    QgsMapSettings,
    QgsProject,
    QgsRectangle,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import QSize
from qgis.PyQt.QtGui import QColor

AANBOUW = "__motomo_nieuw"
KLEUR = "#ff00aa"
FILTER_A = '"id" % 2 = 0'
FILTER_A2 = '"id" >= 4000'
NIEUW_STEMPEL = "2027-01-01T12:00:00Z"
OUD, NIEUW = 5000, 7000
# Het deel van de kaart waar alleen de nieuwe inhoud ligt (rij 6.000 en verder).
NIEUW_VLAK = QgsRectangle(99990, 400595, 101010, 400720)
ALLES = QgsRectangle(99990, 399990, 101010, 400720)
WIJZEN = ("hernoemen", "vullen", "vullen-zelfde")
WERKMAP = ""
LOG = []

gdal.UseExceptions()
ogr.UseExceptions()


def schoon(tekst):
    """Een melding zonder het pad van de werkmap (daar staat de naam van de gebruiker in)."""
    tekst = str(tekst)
    for pad in {WERKMAP, os.path.realpath(WERKMAP)}:
        tekst = tekst.replace(pad, "<werkmap>")
    return tekst


def fouttekst(fout):
    return f"{type(fout).__name__}: {schoon(fout)}"


def meld(**velden):
    print(
        json.dumps({"qgis": Qgis.QGIS_VERSION, "gdal": gdal.__version__, **velden}, ensure_ascii=False, default=str),
        flush=True,
    )


def _ontvang(*delen):
    if len(delen) == 3:
        LOG.append(f"{delen[1]}: {schoon(delen[0])}")


def log_af():
    """Wat er sinds de vorige aanroep in het logboek van QGIS kwam: elke melding één keer, met het aantal."""
    QgsApplication.processEvents()
    telling = {}
    for regel in LOG:
        telling[regel] = telling.get(regel, 0) + 1
    LOG.clear()
    return [f"{aantal}x {regel}" for regel, aantal in telling.items()]


# -- fixtures ----------------------------------------------------------------------------------------------


def _tabel(ds, naam, aantal, versie, nieuwe_kolommen, geometrie=True):
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(28992)
    laag = ds.CreateLayer(
        naam,
        srs if geometrie else None,
        ogr.wkbUnknown if geometrie else ogr.wkbNone,
        ["GEOMETRY_NAME=geometrie"] if geometrie else [],
    )
    laag.CreateField(ogr.FieldDefn("id", ogr.OFTInteger))
    laag.CreateField(ogr.FieldDefn("versie", ogr.OFTInteger))
    if nieuwe_kolommen:
        laag.CreateField(ogr.FieldDefn("soort", ogr.OFTString))
        laag.CreateField(ogr.FieldDefn("extra", ogr.OFTString))
    else:
        laag.CreateField(ogr.FieldDefn("weg", ogr.OFTString))
        laag.CreateField(ogr.FieldDefn("soort", ogr.OFTInteger))
    ds.StartTransaction()
    for i in range(aantal):
        rij = ogr.Feature(laag.GetLayerDefn())
        rij["id"], rij["versie"] = i, versie
        if nieuwe_kolommen:
            rij["soort"], rij["extra"] = f"s{i % 3}", "x"
        else:
            rij["weg"], rij["soort"] = "w", i % 3
        if geometrie:
            x, y = 100000 + (i % 100) * 10, 400000 + (i // 100) * 10
            wkt = (
                f"POINT({x} {y})"
                if i % 10 == 0
                else f"POLYGON(({x} {y},{x + 8} {y},{x + 8} {y + 8},{x} {y + 8},{x} {y}))"
            )
            rij.SetGeometry(ogr.CreateGeometryFromWkt(wkt))
        laag.CreateFeature(rij)
    ds.CommitTransaction()


def maak_fixtures(werk):
    sjabloon, bron = os.path.join(werk, "sjabloon.gpkg"), os.path.join(werk, "bron.gpkg")
    for pad in (sjabloon, bron):
        if os.path.exists(pad):
            os.remove(pad)
    ds = gdal.GetDriverByName("GPKG").Create(sjabloon, 0, 0, 0, gdal.GDT_Unknown)
    _tabel(ds, "a", OUD, 1, False)
    _tabel(ds, "b", 100, 1, False)
    _tabel(ds, "t", 50, 1, False, geometrie=False)
    kopie = ds.CreateLayer("motomo_kopie", None, ogr.wkbNone)
    for naam in ("brontabel", "geometriekolom", "gekopieerd_op", "bron_bijgewerkt"):
        kopie.CreateField(ogr.FieldDefn(naam, ogr.OFTString))
    kopie.CreateField(ogr.FieldDefn("rijen", ogr.OFTInteger64))
    for tabel, kolom, rijen in (("a", "geometrie", OUD), ("b", "geometrie", 100), ("t", "", 50)):
        rij = ogr.Feature(kopie.GetLayerDefn())
        rij["brontabel"], rij["geometriekolom"], rij["rijen"] = tabel, kolom, rijen
        rij["gekopieerd_op"] = rij["bron_bijgewerkt"] = "2026-12-01T00:00:00Z"
        kopie.CreateFeature(rij)
    kopie = ds = None
    ds = gdal.GetDriverByName("GPKG").Create(bron, 0, 0, 0, gdal.GDT_Unknown)
    _tabel(ds, "a", NIEUW, 2, True)
    _tabel(ds, "a_zelfde", NIEUW, 2, False)
    _tabel(ds, "b", 150, 2, True)
    _tabel(ds, "t", 80, 2, True, geometrie=False)
    ds = None


def vers(werk, naam):
    pad = os.path.join(werk, f"{naam}.gpkg")
    for rest in (pad, pad + "-wal", pad + "-shm", pad + "-journal"):
        if os.path.exists(rest):
            os.remove(rest)
    shutil.copy(os.path.join(werk, "sjabloon.gpkg"), pad)
    return pad


def project_op(pad, alleen_lezen=True):
    """Het project zoals de plugin het maakt: lagen in een groep, de laag op `a` met soort, filter en eigen symbool."""
    project = QgsProject.instance()
    project.clear()
    groep = project.layerTreeRoot().addGroup("Groep")
    lagen = {
        "b": QgsVectorLayer(f"{pad}|layername=b", "b", "ogr"),
        "a": QgsVectorLayer(f"{pad}|layername=a|geometrytype=Polygon|subset={FILTER_A}", "Vlakken", "ogr"),
        "a2": QgsVectorLayer(f"{pad}|layername=a|geometrytype=Point|subset={FILTER_A2}", "Punten", "ogr"),
        "t": QgsVectorLayer(f"{pad}|layername=t", "t", "ogr"),
        "k": QgsVectorLayer(f"{pad}|layername=motomo_kopie", "Gekopieerde tabellen", "ogr"),
    }
    for laag in lagen.values():
        project.addMapLayer(laag, False)
        groep.addLayer(laag)
    lagen["a"].renderer().symbol().setColor(QColor(KLEUR))
    lagen["a"].setReadOnly(alleen_lezen)
    lagen["a"].setCustomProperty("meting/id", lagen["a"].id())
    project.setDirty(False)
    return lagen


def project_dicht():
    QgsProject.instance().clear()
    log_af()


# -- de stand van een laag en van het bestand ----------------------------------------------------------------


def stand(laag):
    uit = {"geldig": laag.isValid(), "featureCount": laag.featureCount()}
    try:
        rijen = list(laag.getFeatures())
        uit["gelezen"] = len(rijen)
        uit["versies"] = (
            sorted({str(f["versie"]) for f in rijen}) if laag.fields().indexOf("versie") >= 0 else "geen kolom versie"
        )
    except Exception as fout:  # noqa: BLE001 - de meting wil elke fout zien
        uit["gelezen"] = fouttekst(fout)
    uit["velden"] = [f"{v.name()}:{v.typeName()}" for v in laag.fields()]
    if laag.isSpatial():
        uit["ruimtelijk_nieuw_vlak"] = sum(1 for _ in laag.getFeatures(QgsFeatureRequest().setFilterRect(NIEUW_VLAK)))
        e = laag.extent()
        uit["extent"] = [round(e.xMinimum()), round(e.yMinimum()), round(e.xMaximum()), round(e.yMaximum())]
    return uit


def kenmerken(laag):
    """Wat na herladen gelijk moet zijn gebleven."""
    groep = QgsProject.instance().layerTreeRoot().findLayer(laag.id())
    ouder = groep.parent() if groep is not None else None
    symbool = laag.renderer().symbol() if laag.renderer() is not None and hasattr(laag.renderer(), "symbol") else None
    return {
        "id_gelijk": laag.id() == laag.customProperty("meting/id"),
        "naam": laag.name(),
        "filter": laag.subsetString(),
        "kleur": symbool.color().name() if symbool is not None else None,
        "alleen_lezen": laag.readOnly(),
        "groep": ouder.name() if ouder is not None else None,
        "plek": ouder.children().index(groep) if ouder is not None else None,
        "soort": laag.wkbType().name if hasattr(laag.wkbType(), "name") else int(laag.wkbType()),
    }


def kopie_laag(laag):
    try:
        return sorted(f"{f['brontabel']}={f['gekopieerd_op']}/{f['rijen']}" for f in laag.getFeatures())
    except Exception as fout:  # noqa: BLE001
        return fouttekst(fout)


def teken(laag):
    """Tekent de laag zonder venster en telt de beeldpunten die niet wit zijn."""
    instelling = QgsMapSettings()
    instelling.setLayers([laag])
    instelling.setDestinationCrs(laag.crs())
    instelling.setExtent(ALLES)
    instelling.setOutputSize(QSize(204, 146))
    instelling.setBackgroundColor(QColor("#ffffff"))
    instelling.setFlag(Qgis.MapSettingsFlag.Antialiasing, False)
    taak = QgsMapRendererSequentialJob(instelling)
    taak.start()
    taak.waitForFinished()
    beeld = taak.renderedImage()
    wit = QColor("#ffffff").rgb()
    gekleurd = sum(1 for x in range(beeld.width()) for y in range(beeld.height()) if beeld.pixel(x, y) != wit)
    boven = sum(1 for x in range(beeld.width()) for y in range(20) if beeld.pixel(x, y) != wit)
    return {"beeldpunten": gekleurd, "in_nieuw_vlak": boven, "fouten": len(taak.errors())}


def boekhouding(pad, tabel):
    """De tabel en zijn aanbouwtabel zoals het bestand ze kent, gelezen met sqlite3 buiten QGIS en GDAL om."""
    namen = (tabel, tabel + AANBOUW)
    uit = {}
    try:
        db = sqlite3.connect(f"file:{pad}?mode=ro", uri=True)
    except sqlite3.Error as fout:
        return {"fout": fouttekst(fout)}

    def vraag(sql, *waarden):
        try:
            return db.execute(sql, waarden).fetchall()
        except sqlite3.Error as fout:
            return fouttekst(fout)

    try:
        for naam, sleutel in zip(namen, ("rijen", "aanbouw_rijen")):
            bestaat = vraag("SELECT count(*) FROM sqlite_master WHERE type = 'table' AND name = ?", naam)
            uit[sleutel] = vraag(f'SELECT count(*) FROM "{naam}"')[0][0] if bestaat == [(1,)] else None
        kolommen = vraag(f'PRAGMA table_info("{tabel}")')
        uit["kolommen"] = [f"{k[1]}:{k[2]}" for k in kolommen] if isinstance(kolommen, list) else kolommen
        uit["motomo_kopie"] = vraag(
            "SELECT gekopieerd_op, bron_bijgewerkt, rijen FROM motomo_kopie WHERE brontabel = ?", tabel
        )
        uit["gpkg_contents"] = vraag(
            "SELECT table_name, data_type, round(min_y), round(max_y) FROM gpkg_contents WHERE table_name IN (?, ?) ORDER BY 1",
            *namen,
        )
        uit["gpkg_geometry_columns"] = vraag(
            "SELECT table_name, column_name, geometry_type_name, srs_id FROM gpkg_geometry_columns WHERE table_name IN (?, ?) ORDER BY 1",
            *namen,
        )
        uit["gpkg_ogr_contents"] = vraag(
            "SELECT table_name, feature_count FROM gpkg_ogr_contents WHERE table_name IN (?, ?) ORDER BY 1", *namen
        )
        uit["gpkg_extensions"] = vraag(
            "SELECT table_name, column_name, extension_name FROM gpkg_extensions WHERE table_name IN (?, ?) ORDER BY 1",
            *namen,
        )
        meester = vraag("SELECT type, name, tbl_name FROM sqlite_master ORDER BY type, name")
        hoort = [
            f"{soort}:{naam}"
            for soort, naam, bij in meester
            if bij in namen or any(naam.startswith(f"rtree_{n}_") or bij.startswith(f"rtree_{n}_") for n in namen)
        ]
        uit["sqlite_master"] = hoort
        uit["resten_van_aanbouw"] = [regel for regel in hoort if AANBOUW in regel]
        if f"table:rtree_{tabel}_geometrie" in hoort:
            rtree = vraag(f'SELECT count(*) FROM "rtree_{tabel}_geometrie"')
            uit["rtree_rijen"] = rtree[0][0] if isinstance(rtree, list) else rtree
        uit["integrity_check"] = vraag("PRAGMA integrity_check")
        uit["journal_mode"] = vraag("PRAGMA journal_mode")
        uit["pagina's"] = [vraag("PRAGMA page_count")[0][0], vraag("PRAGMA freelist_count")[0][0]]
    finally:
        db.close()
    uit["bestanden"] = sorted(
        n[len(os.path.basename(pad)) :] or "."
        for n in os.listdir(os.path.dirname(pad))
        if n.startswith(os.path.basename(pad))
    )
    uit["bytes"] = os.path.getsize(pad)
    return uit


# -- aanbouw en wissel -------------------------------------------------------------------------------------


def brontabel(tabel, wijze):
    return "a_zelfde" if tabel == "a" and wijze == "vullen-zelfde" else tabel


def aanbouw(pad, tabel, wijze, callback=None, opties=None):
    """De nieuwe inhoud als `<tabel>__motomo_nieuw` in hetzelfde bestand, zoals de kopietaak een tabel schrijft."""
    t0 = time.monotonic()
    uit = {}
    bron = gdal.OpenEx(os.path.join(os.path.dirname(pad), "bron.gpkg"), gdal.OF_VECTOR)
    try:
        doel = gdal.VectorTranslate(
            pad,
            bron,
            options=opties or [],
            format="GPKG",
            accessMode="update",
            layerName=tabel + AANBOUW,
            layers=[brontabel(tabel, wijze)],
            callback=callback,
        )
        uit["ok"] = doel is not None
        doel = None
    except Exception as fout:  # noqa: BLE001
        uit.update(ok=False, fout=fouttekst(fout))
    uit["s"] = round(time.monotonic() - t0, 2)
    return uit


def _kolommen(pad, tabel):
    db = sqlite3.connect(f"file:{pad}?mode=ro", uri=True)
    try:
        return {rij[1]: rij[2] for rij in db.execute(f'PRAGMA table_info("{tabel}")')}
    finally:
        db.close()


def _vullen_sql(pad, tabel):
    oud, nieuw = _kolommen(pad, tabel), _kolommen(pad, tabel + AANBOUW)
    weg = [k for k in oud if k not in nieuw or oud[k] != nieuw[k]]
    bij = [k for k in nieuw if k not in oud or oud[k] != nieuw[k]]
    lijst = ", ".join(f'"{k}"' for k in nieuw)
    sql = [f'ALTER TABLE "{tabel}" DROP COLUMN "{k}"' for k in weg]
    sql += [f'ALTER TABLE "{tabel}" ADD COLUMN "{k}" {nieuw[k]}' for k in bij]
    sql += [
        f'DELETE FROM "{tabel}"',
        f'INSERT INTO "{tabel}" ({lijst}) SELECT {lijst} FROM "{tabel}{AANBOUW}"',
        "UPDATE gpkg_contents SET (min_x, min_y, max_x, max_y, last_change) = "
        f"(SELECT min_x, min_y, max_x, max_y, last_change FROM gpkg_contents WHERE table_name = '{tabel}{AANBOUW}') WHERE table_name = '{tabel}'",
        f'DROP TABLE "{tabel}{AANBOUW}"',
    ]
    return sql


def wissel(pad, tabel, wijze, api="sql", einde="commit", rijen=NIEUW):
    """Eén poging. Geeft of het lukte, in welke fase het misging en hoe lang het duurde."""
    t0 = time.monotonic()
    uit = {"ok": False}
    fase = "openen"
    ds = None
    try:
        if wijze.startswith("vullen"):
            opdrachten = _vullen_sql(pad, tabel)
        else:
            opdrachten = [f'DROP TABLE "{tabel}"', f'ALTER TABLE "{tabel}{AANBOUW}" RENAME TO "{tabel}"']
        ds = gdal.OpenEx(pad, gdal.OF_VECTOR | gdal.OF_UPDATE)
        fase = "StartTransaction"
        ds.StartTransaction()
        if api == "api":
            fase = "DeleteLayer"
            ds.DeleteLayer(next(i for i in range(ds.GetLayerCount()) if ds.GetLayer(i).GetName() == tabel))
            fase = "Rename"
            ds.GetLayerByName(tabel + AANBOUW).Rename(tabel)
        else:
            for sql in opdrachten:
                fase = sql.split('"')[0].strip() if '"' in sql else sql.split(" SET")[0]
                ds.ExecuteSQL(sql)
        fase = "UPDATE motomo_kopie"
        ds.ExecuteSQL(
            f"UPDATE motomo_kopie SET gekopieerd_op = '{NIEUW_STEMPEL}', bron_bijgewerkt = '{NIEUW_STEMPEL}', rijen = {rijen} WHERE brontabel = '{tabel}'"
        )
        if einde == "commit":
            fase = "CommitTransaction"
            ds.CommitTransaction()
        else:
            fase = "RollbackTransaction"
            ds.RollbackTransaction()
        fase = "sluiten"
        ds = None
        uit["ok"] = True
    except Exception as fout:  # noqa: BLE001
        uit.update(fase=fase, fout=fouttekst(fout))
        if ds is not None:
            try:
                ds.RollbackTransaction()
                uit["teruggedraaid"] = True
            except Exception as rest:  # noqa: BLE001
                uit["teruggedraaid"] = fouttekst(rest)
            try:
                ds = None
            except Exception as rest:  # noqa: BLE001
                uit["sluiten"] = fouttekst(rest)
    uit["s"] = round(time.monotonic() - t0, 2)
    return uit


def gooi_aanbouw_weg(pad, tabel):
    try:
        ds = gdal.OpenEx(pad, gdal.OF_VECTOR | gdal.OF_UPDATE)
        if ds.GetLayerByName(tabel + AANBOUW) is None:
            ds = None
            return "er is geen aanbouwtabel"
        ds.ExecuteSQL(f'DROP TABLE "{tabel}{AANBOUW}"')
        ds = None
        return True
    except Exception as fout:  # noqa: BLE001
        return fouttekst(fout)


HERLAAD = {
    "reload": lambda laag: laag.reload(),
    "reloadData": lambda laag: laag.dataProvider().reloadData(),
    "setDataSource": lambda laag: laag.setDataSource(laag.source(), laag.name(), "ogr"),
}


# -- de punten ---------------------------------------------------------------------------------------------


def punt1(werk):
    """Commit, rollback en een afgebroken kopie: wat staat er daarna in het bestand."""
    for wijze in WIJZEN:
        for einde in ("commit", "rollback"):
            pad = vers(werk, f"p1-{wijze}-{einde}")
            project_op(pad)
            uit = {"punt": 1, "geval": einde, "wijze": wijze, "voor": boekhouding(pad, "a")}
            uit["aanbouw"] = aanbouw(pad, "a", wijze)
            uit["na_aanbouw"] = boekhouding(pad, "a")
            uit["wissel"] = wissel(pad, "a", wijze, einde=einde)
            uit["na_wissel"] = boekhouding(pad, "a")
            if einde == "rollback":
                uit["aanbouw_weggooien"] = gooi_aanbouw_weg(pad, "a")
                uit["na_weggooien"] = boekhouding(pad, "a")
            uit["log"] = log_af()
            project_dicht()
            meld(**uit)
    # Afgebroken door de callback, in één transactie (de standaard van GDAL: 100.000 rijen) en in delen van 1.000 rijen.
    for geval, opties in (
        ("afgebroken VectorTranslate", []),
        ("afgebroken VectorTranslate, per 1.000 rijen vastgelegd", ["-gt", "1000"]),
    ):
        pad = vers(werk, f"p1-afgebroken-{len(opties)}")
        project_op(pad)
        uit = {"punt": 1, "geval": geval, "wijze": "n.v.t."}
        uit["aanbouw"] = aanbouw(
            pad, "a", "hernoemen", callback=lambda deel, _tekst, _data: 0 if deel >= 0.5 else 1, opties=opties
        )
        uit["na_afbreken"] = boekhouding(pad, "a")
        uit["aanbouw_weggooien"] = gooi_aanbouw_weg(pad, "a")
        uit["na_weggooien"] = boekhouding(pad, "a")
        uit["log"] = log_af()
        project_dicht()
        meld(**uit)


def punt2(werk):
    """De open laag na de wissel, met elk van de drie herlaadwijzen."""
    for wijze in WIJZEN:
        for herlaad, doe in HERLAAD.items():
            pad = vers(werk, f"p2-{wijze}-{herlaad}")
            lagen = project_op(pad)
            a, a2, k = lagen["a"], lagen["a2"], lagen["k"]
            project = QgsProject.instance()
            uit = {"punt": 2, "wijze": wijze, "herlaad": herlaad}
            uit["voor"] = {
                "a": stand(a),
                "kenmerken": kenmerken(a),
                "a2": stand(a2),
                "k": kopie_laag(k),
                "tekening": teken(a),
            }
            project.setDirty(False)
            uit["aanbouw"] = aanbouw(pad, "a", wijze)
            uit["wissel"] = wissel(pad, "a", wijze)
            uit["dirty_na_wissel"] = project.isDirty()
            uit["zonder_herladen"] = {"a": stand(a), "a2": stand(a2), "k": kopie_laag(k), "tekening": teken(a)}
            uit["log_zonder_herladen"] = log_af()
            t0 = time.monotonic()
            for laag in (a, a2, k):
                doe(laag)
            uit["herladen_s"] = round(time.monotonic() - t0, 3)
            uit["dirty_na_herladen"] = project.isDirty()
            uit["na"] = {
                "a": stand(a),
                "kenmerken": kenmerken(a),
                "a2": stand(a2),
                "k": kopie_laag(k),
                "tekening": teken(a),
            }
            uit["b_na"] = stand(lagen["b"])
            uit["log"] = log_af()
            uit["bestand"] = boekhouding(pad, "a")["integrity_check"]
            project_dicht()
            meld(**uit)


def _lees_rest(lezer, al):
    uit = {"al_gelezen": al}
    versies = set()
    rest = 0
    try:
        for rij in lezer:
            rest += 1
            versies.add(str(rij["versie"]))
    except Exception as fout:  # noqa: BLE001
        uit["fout"] = fouttekst(fout)
    uit.update(daarna_gelezen=rest, versies_daarna=sorted(versies))
    return uit


def punt3(werk):
    """Een lezer die halverwege is, en een lezer die een leesslot houdt."""
    for wijze in WIJZEN:
        # a. een iterator van QGIS halverwege, gewoon en terwijl een andere laag in bewerking is (WAL)
        for geval in ("iterator van QGIS", "iterator van QGIS, bestand in WAL"):
            pad = vers(werk, f"p3-{wijze}-{'wal' if 'WAL' in geval else 'qgis'}")
            lagen = project_op(pad)
            a = lagen["a"]
            uit = {"punt": 3, "geval": geval, "wijze": wijze, "verwacht_zonder_wissel": a.featureCount()}
            if "WAL" in geval:
                lagen["b"].startEditing()
                lagen["b"].changeAttributeValue(
                    next(lagen["b"].getFeatures()).id(), lagen["b"].fields().indexOf("versie"), 9
                )
            uit["journal_mode"] = boekhouding(pad, "a")["journal_mode"]
            uit["aanbouw"] = aanbouw(pad, "a", wijze)
            lezer = a.getFeatures()
            for _ in range(100):
                next(lezer)
            uit["wissel"] = wissel(pad, "a", wijze)
            uit["lezer"] = _lees_rest(lezer, 100)
            uit["log_lezer"] = log_af()
            a.reload()
            uit["na_reload"] = stand(a)
            if "WAL" in geval:
                uit["b_opslaan"] = lagen["b"].commitChanges()
            uit["bestand"] = boekhouding(pad, "a")
            uit["log"] = log_af()
            project_dicht()
            meld(**uit)
        # b. een leesslot van een andere verbinding: GDAL (alleen-lezen, halverwege de tabel) en sqlite3 (open transactie)
        for houder in ("GDAL", "sqlite3"):
            pad = vers(werk, f"p3-{wijze}-slot-{houder}")
            project_op(pad)
            uit = {"punt": 3, "geval": f"leesslot van {houder}", "wijze": wijze}
            uit["aanbouw_zonder_slot"] = aanbouw(pad, "a", wijze)
            if houder == "GDAL":
                ander = gdal.OpenEx(pad, gdal.OF_VECTOR)
                tabel = ander.GetLayerByName("a")
                tabel.ResetReading()
                for _ in range(100):
                    tabel.GetNextFeature()
            else:
                ander = sqlite3.connect(pad, isolation_level=None)
                ander.execute("BEGIN")
                cursor = ander.execute('SELECT * FROM "a"')
                cursor.fetchmany(100)
            uit["wissel_onder_slot"] = wissel(pad, "a", wijze)
            uit["na_mislukte_wissel"] = boekhouding(pad, "a")
            if houder == "GDAL":
                rest = 0
                try:
                    while tabel.GetNextFeature() is not None:
                        rest += 1
                    uit["houder_las_nog"] = rest
                except Exception as fout:  # noqa: BLE001
                    uit["houder_las_nog"] = f"{rest}, dan {fouttekst(fout)}"
                tabel = ander = None
            else:
                try:
                    uit["houder_las_nog"] = len(cursor.fetchall())
                except sqlite3.Error as fout:
                    uit["houder_las_nog"] = fouttekst(fout)
                ander.execute("COMMIT")
                ander.close()
            uit["wissel_na_loslaten"] = wissel(pad, "a", wijze)
            uit["bestand"] = boekhouding(pad, "a")
            uit["log"] = log_af()
            project_dicht()
            meld(**uit)
    # c. de aanbouwtabel schrijven terwijl een andere verbinding een leesslot houdt
    pad = vers(werk, "p3-aanbouw-onder-slot")
    project_op(pad)
    ander = sqlite3.connect(pad, isolation_level=None)
    ander.execute("BEGIN")
    ander.execute('SELECT * FROM "a"').fetchmany(100)
    uit = {"punt": 3, "geval": "aanbouw schrijven onder een leesslot van sqlite3", "wijze": "n.v.t."}
    uit["aanbouw_onder_slot"] = aanbouw(pad, "a", "hernoemen")
    ander.execute("COMMIT")
    ander.close()
    uit["bestand"] = boekhouding(pad, "a")
    uit["aanbouw_weggooien"] = gooi_aanbouw_weg(pad, "a")
    uit["log"] = log_af()
    project_dicht()
    meld(**uit)


def punt4(werk):
    """Een laag in bewerking met een niet-opgeslagen wijziging, op de gewisselde tabel en op een andere."""
    for wijze in WIJZEN:
        for op in ("a", "b"):
            pad = vers(werk, f"p4-{wijze}-{op}")
            lagen = project_op(pad, alleen_lezen=False)
            laag = lagen[op]
            uit = {"punt": 4, "geval": f"bewerking op {op}", "wijze": wijze}
            uit["startEditing"] = laag.startEditing()
            fid = next(laag.getFeatures()).id()
            uit["gewijzigd"] = laag.changeAttributeValue(fid, laag.fields().indexOf("soort"), 2)
            uit["journal_mode"] = boekhouding(pad, "a")["journal_mode"]
            uit["aanbouw"] = aanbouw(pad, "a", wijze)
            uit["wissel"] = wissel(pad, "a", wijze)
            uit["na_wissel"] = boekhouding(pad, "a")
            uit["log_wissel"] = log_af()
            uit["opslaan"] = laag.commitChanges()
            uit["opslaan_fouten"] = [schoon(f) for f in laag.commitErrors()]
            uit["nog_in_bewerking"] = laag.isEditable()
            if laag.isEditable():
                laag.rollBack()
            db = sqlite3.connect(f"file:{pad}?mode=ro", uri=True)
            try:
                uit["rij_in_bestand"] = db.execute(f'SELECT * FROM "{op}" WHERE fid = ?', (fid,)).fetchall()[0][2:]
            except (sqlite3.Error, IndexError) as fout:
                uit["rij_in_bestand"] = fouttekst(fout)
            db.close()
            lagen["a"].reload()
            uit["a_na_reload"] = stand(lagen["a"])
            uit["bestand"] = boekhouding(pad, "a")
            uit["log"] = log_af()
            project_dicht()
            uit["bestanden_na_sluiten"] = boekhouding(pad, "a")["bestanden"]
            meld(**uit)


def punt5(werk):
    """Een tabel zonder geometrie. (De tweede laag op `a` en de laag op `motomo_kopie` staan in punt 2.)"""
    for wijze in ("hernoemen", "vullen"):
        pad = vers(werk, f"p5-{wijze}")
        lagen = project_op(pad)
        t = lagen["t"]
        uit = {"punt": 5, "geval": "tabel zonder geometrie", "wijze": wijze, "voor": stand(t)}
        uit["aanbouw"] = aanbouw(pad, "t", wijze)
        uit["wissel"] = wissel(pad, "t", wijze, rijen=80)
        uit["zonder_herladen"] = stand(t)
        for herlaad in ("reloadData", "reload", "setDataSource"):
            HERLAAD[herlaad](t)
            uit[f"na_{herlaad}"] = stand(t)
        uit["bestand"] = boekhouding(pad, "t")
        uit["log"] = log_af()
        project_dicht()
        meld(**uit)


def punt6(werk):
    """`DeleteLayer` en `OGRLayer.Rename` binnen `StartTransaction()` tegenover `ExecuteSQL` (punt 1)."""
    for einde in ("commit", "rollback"):
        pad = vers(werk, f"p6-{einde}")
        project_op(pad)
        ds = gdal.OpenEx(pad, gdal.OF_VECTOR | gdal.OF_UPDATE)
        uit = {"punt": 6, "geval": f"DeleteLayer en Rename, {einde}", "wijze": "hernoemen"}
        uit["kan"] = {
            "ODsCTransactions": bool(ds.TestCapability(ogr.ODsCTransactions)),
            "ODsCDeleteLayer": bool(ds.TestCapability(ogr.ODsCDeleteLayer)),
            "OLCRename": bool(ds.GetLayerByName("a").TestCapability("Rename")),
            "heeft_Rename": hasattr(ogr.Layer, "Rename"),
        }
        ds = None
        uit["aanbouw"] = aanbouw(pad, "a", "hernoemen")
        uit["wissel"] = wissel(pad, "a", "hernoemen", api="api", einde=einde)
        uit["na_wissel"] = boekhouding(pad, "a")
        lagen = project_op(pad)
        uit["vers_geopend"] = stand(lagen["a"])
        uit["log"] = log_af()
        project_dicht()
        meld(**uit)


def punt7(werk):
    """De bestandsgrootte na drie verversingen achter elkaar."""
    for wijze in WIJZEN:
        pad = vers(werk, f"p7-{wijze}")
        project_op(pad)
        begin = boekhouding(pad, "a")
        uit = {"punt": 7, "wijze": wijze, "begin": [begin["bytes"], begin["pagina's"]], "rondes": []}
        for _ in range(3):
            bouw = aanbouw(pad, "a", wijze)
            tussen = boekhouding(pad, "a")
            gewisseld = wissel(pad, "a", wijze)
            na = boekhouding(pad, "a")
            uit["rondes"].append(
                {
                    "aanbouw_s": bouw["s"],
                    "wissel_ok": gewisseld["ok"],
                    "wissel_s": gewisseld["s"],
                    "met_aanbouw": [tussen["bytes"], tussen["pagina's"]],
                    "na": [na["bytes"], na["pagina's"]],
                    "rijen": na["rijen"],
                    "integrity_check": na["integrity_check"],
                }
            )
        uit["log"] = log_af()
        project_dicht()
        meld(**uit)


PUNTEN = {"1": punt1, "2": punt2, "3": punt3, "4": punt4, "5": punt5, "6": punt6, "7": punt7}

if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    app = QgsApplication([], True)
    app.initQgis()
    QgsApplication.messageLog().messageReceived.connect(_ontvang)
    WERKMAP = os.path.abspath(sys.argv[1])
    os.makedirs(WERKMAP, exist_ok=True)
    maak_fixtures(WERKMAP)
    for punt in sys.argv[2:] or sorted(PUNTEN):
        try:
            PUNTEN[punt](WERKMAP)
        except Exception as fout:  # noqa: BLE001 - een punt dat omvalt houdt de andere niet tegen
            meld(punt=int(punt), omgevallen=fouttekst(fout))
            project_dicht()
    app.exitQgis()
