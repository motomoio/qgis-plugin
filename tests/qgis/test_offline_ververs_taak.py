# SPDX-License-Identifier: GPL-2.0-or-later
"""Een tabel in een echte offline map in één keer vervangen door zijn aanbouwtabel (motomoio/core#4840).

De map komt uit de kopietaak en `schrijf_offline_project`, tegen een echte PostGIS met TLS; de aanbouwtabel is een deel
van de gekopieerde tabel. Draait met dezelfde database als test_herverbinden.py (CI-job `herverbinden`,
`scripts/ci/postgis-tls.sh`); zonder die omgeving wordt de module overgeslagen.
"""

import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from osgeo import gdal
from qgis.core import QgsApplication, QgsFeatureRequest, QgsProject
from test_herverbinden import (
    BEHEER,
    HOST,
    WACHTWOORD,
    opgezet,  # noqa: F401 - fixture, voor `opzet`
)
from test_offline_herkennen import TOEN, geopend  # noqa: F401 - fixture
from test_offline_project import opzet  # noqa: F401 - fixture

from motomo.core.offline_lezen import herlaad, lees_kopie
from motomo.core.offline_stand import Kopie
from motomo.core.offline_verversen import AANBOUW, aanbouw_tabel
from motomo.tasks import offline_verversen
from motomo.tasks.offline_kopie import Gekopieerd, _gdal_stil, _GdalFout
from motomo.tasks.offline_verversen import laat_aanbouw_los, ruim_aanbouw, wissel

pytestmark = [
    pytest.mark.skipif(not (HOST and WACHTWOORD and BEHEER), reason="geen PostGIS (scripts/ci/postgis-tls.sh)"),
    pytest.mark.echte_lagen,
]

NU = "2027-01-01T12:00:00Z"
LATER = "2026-12-31T08:00:00.000Z"  # het nieuwe `bron_bijgewerkt`
GEMENGD = Gekopieerd("gemengd", "geometrie", "gemengd", 3, LATER, ())
EIGENDOM = Gekopieerd("perceel__eigendom", "", "perceel__eigendom", 1, None, ())
ZONDER_BOOGVLAK = "\"id\" <> 'boogvlak'"


def aanbouw(gpkg, tabel, waar):
    """Schrijft de rijen van `tabel` die aan `waar` voldoen als aanbouwtabel in hetzelfde bestand."""
    sql = f'SELECT * FROM "{tabel}" WHERE {waar}'
    tussen, naar_nieuw = "/vsimem/aanbouw.gpkg", ["-update", "-nln", aanbouw_tabel(tabel), "-sql", "SELECT * FROM t"]
    with _gdal_stil():  # een fout van GDAL laat de test falen
        assert gdal.VectorTranslate(tussen, gpkg, options=["-f", "GPKG", "-nln", "t", "-sql", sql]) is not None
        assert gdal.VectorTranslate(gpkg, tussen, options=naar_nieuw) is not None  # het resultaat sluit meteen
        gdal.Unlink(tussen)


def vraag(gpkg, sql):
    """Buiten QGIS en GDAL om."""
    with closing(sqlite3.connect(f"{Path(gpkg).as_uri()}?mode=ro", uri=True)) as verbinding:
        return verbinding.execute(sql).fetchall()


def ids(gpkg, tabel, kolom="id"):
    return sorted(rij[0] for rij in vraag(gpkg, f'SELECT "{kolom}" FROM "{tabel}"'))


def kopie_rijen(gpkg):
    sql = "SELECT brontabel, geometriekolom, gekopieerd_op, bron_bijgewerkt, rijen FROM motomo_kopie"
    return {rij[:2]: rij for rij in vraag(gpkg, sql)}


def administratie(gpkg):
    return {
        tabel: vraag(gpkg, f"SELECT * FROM {tabel} ORDER BY table_name")
        for tabel in ("gpkg_contents", "gpkg_geometry_columns")
    }


def resten(gpkg):
    """Alles in `sqlite_master` en de `gpkg_`-tabellen dat nog een aanbouwtabel noemt."""
    namen = [rij[0] for rij in vraag(gpkg, "SELECT name FROM sqlite_master")]
    for tabel in ("gpkg_contents", "gpkg_geometry_columns", "gpkg_extensions", "gpkg_ogr_contents"):
        namen += [rij[0] for rij in vraag(gpkg, f"SELECT table_name FROM {tabel}")]
    return [naam for naam in namen if naam and AANBOUW in naam]


def controleer_heel(gpkg):
    assert vraag(gpkg, "PRAGMA integrity_check") == [("ok",)]


@pytest.fixture
def gpkg(geopend):  # noqa: F811
    """Het GeoPackage van de offline map, door niets opengehouden."""
    QgsProject.instance().clear()
    return geopend.paden.gpkg


@pytest.fixture
def logboek():
    regels = []

    def ontvang(tekst, tag, _niveau):
        if tag == "motomo":
            regels.append(tekst)

    log = QgsApplication.messageLog()
    log.messageReceived.connect(ontvang)
    yield regels
    log.messageReceived.disconnect(ontvang)


def test_wissel_vervangt_inhoud_en_rij(gpkg):
    voor = kopie_rijen(gpkg)
    assert len(ids(gpkg, "gemengd")) == 4 and len(voor) > 1
    aanbouw(gpkg, "gemengd", ZONDER_BOOGVLAK)

    wissel(gpkg, GEMENGD, NU)

    assert ids(gpkg, "gemengd") == ["leeg", "multilijn", "vlak"]
    assert lees_kopie(gpkg)["gemengd"] == Kopie("gemengd", "geometrie", NU, LATER, 3)
    na = kopie_rijen(gpkg)
    sleutel = ("gemengd", "geometrie")
    assert {k: v for k, v in na.items() if k != sleutel} == {k: v for k, v in voor.items() if k != sleutel}
    assert resten(gpkg) == []
    for tabel in ("gpkg_contents", "gpkg_geometry_columns"):
        assert vraag(gpkg, f"SELECT count(*) FROM {tabel} WHERE table_name = 'gemengd'") == [(1,)]
    controleer_heel(gpkg)


def test_wissel_met_het_project_open(geopend):  # noqa: F811
    project, gpkg = QgsProject.instance(), geopend.paden.gpkg
    (laag,) = project.mapLayersByName("Vlakken")
    assert laag.featureCount() == 2
    assert len(list(laag.getFeatures())) == 2
    aanbouw(gpkg, "gemengd", ZONDER_BOOGVLAK)

    wissel(gpkg, GEMENGD, NU)
    herlaad(project, gpkg, "gemengd")

    assert laag.featureCount() == 1
    rijen = list(laag.getFeatures(QgsFeatureRequest().setFilterRect(laag.extent())))
    assert [rij["id"] for rij in rijen] == ["vlak"]
    assert lees_kopie(gpkg)["gemengd"].gekopieerd_op == NU
    controleer_heel(gpkg)


def test_wissel_zonder_geometrie(gpkg):
    assert len(ids(gpkg, "perceel__eigendom", "volgnummer")) == 2
    assert lees_kopie(gpkg)["perceel__eigendom"].bron_bijgewerkt is None
    aanbouw(gpkg, "perceel__eigendom", '"volgnummer" = 2')

    wissel(gpkg, EIGENDOM, NU)

    assert ids(gpkg, "perceel__eigendom", "volgnummer") == [2]
    assert lees_kopie(gpkg)["perceel__eigendom"] == Kopie("perceel__eigendom", "", NU, None, 1)
    assert lees_kopie(gpkg)["gemengd"].bron_bijgewerkt == TOEN
    assert resten(gpkg) == []
    controleer_heel(gpkg)


def test_fout_tijdens_de_wissel_laat_alles_staan(gpkg, monkeypatch, capfd):
    """De rij is dan al bijgewerkt: die draait mee terug met `DROP` en `RENAME`."""
    aanbouw(gpkg, "gemengd", ZONDER_BOOGVLAK)
    oud, rijen, adm = ids(gpkg, "gemengd"), kopie_rijen(gpkg), administratie(gpkg)
    echt = offline_verversen._werk_rij_bij
    bijgewerkt = []

    def werk_bij_en_faal(*args):
        echt(*args)
        bijgewerkt.append(args)
        raise _GdalFout

    monkeypatch.setattr(offline_verversen, "_werk_rij_bij", werk_bij_en_faal)
    capfd.readouterr()

    with pytest.raises(_GdalFout):
        wissel(gpkg, GEMENGD, NU)

    assert bijgewerkt
    assert capfd.readouterr() == ("", "")
    assert (ids(gpkg, "gemengd"), kopie_rijen(gpkg), administratie(gpkg)) == (oud, rijen, adm)
    assert len(ids(gpkg, aanbouw_tabel("gemengd"))) == 3
    controleer_heel(gpkg)


@pytest.mark.parametrize("kopie", [
    Gekopieerd("gemengd", "bestaat_niet", "gemengd", 3, LATER, ()),
    Gekopieerd("bestaat_niet", "geometrie", "gemengd", 3, LATER, ()),
])
def test_wissel_zonder_rij_in_motomo_kopie(gpkg, kopie, capfd):
    aanbouw(gpkg, "gemengd", ZONDER_BOOGVLAK)
    oud, rijen = ids(gpkg, "gemengd"), kopie_rijen(gpkg)
    capfd.readouterr()

    with pytest.raises(_GdalFout):
        wissel(gpkg, kopie, NU)

    assert capfd.readouterr() == ("", "")
    assert (ids(gpkg, "gemengd"), kopie_rijen(gpkg)) == (oud, rijen)
    controleer_heel(gpkg)


def test_wissel_zonder_aanbouwtabel(gpkg, capfd):
    oud, rijen, adm = ids(gpkg, "gemengd"), kopie_rijen(gpkg), administratie(gpkg)
    capfd.readouterr()

    with pytest.raises(_GdalFout):
        wissel(gpkg, GEMENGD, NU)

    assert capfd.readouterr() == ("", "")
    assert (ids(gpkg, "gemengd"), kopie_rijen(gpkg), administratie(gpkg)) == (oud, rijen, adm)
    controleer_heel(gpkg)


def test_wissel_bij_een_bezet_bestand(gpkg, capfd):
    """Een lezer met een open transactie: de vastlegging mislukt nadat GDAL zelf gewacht heeft."""
    aanbouw(gpkg, "gemengd", ZONDER_BOOGVLAK)
    voor = Path(gpkg).read_bytes()
    capfd.readouterr()

    with closing(sqlite3.connect(gpkg, isolation_level=None)) as lezer:
        lezer.execute("BEGIN")
        lezer.execute("SELECT count(*) FROM motomo_kopie").fetchall()
        with pytest.raises(_GdalFout):
            wissel(gpkg, GEMENGD, NU)

    assert capfd.readouterr() == ("", "")
    assert Path(gpkg).read_bytes() == voor


def test_ruim_aanbouw(gpkg):
    schoon = Path(gpkg).read_bytes()
    ruim_aanbouw(gpkg)
    assert Path(gpkg).read_bytes() == schoon

    adm, oud = administratie(gpkg), ids(gpkg, "gemengd")
    aanbouw(gpkg, "gemengd", ZONDER_BOOGVLAK)
    aanbouw(gpkg, "perceel__eigendom", '"volgnummer" = 2')
    assert resten(gpkg)

    ruim_aanbouw(gpkg)

    assert resten(gpkg) == []
    assert administratie(gpkg) == adm
    assert ids(gpkg, "gemengd") == oud
    assert len(ids(gpkg, "perceel__eigendom", "volgnummer")) == 2
    controleer_heel(gpkg)


def test_laat_aanbouw_los(gpkg, logboek):
    aanbouw(gpkg, "gemengd", ZONDER_BOOGVLAK)
    aanbouw(gpkg, "perceel__eigendom", '"volgnummer" = 2')

    laat_aanbouw_los(gpkg, "gemengd")

    assert len(ids(gpkg, "gemengd")) == 4
    assert vraag(gpkg, f"SELECT table_name FROM gpkg_contents WHERE table_name LIKE '%{AANBOUW}'") == [
        (aanbouw_tabel("perceel__eigendom"),)
    ]
    voor = Path(gpkg).read_bytes()
    laat_aanbouw_los(gpkg, "gemengd")  # is er niet meer
    assert Path(gpkg).read_bytes() == voor
    assert logboek == []


def test_laat_aanbouw_los_zonder_bestand(tmp_path, logboek, capfd):
    laat_aanbouw_los(str(tmp_path / "weg.gpkg"), "gemengd")

    assert len(logboek) == 1 and logboek[0].endswith(": _GdalFout")
    uit, fout = capfd.readouterr()
    # De testomgeving van QGIS drukt elke logregel af; van GDAL zelf komt er niets bij.
    assert (uit, fout) == (f"motomo(1): {logboek[0]}\n", "")
    assert list(tmp_path.glob("weg*")) == []


def test_alleen_lezen_bestand(gpkg, monkeypatch, capfd):
    aanbouw(gpkg, "gemengd", ZONDER_BOOGVLAK)
    voor = Path(gpkg).read_bytes()
    map_ = os.path.dirname(gpkg)
    os.chmod(gpkg, 0o444)
    os.chmod(map_, 0o555)
    try:
        if os.access(gpkg, os.W_OK):  # als root houdt chmod niets tegen
            echt = gdal.OpenEx

            def open_niet_om_te_schrijven(pad, vlaggen=0, *args, **kwargs):
                return None if vlaggen & gdal.OF_UPDATE else echt(pad, vlaggen, *args, **kwargs)

            monkeypatch.setattr(gdal, "OpenEx", open_niet_om_te_schrijven)
        capfd.readouterr()

        with pytest.raises(_GdalFout):
            wissel(gpkg, GEMENGD, NU)
        with pytest.raises(_GdalFout):
            ruim_aanbouw(gpkg)

        assert capfd.readouterr() == ("", "")
        assert Path(gpkg).read_bytes() == voor
    finally:
        os.chmod(map_, 0o755)
        os.chmod(gpkg, 0o644)
