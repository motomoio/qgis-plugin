#!/usr/bin/env python3
# ruff: noqa: E501 - de SQL en de uitvoerregels van deze meting staan op één regel
"""Meting voor stap 4, offline werken met een lokale kopie (motomoio/core#4837).

Draait zonder venster (QT_QPA_PLATFORM=offscreen) met de Python van een QGIS-app of in qgis/qgis:<versie>:

  meet-kopie.py kopie   <tabel> <geomkolom> <sleutel> <uitmap> [<soort>]   # punt 1: tijd, grootte, eventloop
  meet-kopie.py alles   <uitmap>                                           # punt 1: elke tabel van motomo_data
  meet-kopie.py vervang <uitmap>                                           # punt 2: tabel vervangen onder een open laag
  meet-kopie.py trouw   <tabel> <geomkolom> <sleutel> <uitmap>             # punt 3: geometrie en kolomtypes
  meet-kopie.py filters <uitmap>                                           # punt 3: laagfilters (tabel filterproef)
  meet-kopie.py lees    <tabel> <geomkolom> <sleutel> <seconden>           # punt 4: een leesvraag die open blijft
  meet-kopie.py open    <tabel> <geomkolom> <sleutel> <seconden>           # punt 4: een open laag waar niets op leest

De database komt uit MEET_HOST, MEET_POORT, MEET_DB, MEET_GEBRUIKER, MEET_WACHTWOORD en MEET_SSL. Elke uitkomst is
één JSON-regel op stdout; het wachtwoord komt nergens in de uitvoer.
"""

import json
import os
import sqlite3
import sys
import time

from qgis.core import (
    Qgis,
    QgsApplication,
    QgsCoordinateTransformContext,
    QgsFeature,
    QgsGeometry,
    QgsProject,
    QgsProviderRegistry,
    QgsTask,
    QgsVectorFileWriter,
    QgsVectorFileWriterTask,
    QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.PyQt.QtCore import QEventLoop, QTimer
from qgis.PyQt.QtWidgets import QSpinBox

SCHEMA = "motomo_data"
# geometrytype() van PostGIS naar de naam die QGIS in `type=` verwacht.
SOORTEN = {
    "POINT": "Point",
    "MULTIPOINT": "MultiPoint",
    "LINESTRING": "LineString",
    "MULTILINESTRING": "MultiLineString",
    "POLYGON": "Polygon",
    "MULTIPOLYGON": "MultiPolygon",
    "CIRCULARSTRING": "CircularString",
    "COMPOUNDCURVE": "CompoundCurve",
    "CURVEPOLYGON": "CurvePolygon",
    "MULTICURVE": "MultiCurve",
    "MULTISURFACE": "MultiSurface",
}


def meld(**velden):
    print(json.dumps({"qgis": Qgis.QGIS_VERSION, **velden}, ensure_ascii=False, default=str), flush=True)


def enum(klasse, groep, naam):
    """Een enum-waarde die in PyQt5 op de klasse en in PyQt6 in de groep staat."""
    g = getattr(klasse, groep, None)
    return getattr(g, naam) if g is not None and hasattr(g, naam) else getattr(klasse, naam)


def aanhaal(tekst):
    return "'" + tekst.replace("\\", "\\\\").replace("'", "\\'") + "'"


def verbinding():
    e = os.environ
    return (
        f"dbname={aanhaal(e['MEET_DB'])} host={e['MEET_HOST']} port={e.get('MEET_POORT', '5432')} "
        f"user={aanhaal(e['MEET_GEBRUIKER'])} password={aanhaal(e['MEET_WACHTWOORD'])} sslmode={e.get('MEET_SSL', 'disable')}"
    )


def bron(tabel, geom, sleutel, soort="", sql=""):
    naam = '"' + tabel.replace('"', '""') + '"'
    deel = f"{verbinding()} key={aanhaal(sleutel)}"
    if geom:
        deel += " srid=4326" + (f" type={soort}" if soort else "")
    deel += f' table="{SCHEMA}".{naam}' + (f" ({geom})" if geom else "")
    return deel + (f" sql={sql}" if sql else "")


def opnieuw(werk, pogingen=20):
    """Een tunnel naar de database kan wegvallen; wacht tot hij terug is."""
    for _ in range(pogingen):
        try:
            uit = werk()
            if uit is not None:
                return uit
        except Exception:  # noqa: BLE001 - de foutmelding van QGIS bevat het wachtwoord; die tonen we nooit
            pass
        time.sleep(1.5)
    raise SystemExit("geen verbinding met de database")


def vraag(sql):
    meta = QgsProviderRegistry.instance().providerMetadata("postgres")
    return opnieuw(lambda: meta.createConnection(verbinding(), {}).executeSql(sql))


def postgis_laag(uri, naam):
    def open_laag():
        laag = QgsVectorLayer(uri, naam, "postgres")
        return laag if laag.isValid() else None

    return opnieuw(open_laag) if os.environ.get("MEET_TUNNEL") == "ja" else QgsVectorLayer(uri, naam, "postgres")


def soorten(tabel, geom):
    rijen = vraag(
        f'SELECT geometrytype("{geom}"), count(*) FROM "{SCHEMA}"."{tabel}" WHERE "{geom}" IS NOT NULL GROUP BY 1 ORDER BY 1'
    )
    return {r[0]: int(r[1]) for r in rijen}


def zonder_geometrievelden(laag):
    """De andere geometriekolommen van de tabel zijn in QGIS kenmerken van het type `geometry`; de schrijver weigert die."""
    return [i for i, v in enumerate(laag.fields()) if v.typeName() != "geometry"]


def opties(laagnaam, actie=None, soort=None, laag=None):
    o = QgsVectorFileWriter.SaveVectorOptions()
    o.driverName = "GPKG"
    o.layerName = laagnaam
    if laag is not None and os.environ.get("MEET_ALLE_VELDEN") != "ja":
        o.attributes = zonder_geometrievelden(laag)
    if actie:
        o.actionOnExistingFile = enum(QgsVectorFileWriter, "ActionOnExistingFile", actie)
    if soort is not None:
        o.overrideGeometryType = soort
    return o


def schrijf(laag, pad, laagnaam, actie=None, soort=None):
    uit = QgsVectorFileWriter.writeAsVectorFormatV3(
        laag, pad, QgsCoordinateTransformContext(), opties(laagnaam, actie, soort, laag)
    )
    return uit[0] == enum(QgsVectorFileWriter, "WriterError", "NoError"), str(uit[1])


def gdal_kopie(tabel, geom, pad, laagnaam):
    """Dezelfde kopie zonder de schrijver van QGIS: GDAL leest PostGIS en schrijft het GeoPackage (ogr2ogr)."""
    from osgeo import gdal

    gdal.UseExceptions()
    kolommen = [
        r[0]
        for r in vraag(
            f'SELECT a.attname FROM pg_attribute a WHERE a.attrelid = \'"{SCHEMA}"."{tabel}"\'::regclass AND a.attnum > 0 AND NOT a.attisdropped '
            "AND a.atttypid <> 'geometry'::regtype ORDER BY a.attnum"
        )
    ]
    velden = ", ".join('"' + k.replace('"', '""') + '"' for k in kolommen + ([geom] if geom else []))
    args = ["-f", "GPKG", "-nln", laagnaam, "-sql", f'SELECT {velden} FROM "{SCHEMA}"."{tabel}"']
    if os.path.exists(pad):
        args += ["-update", "-overwrite"]
    gdal.VectorTranslate(pad, "PG:" + verbinding(), options=gdal.VectorTranslateOptions(options=args))
    return True, ""


class GdalTaak(QgsTask):
    def __init__(self, tabel, geom, pad):
        super().__init__("kopie")
        self.tabel, self.geom, self.pad, self.uitkomst = tabel, geom, pad, None

    def run(self):
        try:
            self.uitkomst = gdal_kopie(self.tabel, self.geom, self.pad, self.tabel)
        except Exception as fout:  # noqa: BLE001
            self.uitkomst = (False, str(fout))
        return self.uitkomst[0]


def gpkg(pad, laagnaam, soort=""):
    return QgsVectorLayer(f"{pad}|layername={laagnaam}" + (f"|geometrytype={soort}" if soort else ""), laagnaam, "ogr")


def soortnaam(laag):
    return QgsWkbTypes.displayString(laag.wkbType())


class Hartslag:
    """Meet of de eventloop doorloopt: een C++-slot telt de tikken, een Python-slot meet de gaten (heeft de GIL nodig)."""

    STAP_MS = 20

    def __init__(self):
        self.teller = QSpinBox()
        self.teller.setMaximum(2_000_000_000)
        self.cpp = QTimer()
        self.cpp.setInterval(self.STAP_MS)
        self.cpp.timeout.connect(self.teller.stepUp)
        self.py = QTimer()
        self.py.setInterval(self.STAP_MS)
        self.py.timeout.connect(self._tik)
        self.gaten = []
        self.vorige = None

    def _tik(self):
        nu = time.monotonic()
        if self.vorige is not None:
            self.gaten.append(nu - self.vorige)
        self.vorige = nu

    def start(self):
        self.t0 = self.vorige = time.monotonic()
        self.cpp.start()
        self.py.start()

    def stop(self):
        duur = time.monotonic() - self.t0
        self.cpp.stop()
        self.py.stop()
        verwacht = max(1, int(duur * 1000 / self.STAP_MS))
        gaten = sorted(self.gaten) or [duur]
        return {
            "duur_s": round(duur, 2),
            "cpp_tikken_deel": round(self.teller.value() / verwacht, 3),
            "py_grootste_gat_ms": round(gaten[-1] * 1000),
            "py_gat_p99_ms": round(gaten[int(len(gaten) * 0.99) - 1] * 1000),
            "py_tikken_deel": round(len(self.gaten) / verwacht, 3),
        }


class PythonTaak(QgsTask):
    """De schrijver van QGIS, aangeroepen vanuit een taak in Python (zoals een plugin het zonder C++-taak zou doen)."""

    def __init__(self, uri, pad, laagnaam):
        super().__init__("kopie")
        self.uri, self.pad, self.laagnaam, self.uitkomst = uri, pad, laagnaam, None

    def run(self):
        laag = postgis_laag(self.uri, "k")
        self.uitkomst = schrijf(laag, self.pad, self.laagnaam)
        return self.uitkomst[0]


def draai(taak):
    lus = QEventLoop()
    taak.taskCompleted.connect(lus.quit)
    taak.taskTerminated.connect(lus.quit)
    hart = Hartslag()
    hart.start()
    QgsApplication.taskManager().addTask(taak)
    lus.exec()
    return hart.stop()


def kopie(tabel, geom, sleutel, uit, soort=""):
    uri = bron(tabel, geom, sleutel, soort)
    for wijze in ("cpp-taak", "python-taak", "gdal-taak"):
        pad = os.path.join(uit, f"{tabel}-{wijze}.gpkg")
        if os.path.exists(pad):
            os.remove(pad)
        t0 = time.monotonic()
        laag = postgis_laag(uri, tabel)
        openen = time.monotonic() - t0
        if not laag.isValid():
            meld(stap="kopie", tabel=tabel, wijze=wijze, fout="laag ongeldig")
            return
        fouten = []
        if wijze == "cpp-taak":
            taak = QgsVectorFileWriterTask(laag, pad, opties(tabel, laag=laag))
            taak.errorOccurred.connect(lambda code, tekst, fouten=fouten: fouten.append(tekst))
        elif wijze == "python-taak":
            taak = PythonTaak(uri, pad, tabel)
        else:
            taak = GdalTaak(tabel, geom, pad)
        hart = draai(taak)
        if wijze != "cpp-taak" and taak.uitkomst and not taak.uitkomst[0]:
            fouten.append(taak.uitkomst[1])
        doel = gpkg(pad, tabel)
        meld(
            stap="kopie",
            tabel=tabel,
            wijze=wijze,
            soort=soortnaam(laag),
            openen_s=round(openen, 2),
            rijen_bron=laag.featureCount(),
            rijen_kopie=doel.featureCount() if doel.isValid() else None,
            bytes=os.path.getsize(pad) if os.path.exists(pad) else None,
            fouten=fouten,
            **hart,
        )


def alles(uit):
    """Elke tabel achter een serving view van motomo_data naar één GeoPackage, een laag per soort geometrie."""
    views = [
        r[0]
        for r in vraag(
            f"SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = '{SCHEMA}' AND c.relkind = 'v' ORDER BY 1"
        )
    ]
    pad = os.path.join(uit, "alles.gpkg")
    if os.path.exists(pad):
        os.remove(pad)
    totaal = time.monotonic()
    for view in views:
        kolommen = {
            r[0]: r[1]
            for r in vraag(
                f'SELECT a.attname, format_type(a.atttypid, a.atttypmod) FROM pg_attribute a WHERE a.attrelid = \'"{SCHEMA}"."{view}"\'::regclass AND a.attnum > 0'
            )
        }
        geom = "geometrie" if "geometrie" in kolommen else ""
        delen = vraag(
            "SELECT a.attname FROM pg_depend d JOIN pg_rewrite r ON r.oid = d.objid JOIN pg_class t ON t.oid = d.refobjid AND t.relkind = 'r' "
            "JOIN pg_index i ON i.indrelid = t.oid AND i.indisprimary JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = ANY (i.indkey) "
            f'WHERE r.ev_class = \'"{SCHEMA}"."{view}"\'::regclass GROUP BY a.attname, a.attnum ORDER BY a.attnum'
        )
        sleutel = ",".join(r[0] for r in delen) if delen else next(iter(kolommen))
        # Eén laag per familie (punt, lijn, vlak): QGIS geeft op `type=Polygon` ook de CurvePolygon-rijen, en andersom.
        families = {}
        for soort_pg in soorten(view, geom) if geom else {}:
            familie = (
                "vlak" if "POLYGON" in soort_pg or "SURFACE" in soort_pg else "punt" if "POINT" in soort_pg else "lijn"
            )
            if familie not in families or "CURVE" in soort_pg or "SURFACE" in soort_pg:
                families[familie] = soort_pg
        for soort_pg in families.values() if geom else [""]:
            soort = SOORTEN.get(soort_pg, "")
            laagnaam = view if len(families) < 2 else f"{view}_{soort.lower()}"
            laag = postgis_laag(bron(view, geom, sleutel, soort), laagnaam)
            if not laag.isValid():
                meld(stap="alles", laag=laagnaam, fout="laag ongeldig")
                continue
            fouten = []
            o = opties(laagnaam, "CreateOrOverwriteLayer" if os.path.exists(pad) else None, laag=laag)
            taak = QgsVectorFileWriterTask(laag, pad, o)
            taak.errorOccurred.connect(lambda code, tekst, fouten=fouten: fouten.append(tekst))
            hart = draai(taak)
            doel = gpkg(pad, laagnaam)
            meld(
                stap="alles",
                laag=laagnaam,
                soort=soortnaam(laag),
                rijen_bron=laag.featureCount(),
                rijen_kopie=doel.featureCount() if doel.isValid() else None,
                fouten=fouten,
                **hart,
            )
    meld(stap="alles-totaal", duur_s=round(time.monotonic() - totaal, 2), bytes=os.path.getsize(pad), lagen=len(views))


def geheugenlaag(aantal, versie, extra=False):
    laag = QgsVectorLayer(
        "Polygon?crs=EPSG:4326&field=id:integer&field=versie:integer" + ("&field=extra:string" if extra else ""),
        "m",
        "memory",
    )
    rijen = []
    for i in range(aantal):
        f = QgsFeature(laag.fields())
        f.setAttributes([i, versie] + (["x"] if extra else []))
        x = 5 + i * 1e-5
        f.setGeometry(QgsGeometry.fromWkt(f"POLYGON(({x} 52, {x + 1e-5} 52, {x} 52.00001, {x} 52))"))
        rijen.append(f)
    laag.dataProvider().addFeatures(rijen)
    return laag


def stand(laag):
    try:
        versies = sorted({f["versie"] for f in laag.getFeatures()})
    except Exception as fout:  # noqa: BLE001 - de meting wil elke fout zien
        versies = f"fout: {fout}"
    return {
        "geldig": laag.isValid(),
        "rijen": laag.featureCount(),
        "versies": versies,
        "velden": [v.name() for v in laag.fields()],
    }


def vervang(uit):
    for houvast in ("geen", "iterator-open", "bewerksessie"):
        for wijze in ("tabel", "bestand"):
            pad = os.path.join(uit, f"vervang-{houvast}-{wijze}.gpkg")
            nieuw_pad = pad[:-5] + ".nieuw.gpkg"
            for rest in (pad, pad + "-wal", pad + "-shm", nieuw_pad):
                if os.path.exists(rest):
                    os.remove(rest)
            schrijf(geheugenlaag(5000, 1), pad, "a")
            schrijf(geheugenlaag(100, 1), pad, "b", "CreateOrOverwriteLayer")
            project = QgsProject.instance()
            a, b = gpkg(pad, "a"), gpkg(pad, "b")
            project.addMapLayers([a, b])
            uitkomst = {"stap": "vervang", "houvast": houvast, "wijze": wijze, "voor": stand(a)}
            lezer = None
            if houvast == "iterator-open":
                lezer = a.getFeatures()
                next(lezer)
            if houvast == "bewerksessie":
                a.startEditing()
                a.changeAttributeValue(next(a.getFeatures()).id(), a.fields().indexOf("versie"), 9)
            nieuw = geheugenlaag(7000, 2, extra=True)
            t0 = time.monotonic()
            try:
                if wijze == "tabel":
                    ok, tekst = schrijf(nieuw, pad, "a", "CreateOrOverwriteLayer")
                else:
                    ok, tekst = schrijf(nieuw, nieuw_pad, "a")
                    schrijf(geheugenlaag(100, 1), nieuw_pad, "b", "CreateOrOverwriteLayer")
                    os.replace(nieuw_pad, pad)
            except Exception as fout:  # noqa: BLE001
                ok, tekst = False, f"{type(fout).__name__}: {fout}"
            uitkomst.update(schrijven_ok=ok, schrijven_fout=tekst, schrijven_s=round(time.monotonic() - t0, 2))
            if lezer is not None:
                try:
                    uitkomst["open_lezer_las_nog"] = 1 + sum(1 for _ in lezer)
                except Exception as fout:  # noqa: BLE001
                    uitkomst["open_lezer_las_nog"] = f"fout: {fout}"
            if houvast == "bewerksessie":
                uitkomst["bewerking_opslaan_ok"] = a.commitChanges()
                uitkomst["bewerking_fouten"] = a.commitErrors()
            uitkomst["zonder_herladen"] = stand(a)
            a.dataProvider().reloadData()
            uitkomst["na_reloadData"] = stand(a)
            a.setDataSource(a.source(), a.name(), "ogr")
            uitkomst["na_setDataSource"] = stand(a)
            uitkomst["andere_laag_b"] = stand(b)
            uitkomst["vers_geopend"] = stand(gpkg(pad, "a"))
            project.removeAllMapLayers()
            db = sqlite3.connect(pad)
            try:
                uitkomst["integrity_check"] = db.execute("PRAGMA integrity_check").fetchone()[0]
                uitkomst["journal_mode"] = db.execute("PRAGMA journal_mode").fetchone()[0]
            except sqlite3.DatabaseError as fout:
                uitkomst["integrity_check"] = f"fout: {fout}"
            db.close()
            uitkomst["bestanden"] = sorted(n for n in os.listdir(uit) if n.startswith(os.path.basename(pad)))
            meld(**uitkomst)


def waarde(v):
    if hasattr(v, "isNull") and v.isNull():
        return None
    if hasattr(v, "toString"):
        return v.toString(enum(__import__("qgis.PyQt.QtCore", fromlist=["Qt"]).Qt, "DateFormat", "ISODateWithMs"))
    return v


def vergelijk(doel, sleutel, waarheid):
    """Elke geometrie in de kopie tegen ST_AsBinary uit de database, byte voor byte."""
    if not doel.isValid():
        return {"geldig": False}
    gelijk = ongelijk = bogen = 0
    voorbeeld = None
    sleutels = []
    for f in doel.getFeatures():
        g = f.geometry()
        sleutels.append(f[sleutel])
        if (None if g.isNull() else bytes(g.asWkb()).hex()) == waarheid.get(f[sleutel]):
            gelijk += 1
        else:
            ongelijk += 1
            voorbeeld = voorbeeld or {"sleutel": f[sleutel], "kopie": QgsWkbTypes.displayString(g.wkbType())}
        bogen += bool(not g.isNull() and g.constGet().hasCurvedSegments())
    return {
        "geldig": True,
        "soort": soortnaam(doel),
        "rijen": len(sleutels),
        "wkb_gelijk": gelijk,
        "wkb_ongelijk": ongelijk,
        "met_bogen": bogen,
        "voorbeeld_ongelijk": voorbeeld,
        "sleutels": sorted(sleutels) if len(sleutels) <= 10 else None,
    }


def trouw(tabel, geom, sleutel, uit):
    pad_qgis, pad_gdal = os.path.join(uit, f"trouw-{tabel}-qgis.gpkg"), os.path.join(uit, f"trouw-{tabel}-gdal.gpkg")
    for pad in (pad_qgis, pad_gdal):
        if os.path.exists(pad):
            os.remove(pad)
    kolommen = {
        r[0]: r[1]
        for r in vraag(
            f'SELECT a.attname, format_type(a.atttypid, a.atttypmod) FROM pg_attribute a WHERE a.attrelid = \'"{SCHEMA}"."{tabel}"\'::regclass AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum'
        )
    }
    per_soort = soorten(tabel, geom)
    waarheid = {
        r[0]: r[1]
        for r in vraag(
            f'SELECT "{sleutel}", encode(ST_AsBinary("{geom}", \'NDR\'), \'hex\') FROM "{SCHEMA}"."{tabel}" WHERE "{geom}" IS NOT NULL'
        )
    }
    met_bogen = int(vraag(f'SELECT count(*) FROM "{SCHEMA}"."{tabel}" WHERE ST_HasArc("{geom}")')[0][0])
    vraag("SELECT 1")  # de tunnel is er; een ongeldige laag hieronder komt dan van de gemengde geometrie
    zonder = QgsVectorLayer(bron(tabel, geom, sleutel), tabel, "postgres")
    meld(
        stap="trouw-bron",
        tabel=tabel,
        soorten_in_database=per_soort,
        met_bogen_in_database=met_bogen,
        postgis_laag_zonder_type={"geldig": zonder.isValid(), "soort": soortnaam(zonder) if zonder.isValid() else None},
    )

    # Route A: de schrijver van QGIS, een PostGIS-laag per `type=` naar een eigen tabel.
    for soort_pg in per_soort:
        soort = SOORTEN[soort_pg]
        laag = postgis_laag(bron(tabel, geom, sleutel, soort), tabel)
        eigen = f"{tabel}_{soort.lower()}"
        alle_velden = QgsVectorFileWriter.writeAsVectorFormatV3(
            laag, os.path.join(uit, "weg.gpkg"), QgsCoordinateTransformContext(), opties("weg")
        )
        ok, fout = schrijf(laag, pad_qgis, eigen, "CreateOrOverwriteLayer" if os.path.exists(pad_qgis) else None)
        meld(
            stap="trouw-qgis-schrijver",
            tabel=tabel,
            type_in_bron=soort,
            postgis_laag={"geldig": laag.isValid(), "soort": soortnaam(laag), "rijen": laag.featureCount()},
            schrijven_met_alle_velden=str(alle_velden[1]) or "ok",
            schrijven_zonder_geometrievelden=fout or "ok",
            kopie=vergelijk(gpkg(pad_qgis, eigen), sleutel, waarheid),
        )

    # Route B: GDAL schrijft de hele tabel in één keer; de laag per soort komt uit `|geometrytype=`.
    try:
        gdal_kopie(tabel, geom, pad_gdal, tabel)
        fout = None
    except Exception as e:  # noqa: BLE001
        fout = str(e)
    db = sqlite3.connect(pad_gdal)
    in_gpkg = db.execute(
        "SELECT geometry_type_name FROM gpkg_geometry_columns WHERE table_name = ?", (tabel,)
    ).fetchone()
    db.close()
    meta = QgsProviderRegistry.instance().providerMetadata("ogr")
    sublagen = [
        {
            "naam": d.name(),
            "soort": QgsWkbTypes.displayString(d.wkbType()),
            "rijen": d.featureCount(),
            "uri": d.uri().replace(uit, ""),
        }
        for d in meta.querySublayers(pad_gdal, enum(Qgis, "SublayerQueryFlag", "ResolveGeometryType"))
    ]
    meld(
        stap="trouw-gdal",
        tabel=tabel,
        fout=fout,
        gpkg_geometry_type=in_gpkg and in_gpkg[0],
        sublagen=sublagen,
        hele_tabel=vergelijk(gpkg(pad_gdal, tabel), sleutel, waarheid),
    )
    for soort_pg in per_soort:
        soort = SOORTEN[soort_pg]
        meld(
            stap="trouw-gdal-per-soort",
            tabel=tabel,
            geometrytype=soort,
            in_database=per_soort[soort_pg],
            kopie=vergelijk(gpkg(pad_gdal, tabel, soort), sleutel, waarheid),
        )

    # Kolomtypes: wat QGIS van de PostGIS-kolom maakt, wat er in het GeoPackage staat, en of de waarden gelijk terugkomen.
    laag = postgis_laag(bron(tabel, "", sleutel), tabel)
    schrijf(laag, pad_qgis, f"{tabel}_kenmerken", "CreateOrOverwriteLayer" if os.path.exists(pad_qgis) else None)
    doelen = {"qgis": gpkg(pad_qgis, f"{tabel}_kenmerken"), "gdal": gpkg(pad_gdal, tabel)}
    rijen = {k: {f[sleutel]: f for f in d.getFeatures()} for k, d in doelen.items()}
    types = {}
    for k, (pad, naam) in {"qgis": (pad_qgis, f"{tabel}_kenmerken"), "gdal": (pad_gdal, tabel)}.items():
        db = sqlite3.connect(pad)
        types[k] = {r[1]: r[2] for r in db.execute(f'PRAGMA table_info("{naam}")')}
        db.close()
    velden = []
    for naam, pg_type in kolommen.items():
        i_bron = laag.fields().indexOf(naam)
        veld = {
            "kolom": naam,
            "postgres": pg_type,
            "qgis_uit_postgis": laag.fields()[i_bron].typeName() if i_bron >= 0 else None,
        }
        for k, doel in doelen.items():
            i_kopie = doel.fields().indexOf(naam)
            veld[f"{k}_gpkg_kolom"] = types[k].get(naam)
            veld[f"{k}_qgis_leest"] = doel.fields()[i_kopie].typeName() if i_kopie >= 0 else None
            if i_bron >= 0 and i_kopie >= 0:
                ongelijk = 0
                voorbeeld = None
                for f in laag.getFeatures():
                    rij = rijen[k].get(f[sleutel])
                    a, b = waarde(f[naam]), waarde(rij[naam]) if rij is not None else "<rij mist>"
                    if a != b:
                        ongelijk += 1
                        voorbeeld = voorbeeld or {"bron": repr(a)[:60], "kopie": repr(b)[:60]}
                veld[f"{k}_waarden_ongelijk"] = ongelijk
                veld[f"{k}_voorbeeld"] = voorbeeld
        velden.append(veld)
    meld(stap="trouw-kolommen", tabel=tabel, rijen=laag.featureCount(), velden=velden)


FILTERS = [
    "\"naam\" = 'abc'",
    "\"naam\" = 'ABC'",
    "(\"naam\" <> 'O''Brien & <x> sql=y (z)' OR \"naam\" IS NULL)",
    "\"naam\" IN ('abc', 'def')",
    '("naam" NOT IN (\'abc\') OR "naam" IS NULL)',
    '"relatieve_hoogteligging" >= 1',
    '"relatieve_hoogteligging" < 1',
    '("relatieve_hoogteligging" >= 0 AND "relatieve_hoogteligging" < 1)',
    '"actief" = TRUE',
    '"actief" = FALSE',
    '"bedrag" = 1.5',
    '"naam" IS NULL',
    '"naam" IS NOT NULL',
    "\"naam\" LIKE 'ab%'",
    '"wijk ""x""" LIKE \'10\\%%\'',
    "\"naam\" LIKE 'a\\_b%'",
    "\"naam\" LIKE 'c:\\\\%'",
    '(("naam" <> \'O\'\'Brien & <x> sql=y (z)\' OR "naam" IS NULL) AND "wijk ""x""" LIKE \'10\\%%\')',
    '("actief" = TRUE OR "relatieve_hoogteligging" IN (1, 2))',
]


def filters(uit):
    pad = os.path.join(uit, "filters.gpkg")
    if os.path.exists(pad):
        os.remove(pad)
    laag = postgis_laag(bron("filterproef", "geometrie", "id", "Point"), "filterproef")
    schrijf(laag, pad, "filterproef")
    doel = gpkg(pad, "filterproef")
    for sql in FILTERS:
        rij = {"stap": "filter", "sql": sql}
        for naam, lg in (("postgis", laag), ("gpkg", doel)):
            ok = lg.setSubsetString(sql)
            rij[naam] = {"aangenomen": ok, "ids": sorted(f["id"] for f in lg.getFeatures())}
            lg.setSubsetString("")
        rij["gelijk"] = rij["postgis"] == rij["gpkg"]
        meld(**rij)


def lees(tabel, geom, sleutel, seconden):
    laag = postgis_laag(bron(tabel, geom, sleutel, "Polygon"), tabel)
    aantal = laag.featureCount()
    pauze = float(seconden) / max(1, aantal / 500)
    t0 = time.monotonic()
    gelezen = 0
    fout = None
    try:
        for _ in laag.getFeatures():
            gelezen += 1
            if gelezen == 1:
                meld(stap="lees-begonnen", tabel=tabel, rijen=aantal)
            if gelezen % 500 == 0:
                time.sleep(pauze)
    except Exception as e:  # noqa: BLE001
        fout = f"{type(e).__name__}: {e}"
    meld(
        stap="lees-klaar",
        tabel=tabel,
        rijen_verwacht=aantal,
        rijen_gelezen=gelezen,
        duur_s=round(time.monotonic() - t0, 1),
        fout=fout,
        provider_fout=laag.dataProvider().error().message() or None,
    )


def open_laag(tabel, geom, sleutel, seconden):
    """Een laag die open staat in een project zonder dat er gelezen wordt, en daarna opnieuw leest."""
    laag = postgis_laag(bron(tabel, geom, sleutel, "Polygon"), tabel)
    QgsProject.instance().addMapLayer(laag)
    eerst = sum(1 for _ in laag.getFeatures())
    meld(stap="lees-begonnen", tabel=tabel, rijen=eerst)
    lus = QEventLoop()
    QTimer.singleShot(int(float(seconden) * 1000), lus.quit)
    lus.exec()
    try:
        daarna, fout = sum(1 for _ in laag.getFeatures()), None
    except Exception as e:  # noqa: BLE001
        daarna, fout = None, f"{type(e).__name__}: {e}"
    meld(stap="lees-klaar", tabel=tabel, rijen_verwacht=eerst, rijen_gelezen=daarna, fout=fout, geldig=laag.isValid())


if __name__ == "__main__":
    app = QgsApplication([], True)
    app.initQgis()
    stap, args = sys.argv[1], sys.argv[2:]
    try:
        {
            "kopie": kopie,
            "alles": alles,
            "vervang": vervang,
            "trouw": trouw,
            "filters": filters,
            "lees": lees,
            "open": open_laag,
        }[stap](*args)
    except Exception as fout:  # noqa: BLE001 - nooit het wachtwoord in de uitvoer
        geheim = os.environ.get("MEET_WACHTWOORD") or "\0"
        sys.exit(f"{type(fout).__name__}: {str(fout).replace(geheim, '***')}")
    app.exitQgis()
