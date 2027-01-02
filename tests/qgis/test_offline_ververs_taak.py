# SPDX-License-Identifier: GPL-2.0-or-later
"""Een tabel in een echte offline map in één keer vervangen door zijn aanbouwtabel, en de taak die dat per tabel met de
inhoud uit de database doet (motomoio/core#4840).

De map komt uit de kopietaak en `schrijf_offline_project`, tegen een echte PostGIS met TLS. Bij de wissel alleen is de
aanbouwtabel een deel van de gekopieerde tabel; bij de taak wijzigt de test de bron en zet hem terug. Onderaan hetzelfde
van klik tot melding, met de plugin in QGIS; nagemaakt zijn daar alleen de dienst van motomo, de sessie en de klok.

Draait met dezelfde database als test_herverbinden.py (CI-job `herverbinden`, `scripts/ci/postgis-tls.sh`); zonder die
omgeving wordt de module overgeslagen.
"""

import os
import sqlite3
import threading
import time
import zipfile
from contextlib import closing, contextmanager
from html import escape
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from osgeo import gdal
from qgis.core import QgsApplication, QgsFeatureRequest, QgsProject, QgsVectorLayer
from qgis.PyQt.QtCore import QCoreApplication, Qt
from test_herverbinden import (
    BEHEER,
    HOST,
    PID,
    WACHTWOORD,
    breek_verbindingen_af,
    opgezet,  # noqa: F401 - fixture, voor `opzet`
)
from test_offline_herkennen import (
    NIEUWER,
    TABELLEN,
    TOEN,
    catalogus,
    datum_per_laag,
    geopend,  # noqa: F401 - fixture
    plugin,  # noqa: F401 - fixture
    routes,  # noqa: F401 - fixture, voor `plugin`
    standen_in,
    wacht_tot_vergeleken,
)
from test_offline_kopie_taak import FOUT_WACHTWOORD, bron, draai, geometrieen, login_van
from test_offline_kopie_taak import gpkg as gpkg_laag
from test_offline_kopie_taak import logboek as heel_logboek
from test_offline_kopie_taak import vraag as vraag_bron
from test_offline_paneel import toon_menu
from test_offline_project import (
    FILTER,
    NIEUWE_NAAM,
    opzet,  # noqa: F401 - fixture
    stand,
)
from test_ongeldige_laag import beheer
from test_projects_tab import pomp
from test_zet_op import qgz_antwoord

from motomo.auth.oauth import Session
from motomo.core import layers, stijlopslag, tls
from motomo.core.offline_inventaris import REDEN_BESTAAT_NIET, REDEN_GEEN_LEESRECHT
from motomo.core.offline_lezen import herlaad, lees_kopie
from motomo.core.offline_project import LAAG_OVER
from motomo.core.offline_stand import ACTUEEL, VEROUDERD, Kopie
from motomo.core.offline_verversen import AANBOUW, REDEN_IN_BEWERKING, REDEN_NIEUW_FILTER, aanbouw_tabel
from motomo.tasks import offline_kopie, offline_verversen
from motomo.tasks.offline_kopie import Gekopieerd, KopieFout, _gdal_stil, _GdalFout
from motomo.tasks.offline_verversen import laat_aanbouw_los, ruim_aanbouw, wissel
from motomo.ui import offline_paneel as op
from motomo.ui import offline_venster as ov
from motomo.ui import projects_tab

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


# -- de taak ---------------------------------------------------------------------------------------------

VROEG = "2026-12-30T10:00:00.000Z"
BRON_GEMENGD = bron("gemengd", "geometrie")
BRON_EIGENDOM = bron("perceel__eigendom")
BEIDE = (BRON_GEMENGD, BRON_EIGENDOM)
VLAK_ERBIJ = (
    "INSERT INTO motomo_data.gemengd VALUES ('nieuw', ARRAY['x'], '{}', "
    "'SRID=4326;CURVEPOLYGON(CIRCULARSTRING(5 52, 5.5 52.5, 6 52, 5.5 51.5, 5 52))', NULL)"
)
VLAK_WEG = "DELETE FROM motomo_data.gemengd WHERE id = 'nieuw'"
EIGENDOM_ERBIJ = "INSERT INTO motomo_data.perceel__eigendom VALUES ('p1', 3, '4')"
EIGENDOM_WEG = "DELETE FROM motomo_data.perceel__eigendom WHERE volgnummer = 3"
VEEL = 50000  # genoeg om in meer dan één keer opgehaald te worden
VEEL_ERBIJ = (
    "INSERT INTO motomo_data.gemengd SELECT 'veel-' || g, NULL, NULL, 'SRID=4326;POINT(5 52)', NULL "
    f"FROM generate_series(1, {VEEL}) g"
)
VEEL_WEG = "DELETE FROM motomo_data.gemengd WHERE id LIKE 'veel-%'"


@contextmanager
def bron_met(heen, terug):
    """De brondatabase even anders."""
    beheer(heen)
    try:
        yield
    finally:
        beheer(terug)


@pytest.fixture
def taak_voor(geopend, monkeypatch):  # noqa: F811
    """Een ververstaak voor de offline map, met de klok op `NU`; `taak.uitkomst` krijgt wat `klaar` kreeg."""
    monkeypatch.setattr(offline_verversen, "_nu", lambda: NU)

    def bouw(tabellen=BEIDE, filters=None, bijgewerkt=dict, wachtwoord=WACHTWOORD):
        taak = offline_verversen.VerversTask(
            tabellen,
            geopend.paden.gpkg,
            filters or {},
            login_van(wachtwoord=wachtwoord),
            tls.service_for(geopend.authcfg),
            bijgewerkt,
        )
        taak.uitkomst = []
        taak.klaar = lambda fout, uitkomst: taak.uitkomst.append((fout, uitkomst))
        return taak

    return bouw


def halverwege(taak, grens, doe):
    """Roept `doe()` één keer aan terwijl GDAL een tabel schrijft, zodra de voortgang voorbij `grens` is. Geeft de
    lijst met elke gemelde voortgang."""
    gemeld, echt = [], taak.setProgress

    def zet(waarde):
        al_gedaan = any(w > grens for w in gemeld)
        gemeld.append(waarde)
        if waarde > grens and not al_gedaan:
            doe()
        echt(waarde)

    taak.setProgress = zet
    return gemeld


def bij_tabel(taak, nummer, doe):
    """Roept `doe()` in de werkthread aan als tabel `nummer` begint."""

    def begonnen(welke, _totaal, _tabel):
        if welke == nummer:
            doe()

    taak.tabel_begonnen.connect(begonnen, Qt.ConnectionType.DirectConnection)


def tabel_stand(gpkg, tabel):
    """De inhoud en de kolommen van de tabel en zijn rij in `motomo_kopie`."""
    (sql,) = vraag(gpkg, f"SELECT sql FROM sqlite_master WHERE type = 'table' AND name = '{tabel}'")
    return sql, vraag(gpkg, f'SELECT * FROM "{tabel}" ORDER BY fid'), lees_kopie(gpkg)[tabel]


def laag_op(naam):
    (laag,) = QgsProject.instance().mapLayersByName(naam)
    return laag


def namen_van(uitkomst):
    return [kopie.gpkg_tabel for kopie in uitkomst.ververst]


def test_ververst_een_tabel(taak_voor, geopend, monkeypatch):  # noqa: F811
    project, gpkg = QgsProject.instance(), geopend.paden.gpkg
    tijden = [{"gemengd": VROEG}, {"gemengd": LATER}]
    vlakken = laag_op("Vlakken")
    assert vlakken.featureCount() == 2
    anders = lees_kopie(gpkg).keys() - {"gemengd"}
    assert len(anders) > 1
    voor, qgz = stand(project), Path(geopend.paden.qgz).read_bytes()
    oude_tabellen = {tabel: tabel_stand(gpkg, tabel) for tabel in anders}
    begonnen, ververst, herladen = [], [], []

    def herlaad_en_noteer(*wat):
        herladen.append((wat, threading.current_thread() is threading.main_thread()))
        herlaad(*wat)

    monkeypatch.setattr(offline_verversen, "herlaad", herlaad_en_noteer)
    taak = taak_voor((BRON_GEMENGD,), {"gemengd": ("", FILTER)}, lambda: tijden.pop(0))
    taak.tabel_begonnen.connect(lambda *wat: begonnen.append(wat))
    taak.tabel_ververst.connect(lambda tabel: ververst.append((tabel, vlakken.featureCount())))

    with bron_met(VLAK_ERBIJ, VLAK_WEG):
        fout, uitkomst = draai(taak)

    assert fout is None
    kopie = Gekopieerd("gemengd", "geometrie", "gemengd", 5, VROEG, ("soorten", "details"))
    assert uitkomst == offline_verversen.Uitkomst((kopie,), (), False)
    assert begonnen == [(1, 1, "gemengd")] and ververst == [("gemengd", 3)]  # al herladen
    assert herladen == [((project, gpkg, "gemengd"), True)]  # één keer, op de hoofdthread
    assert tijden == []
    assert lees_kopie(gpkg)["gemengd"] == Kopie("gemengd", "geometrie", NU, VROEG, 5)
    assert vlakken.featureCount() == 3
    assert sorted(rij["id"] for rij in vlakken.getFeatures()) == ["boogvlak", "nieuw", "vlak"]
    assert {tabel: tabel_stand(gpkg, tabel) for tabel in anders} == oude_tabellen
    na = stand(project)
    for onderdeel in voor.keys() - {"bewerking"}:  # daar staat het aantal rijen in
        assert na[onderdeel] == voor[onderdeel], onderdeel
    assert Path(geopend.paden.qgz).read_bytes() == qgz
    assert resten(gpkg) == []
    controleer_heel(gpkg)


def test_geometrie_blijft_byte_gelijk(taak_voor, geopend):  # noqa: F811
    with bron_met(VLAK_ERBIJ, VLAK_WEG):
        fout, _uitkomst = draai(taak_voor((BRON_GEMENGD,)))
        verwacht = dict(vraag_bron("SELECT id, encode(ST_AsBinary(geometrie, 'NDR'), 'hex') FROM motomo_data.gemengd"))
    assert fout is None and len(verwacht) == 5
    laag = gpkg_laag(geopend.paden, "gemengd")
    assert geometrieen(laag) == verwacht
    assert laag.crs().authid() == "EPSG:4326"


def test_kolom_erbij_in_de_bron(taak_voor):
    tabel = "ALTER TABLE motomo_data.gemengd"
    with bron_met(f"{tabel} ADD COLUMN hoogte integer DEFAULT 7", f"{tabel} DROP COLUMN hoogte"):
        fout, _uitkomst = draai(taak_voor((BRON_GEMENGD,)))
    assert fout is None
    vlakken = laag_op("Vlakken")
    assert "hoogte" in vlakken.fields().names()
    assert [rij["hoogte"] for rij in vlakken.getFeatures()] == [7, 7]


@pytest.mark.parametrize("filter_", [FILTER, "id = 'vlak'"])
def test_filter_werkt_niet_meer(taak_voor, geopend, filter_):  # noqa: F811
    """Ook met aanhalingstekens: SQLite leest "id" zonder zo'n kolom als een tekst, zonder fout."""
    gpkg = geopend.paden.gpkg
    oud = tabel_stand(gpkg, "gemengd")
    tabel = "ALTER TABLE motomo_data.gemengd"
    taak = taak_voor(filters={"gemengd": ("", filter_), "perceel__eigendom": ("",)})
    with bron_met(f"{tabel} RENAME COLUMN id TO code", f"{tabel} RENAME COLUMN code TO id"):
        with bron_met(EIGENDOM_ERBIJ, EIGENDOM_WEG):
            fout, uitkomst = draai(taak)

    assert fout is None
    assert uitkomst.niet_gewisseld == (("gemengd", REDEN_NIEUW_FILTER),) and not uitkomst.afgebroken
    assert uitkomst.kapotte_filters == (("gemengd", filter_),)  # niet die van de laag zonder filter
    assert namen_van(uitkomst) == ["perceel__eigendom"]
    assert tabel_stand(gpkg, "gemengd") == oud
    assert laag_op("Eén vlak").featureCount() == 1
    assert laag_op("Eigendom").featureCount() == 3
    assert resten(gpkg) == []


def test_annuleren_voor_de_wissel(taak_voor, geopend):  # noqa: F811
    gpkg = geopend.paden.gpkg
    oud = tabel_stand(gpkg, "perceel__eigendom")
    taak = taak_voor()
    bij_tabel(taak, 2, taak.cancel)
    with bron_met(VLAK_ERBIJ, VLAK_WEG), bron_met(EIGENDOM_ERBIJ, EIGENDOM_WEG):
        fout, uitkomst = draai(taak)

    assert fout is None and uitkomst.afgebroken
    assert namen_van(uitkomst) == ["gemengd"] and uitkomst.niet_gewisseld == ()
    assert laag_op("Vlakken").featureCount() == 3
    assert tabel_stand(gpkg, "perceel__eigendom") == oud
    assert resten(gpkg) == []


def test_annuleren_na_het_kopieren(taak_voor, geopend):  # noqa: F811
    """De aanbouwtabel staat er dan al helemaal."""
    gpkg = geopend.paden.gpkg
    oud, aanbouw_gezien = tabel_stand(gpkg, "gemengd"), []
    vragen = []

    def bijgewerkt():
        vragen.append(1)
        if len(vragen) == 2:
            aanbouw_gezien.extend(resten(gpkg))
            taak.cancel()
        return {}

    taak = taak_voor((BRON_GEMENGD,), bijgewerkt=bijgewerkt)
    fout, uitkomst = draai(taak)

    assert aanbouw_gezien
    assert fout is None and uitkomst == offline_verversen.Uitkomst((), (), True)
    assert tabel_stand(gpkg, "gemengd") == oud
    assert resten(gpkg) == []


def test_annuleren_tijdens_een_tabel(taak_voor, geopend):  # noqa: F811
    gpkg = geopend.paden.gpkg
    oud = tabel_stand(gpkg, "gemengd")
    taak = taak_voor((BRON_EIGENDOM, BRON_GEMENGD))
    gemeld = halverwege(taak, 60, taak.cancel)
    with heel_logboek() as berichten, bron_met(VEEL_ERBIJ, VEEL_WEG), bron_met(EIGENDOM_ERBIJ, EIGENDOM_WEG):
        fout, uitkomst = draai(taak)

    assert 60 < gemeld[-1] < 90  # GDAL stopte bij de eerste melding na het annuleren
    assert fout is None and uitkomst.afgebroken
    assert namen_van(uitkomst) == ["perceel__eigendom"]
    assert laag_op("Eigendom").featureCount() == 3
    assert tabel_stand(gpkg, "gemengd") == oud
    assert resten(gpkg) == []
    assert berichten == []
    controleer_heel(gpkg)


def test_annuleren_na_de_laatste_wissel_is_niet_afgebroken(taak_voor):
    taak = taak_voor()

    def ververst(tabel):
        if tabel == "perceel__eigendom":
            taak.cancel()

    taak.tabel_ververst.connect(ververst, Qt.ConnectionType.DirectConnection)
    fout, uitkomst = draai(taak)
    assert fout is None and not uitkomst.afgebroken
    assert namen_van(uitkomst) == ["gemengd", "perceel__eigendom"]


def test_annuleren_meteen_na_de_start(taak_voor, geopend):  # noqa: F811
    """Ook als `run` nooit begint komt `klaar`, met een uitkomst."""
    oud = tabel_stand(geopend.paden.gpkg, "gemengd")
    taak = taak_voor()
    QgsApplication.taskManager().addTask(taak)
    taak.cancel()
    pomp(lambda: bool(taak.uitkomst), 60)
    assert taak.uitkomst == [(None, offline_verversen.Uitkomst((), (), True))]
    assert tabel_stand(geopend.paden.gpkg, "gemengd") == oud


def test_verbinding_valt_weg(taak_voor, geopend, capfd):  # noqa: F811
    gpkg = geopend.paden.gpkg
    oud = tabel_stand(gpkg, "gemengd")
    taak = taak_voor((BRON_EIGENDOM, BRON_GEMENGD))
    with bron_met(VEEL_ERBIJ, VEEL_WEG), bron_met(EIGENDOM_ERBIJ, EIGENDOM_WEG):
        gemeld = halverwege(taak, 60, breek_verbindingen_af)
        capfd.readouterr()
        with heel_logboek() as berichten:
            fout, uitkomst = draai(taak)

    assert any(60 < waarde < 90 for waarde in gemeld)
    assert isinstance(fout, KopieFout) and fout.tekst == offline_verversen.MISLUKT
    assert namen_van(uitkomst) == ["perceel__eigendom"] and not uitkomst.afgebroken
    assert lees_kopie(gpkg)["perceel__eigendom"] == Kopie("perceel__eigendom", "", NU, None, 3)
    assert laag_op("Eigendom").featureCount() == 3
    assert tabel_stand(gpkg, "gemengd") == oud
    assert resten(gpkg) == []
    assert berichten == [f"motomo: {offline_verversen.TITEL}: _GdalFout"]
    uit, err = capfd.readouterr()
    assert err == ""
    assert WACHTWOORD not in uit and HOST not in uit


def gdal_verbindingen():
    """Hoeveel verbindingen GDAL met de database heeft; die van QGIS hebben een andere `application_name`."""
    sql = "SELECT count(*) FROM pg_stat_activity WHERE usename = 'meting' AND application_name LIKE 'GDAL%'"
    return vraag_bron(sql)[0][0]


@pytest.mark.parametrize("einde", ["gelukt", "afgebroken", "mislukt"])
def test_de_taak_laat_geen_verbinding_open(taak_voor, einde):
    tijdens = []

    def bijgewerkt():
        tijdens.append(gdal_verbindingen())
        if einde == "mislukt" and len(tijdens) == 2:
            raise RuntimeError
        return {}

    taak = taak_voor((BRON_GEMENGD,), bijgewerkt=bijgewerkt)
    if einde == "afgebroken":
        halverwege(taak, 20, taak.cancel)
    with bron_met(VEEL_ERBIJ, VEEL_WEG):
        fout, uitkomst = draai(taak)
    assert (fout is not None, uitkomst.afgebroken) == (einde == "mislukt", einde == "afgebroken")
    assert tijdens[0] == 1
    pomp(lambda: gdal_verbindingen() == 0)  # de server merkt het sluiten iets later


def test_geen_verbinding(taak_voor, geopend, spion, capfd):  # noqa: F811
    bestand = Path(geopend.paden.gpkg)
    voor, vragen = bestand.read_bytes(), len(spion.vragen)
    capfd.readouterr()
    with heel_logboek() as berichten:
        fout, uitkomst = draai(taak_voor(wachtwoord=FOUT_WACHTWOORD))

    assert isinstance(fout, KopieFout) and fout.tekst == offline_verversen.GEEN_VERBINDING
    assert fout.__context__ is None and fout.__cause__ is None
    assert uitkomst == offline_verversen.Uitkomst((), (), False)
    assert bestand.read_bytes() == voor
    assert [b for b in berichten if b.startswith("motomo: ")] == [f"motomo: {offline_verversen.TITEL}: _GdalFout"]
    assert len(spion.vragen) == vragen
    for tekst in (repr(fout), *berichten, *capfd.readouterr()):
        assert FOUT_WACHTWOORD not in tekst and HOST not in tekst


@pytest.mark.parametrize("soort, tekst", [("Onbereikbaar", "GEEN_VERBINDING"), ("AndereLogin", "ANDERE_LOGIN")])
def test_qgis_krijgt_geen_verbinding(taak_voor, monkeypatch, soort, tekst):
    def weiger(*_args):
        raise getattr(stijlopslag, soort)("geheim")

    monkeypatch.setattr(offline_verversen, "_lees_tabellen_met_login", weiger)
    with heel_logboek() as berichten:
        fout, _uitkomst = draai(taak_voor())
    assert fout.tekst == getattr(offline_verversen, tekst)
    assert fout.__context__ is None
    assert berichten == [f"motomo: {offline_verversen.TITEL}: {soort}"]


@pytest.fixture
def geen_bron(monkeypatch):
    """Elke poging om de database te openen."""
    pogingen = []

    def open_bron(*args):
        pogingen.append(args)
        raise KopieFout("")

    monkeypatch.setattr(offline_verversen, "open_bron", open_bron)
    return pogingen


def test_niet_schrijfbaar(taak_voor, geopend, geen_bron, monkeypatch):  # noqa: F811
    voor, echt = Path(geopend.paden.gpkg).read_bytes(), gdal.OpenEx

    def open_niet_om_te_schrijven(pad, vlaggen=0, *args, **kwargs):
        return None if vlaggen & gdal.OF_UPDATE else echt(pad, vlaggen, *args, **kwargs)

    monkeypatch.setattr(gdal, "OpenEx", open_niet_om_te_schrijven)  # als root houdt chmod niets tegen
    fout, uitkomst = draai(taak_voor())
    assert fout.tekst == offline_verversen.NIET_SCHRIJFBAAR and geen_bron == []
    assert uitkomst == offline_verversen.Uitkomst((), (), False)
    assert Path(geopend.paden.gpkg).read_bytes() == voor


def test_map_alleen_lezen(taak_voor, geopend, geen_bron, monkeypatch):  # noqa: F811
    """Het bestand zelf gaat dan wel open om te schrijven; als root houdt chmod niets tegen. Eén poging: op Windows
    blijft `tempfile` het bij een weigering met andere namen proberen."""
    pogingen, echt = [], os.open
    map_ = os.path.dirname(geopend.paden.gpkg)

    def weiger(pad, vlaggen, *args, **kwargs):
        if os.path.dirname(os.fspath(pad)) == map_ and vlaggen & os.O_CREAT:
            pogingen.append(pad)
            raise PermissionError("geheim")
        return echt(pad, vlaggen, *args, **kwargs)

    voor = sorted(os.listdir(map_))
    monkeypatch.setattr(os, "open", weiger)
    fout, _uitkomst = draai(taak_voor())
    assert fout.tekst == offline_verversen.NIET_SCHRIJFBAAR and geen_bron == []
    assert len(pogingen) == 1
    assert sorted(os.listdir(map_)) == voor


def test_de_schrijfproef_laat_niets_achter(taak_voor, geopend, geen_bron):  # noqa: F811
    voor = sorted(os.listdir(geopend.paden.map))
    fout, _uitkomst = draai(taak_voor())
    assert len(geen_bron) == 1 and fout.tekst == offline_verversen.GEEN_VERBINDING  # de proef zelf lukte
    assert sorted(os.listdir(geopend.paden.map)) == voor


def test_de_bron_sluit_in_stilte_na_annuleren(taak_voor, monkeypatch, capfd):
    """Annuleren terwijl GDAL kopieert: ook dan sluit de verbinding terwijl GDAL stil is."""
    gesloten = []

    class LuidruchtigeBron:
        def __del__(self):
            gesloten.append(1)
            gdal.Error(gdal.CE_Failure, gdal.CPLE_AppDefined, "geheim bij het sluiten")

    def kopieer_half(_doel, _bron, options, callback):
        taak.cancel()
        assert callback(0.5, "", None) == 0
        gdal.Error(gdal.CE_Failure, gdal.CPLE_UserInterrupt, "geheim bij het stoppen")

    taak = taak_voor((BRON_GEMENGD,))
    monkeypatch.setattr(offline_verversen, "open_bron", lambda *_args: LuidruchtigeBron())
    monkeypatch.setattr(gdal, "VectorTranslate", kopieer_half)
    capfd.readouterr()
    with heel_logboek() as berichten:
        fout, uitkomst = draai(taak)
    assert fout is None and uitkomst.afgebroken
    assert gesloten == [1]
    assert "geheim" not in "".join((*capfd.readouterr(), *berichten))


@pytest.mark.parametrize("wissel_lukt", [True, False])
def test_klaar_komt_ook_als_herladen_mislukt(taak_voor, monkeypatch, wissel_lukt):
    """Na een mislukte wissel herlaadt `finished` zelf."""
    def faal(*_args):
        raise RuntimeError("geheim")

    for naam in ("herlaad", "herteken"):
        monkeypatch.setattr(offline_verversen, naam, faal)
    if not wissel_lukt:
        monkeypatch.setattr(offline_verversen, "_werk_rij_bij", lambda *_args: offline_verversen._eis(1))
    taak = taak_voor()
    with heel_logboek() as berichten:
        fout, uitkomst = draai(taak)
    assert (fout is None) is wissel_lukt
    assert namen_van(uitkomst) == (["gemengd", "perceel__eigendom"] if wissel_lukt else [])
    assert len(taak.uitkomst) == 1
    assert berichten.count(f"motomo: {offline_verversen.TITEL}: RuntimeError") == (3 if wissel_lukt else 2)
    assert "geheim" not in "".join(berichten)


def test_na_afloop_opnieuw_getekend(taak_voor):
    """Een tekening die liep terwijl de taak de volgende tabel schreef kan leeg zijn."""
    getekend, laatste = [], []
    taak = taak_voor((BRON_GEMENGD, BRON_EIGENDOM))
    for naam in ("Vlakken", "Eén vlak", "Mijn percelen"):
        laag_op(naam).repaintRequested.connect(lambda *_args, naam=naam: getekend.append(naam))
    taak.tabel_ververst.connect(lambda tabel: tabel == "perceel__eigendom" and laatste.append(len(getekend)))
    draai(taak)
    assert len(laatste) == 1
    assert set(getekend[laatste[0]:]) == {"Vlakken", "Eén vlak"}


def test_de_schrijfproef_ruimt_ook_op_als_sluiten_mislukt(tmp_path, monkeypatch):
    echt = os.close

    def sluit_en_faal(nummer):
        echt(nummer)
        raise OSError("geheim")

    with monkeypatch.context() as m:
        m.setattr(os, "close", sluit_en_faal)
        with pytest.raises(OSError):
            offline_verversen._probeer_te_schrijven(str(tmp_path))
    assert list(tmp_path.iterdir()) == []


def test_annuleren_tijdens_de_vraag_naar_een_bewerking(taak_voor, geopend, monkeypatch):  # noqa: F811
    """De hoofdthread antwoordt niet; de taak komt toch los."""
    gpkg = geopend.paden.gpkg
    oud = tabel_stand(gpkg, "gemengd")
    gekopieerd, door, losgelaten = threading.Event(), threading.Event(), threading.Event()

    def bijgewerkt():
        if resten(gpkg):
            gekopieerd.set()
            door.wait(60)
        return {}

    def laat_los(*wat):
        laat_aanbouw_los(*wat)
        losgelaten.set()

    monkeypatch.setattr(offline_verversen, "laat_aanbouw_los", laat_los)
    taak = taak_voor(bijgewerkt=bijgewerkt)
    taak.vraag_bewerking.connect(lambda _tabel: taak.cancel(), Qt.ConnectionType.DirectConnection)
    QgsApplication.taskManager().addTask(taak)
    try:
        pomp(gekopieerd.is_set, 60)
    finally:
        door.set()
    assert losgelaten.wait(30)  # zonder dat deze thread een signaal verwerkt
    assert taak.isCanceled() and taak.uitkomst == []
    pomp(lambda: bool(taak.uitkomst), 60)
    assert taak.uitkomst == [(None, offline_verversen.Uitkomst((), (), True))]
    assert tabel_stand(gpkg, "gemengd") == oud
    assert resten(gpkg) == []


def test_de_vraag_naar_een_bewerking_mislukt(taak_voor, geopend, monkeypatch):  # noqa: F811
    """Zonder antwoord geen wissel, en de taak blijft niet hangen."""
    gpkg = geopend.paden.gpkg
    oud = tabel_stand(gpkg, "gemengd")

    def faal(*_args):
        raise RuntimeError("geheim")

    monkeypatch.setattr(offline_verversen, "in_bewerking", faal)
    with heel_logboek() as berichten:
        fout, uitkomst = draai(taak_voor())
    assert fout.tekst == offline_verversen.MISLUKT
    assert uitkomst == offline_verversen.Uitkomst((), (), False)
    assert berichten == [f"motomo: {offline_verversen.TITEL}: RuntimeError"]
    assert tabel_stand(gpkg, "gemengd") == oud
    assert resten(gpkg) == []


def test_tabel_bestaat_niet_meer(taak_voor, geopend):  # noqa: F811
    gpkg = geopend.paden.gpkg
    oud = tabel_stand(gpkg, "gemengd")
    with bron_met(
        "ALTER TABLE motomo_data.gemengd RENAME TO gemengd_weg", "ALTER TABLE motomo_data.gemengd_weg RENAME TO gemengd"
    ), bron_met(EIGENDOM_ERBIJ, EIGENDOM_WEG):
        fout, uitkomst = draai(taak_voor())
    assert fout is None
    assert uitkomst.niet_gewisseld == (("gemengd", REDEN_BESTAAT_NIET),)
    assert namen_van(uitkomst) == ["perceel__eigendom"]
    assert tabel_stand(gpkg, "gemengd") == oud


@pytest.mark.parametrize("heen, terug, reden", [
    (
        "ALTER TABLE motomo_data.gemengd RENAME COLUMN geometrie TO vorm",
        "ALTER TABLE motomo_data.gemengd RENAME COLUMN vorm TO geometrie",
        REDEN_BESTAAT_NIET,
    ),
    (
        "REVOKE SELECT ON motomo_data.gemengd FROM meting",
        "GRANT SELECT ON motomo_data.gemengd TO meting",
        REDEN_GEEN_LEESRECHT,
    ),
])
def test_tabel_is_niet_meer_te_kopieren(taak_voor, heen, terug, reden):
    with bron_met(heen, terug):
        fout, uitkomst = draai(taak_voor())
    assert fout is None
    assert uitkomst.niet_gewisseld == (("gemengd", reden),)
    assert namen_van(uitkomst) == ["perceel__eigendom"]


def test_achtergebleven_aanbouw_wordt_opgeruimd(taak_voor, geopend):  # noqa: F811
    gpkg = geopend.paden.gpkg
    aanbouw(gpkg, "gemengd", ZONDER_BOOGVLAK)
    aanbouw(gpkg, "perceel__eigendom", "1 = 1")  # deze tabel doet niet mee
    fout, uitkomst = draai(taak_voor((BRON_GEMENGD,)))
    assert fout is None and namen_van(uitkomst) == ["gemengd"]
    assert len(ids(gpkg, "gemengd")) == 4
    assert resten(gpkg) == []


def test_project_dicht_tijdens_de_taak(taak_voor, geopend):  # noqa: F811
    taak = taak_voor()
    taak.tabel_ververst.connect(lambda _tabel: QgsProject.instance().clear())
    with heel_logboek() as berichten, bron_met(EIGENDOM_ERBIJ, EIGENDOM_WEG):
        fout, uitkomst = draai(taak)
    assert fout is None and namen_van(uitkomst) == ["gemengd", "perceel__eigendom"]
    assert QgsProject.instance().mapLayers() == {}
    assert lees_kopie(geopend.paden.gpkg)["perceel__eigendom"].rijen == 3
    assert berichten == []


def test_de_volgende_tabel_wacht_op_het_herladen(taak_voor, monkeypatch):
    """QGIS leest het bestand zonder slot: herladen terwijl de taak schrijft kan een laag ongeldig maken."""
    tweede, te_vroeg = threading.Event(), []

    def herlaad_traag(*wat):
        te_vroeg.append(tweede.wait(0.5))
        herlaad(*wat)

    monkeypatch.setattr(offline_verversen, "herlaad", herlaad_traag)
    taak = taak_voor()
    bij_tabel(taak, 2, tweede.set)
    fout, uitkomst = draai(taak)
    assert fout is None and len(uitkomst.ververst) == 2
    assert te_vroeg[0] is False


def test_herladen_zonder_terugroep(taak_voor):
    taak, vlakken = taak_voor((BRON_GEMENGD,)), laag_op("Vlakken")
    taak.klaar = None
    with bron_met(VLAK_ERBIJ, VLAK_WEG):
        QgsApplication.taskManager().addTask(taak)
        pomp(lambda: vlakken.featureCount() == 3, 60)


def test_een_fout_na_de_vastlegging(taak_voor, geopend, monkeypatch):  # noqa: F811
    """GDAL kan pas bij het sluiten een fout melden; de nieuwe inhoud staat er dan al en telt als ververst."""
    echt = offline_verversen.wissel

    def wissel_en_faal(*args):
        echt(*args)
        raise _GdalFout

    monkeypatch.setattr(offline_verversen, "wissel", wissel_en_faal)
    with bron_met(VLAK_ERBIJ, VLAK_WEG):
        fout, uitkomst = draai(taak_voor())
    assert fout.tekst == offline_verversen.MISLUKT
    assert namen_van(uitkomst) == ["gemengd"]
    assert laag_op("Vlakken").featureCount() == 3
    assert lees_kopie(geopend.paden.gpkg)["gemengd"].gekopieerd_op == NU


def test_een_mislukte_wissel(taak_voor, geopend, monkeypatch):  # noqa: F811
    gpkg = geopend.paden.gpkg
    oud = tabel_stand(gpkg, "gemengd")
    herladen = []
    monkeypatch.setattr(offline_verversen, "_werk_rij_bij", lambda *_args: offline_verversen._eis(1))
    monkeypatch.setattr(offline_verversen, "herlaad", lambda _project, *wat: herladen.append(wat))
    with bron_met(VLAK_ERBIJ, VLAK_WEG):
        fout, uitkomst = draai(taak_voor())
    assert fout.tekst == offline_verversen.MISLUKT
    assert uitkomst == offline_verversen.Uitkomst((), (), False)
    assert herladen == [(gpkg, "gemengd")]
    assert tabel_stand(gpkg, "gemengd") == oud
    assert resten(gpkg) == []


def test_geen_tekst_van_het_offline_project(taak_voor, geopend, monkeypatch):  # noqa: F811
    """Kan de controle van het filter de aanbouwtabel niet lezen, dan is dat een gewone fout van het verversen."""

    def onleesbaar(*_args):
        raise KopieFout("Het offline project kon niet worden geschreven.")

    monkeypatch.setattr(offline_verversen, "_filter_werkt", onleesbaar)
    fout, _uitkomst = draai(taak_voor(filters={"gemengd": (FILTER,)}))
    assert fout.tekst == offline_verversen.MISLUKT
    assert resten(geopend.paden.gpkg) == []


# -- van klik tot melding --------------------------------------------------------------------------------

OUD = "2026-12-29T11:00:00Z"  # wanneer de map is gemaakt
VAN_GEMENGD = ("Eén vlak", "Lijnen", "Vlakken")
WIJZIG_GEMENGD = (
    f"{VLAK_ERBIJ};"
    "INSERT INTO motomo_data.gemengd VALUES ('nieuwe lijn', NULL, NULL, 'SRID=4326;MULTICURVE((5 52, 6 53))', NULL);"
    "UPDATE motomo_data.gemengd SET soorten = ARRAY['gewijzigd'] WHERE id = 'vlak'"
)
HERSTEL_GEMENGD = (
    f"{VLAK_WEG}; DELETE FROM motomo_data.gemengd WHERE id = 'nieuwe lijn';"
    "UPDATE motomo_data.gemengd SET soorten = ARRAY['wonen', 'met, komma'] WHERE id = 'vlak'"
)
VEEL_EIGENDOM = f"INSERT INTO motomo_data.perceel__eigendom SELECT 'veel', g, '4' FROM generate_series(1, {VEEL}) g"
VEEL_EIGENDOM_WEG = "DELETE FROM motomo_data.perceel__eigendom WHERE identificatie = 'veel'"
PERCEEL_ERBIJ = (
    "INSERT INTO motomo_data.perceel VALUES ('p2', 'x', 'SRID=4326;POLYGON((5.2 52, 5.3 52, 5.3 52.1, 5.2 52))')"
)
PERCEEL_WEG = "DELETE FROM motomo_data.perceel WHERE identificatie = 'p2'"


def qgz_met_sleutels(project):
    """Een `.qgz` zoals motomo het levert, met precies de lagen en sleutels (`motomo/key`) van `project`. De plugin
    maakt de sleutel uit tabel, geometriekolom en filter van de bron."""
    lagen = boom = ""
    for laag in (knoop.layer() for knoop in project.layerTreeRoot().findLayers()):
        tabel, kolom, filter_ = laag.customProperty(layers.KEY_PROPERTY).split("|")
        plek = f'"motomo_data"."{tabel}"' + (f" ({kolom})" if kolom else "")
        bron_ = f"dbname='klant' table={plek} sql={filter_}"
        lagen += (
            f"<maplayer><id>{escape(laag.id())}</id><datasource>{escape(bron_)}</datasource>"
            f"<layername>{escape(laag.name())}</layername><provider>postgres</provider></maplayer>"
        )
        boom += f'<layer-tree-layer id="{escape(laag.id())}"/>'
    uit = BytesIO()
    with zipfile.ZipFile(uit, "w") as z:
        qgs = f"<qgis><layer-tree-group>{boom}</layer-tree-group><projectlayers>{lagen}</projectlayers></qgis>"
        z.writestr("motomo.qgs", qgs)
    return uit.getvalue()


@pytest.fixture
def kaart(opzet, routes, plugin, monkeypatch):  # noqa: F811
    """Een offline map, gemaakt op `OUD` en geopend in QGIS met de plugin; verversen gebeurt op `NU`. `inloggen` zet
    per tabel hoe nieuw de bron is en wacht tot er vergeleken is."""
    monkeypatch.setattr(offline_kopie, "_nu", lambda: OUD)
    monkeypatch.setattr(offline_verversen, "_nu", lambda: NU)
    routes.antwoorden[f"/projects/{PID}/qgis"] = qgz_antwoord(qgz_met_sleutels(opzet.project))
    assert opzet.maak(bijgewerkt=lambda: dict.fromkeys(TABELLEN, TOEN)) == ()
    project, tab = QgsProject.instance(), plugin.dock.projecten
    assert project.read(opzet.paden.qgz)

    def inloggen(**bijgewerkt):
        routes.antwoorden["/entities"] = catalogus(**bijgewerkt)
        plugin.sessie.huidig = Session("t", time.time() + 3600, "Organisatie", "Mila")
        plugin.dock.login.sessie_gewijzigd.emit()
        wacht_tot_vergeleken(tab)

    def tot_rust():
        """Wacht op de melding en op de vergelijking erna; geeft de ene melding."""
        pomp(lambda: plugin.meldingen and tab.kopie_ververs_stand == "rust", 60)
        wacht_tot_vergeleken(tab)
        (melding,) = plugin.meldingen
        return melding

    return SimpleNamespace(
        project=project,
        tab=tab,
        paneel=tab.kopie_paneel,
        gpkg=opzet.paden.gpkg,
        qgz=opzet.paden.qgz,
        plugin=plugin,
        inloggen=inloggen,
        tot_rust=tot_rust,
    )


def verouderd(kaart):
    return {naam for naam, stand_ in standen_in(kaart.tab).items() if stand_ == VEROUDERD}


def gekopieerd_op(kaart):
    """{(brontabel, geometriekolom): gekopieerd_op} zoals de laag "Gekopieerde tabellen" hem toont."""
    return {(rij["brontabel"], rij["geometriekolom"]): rij["gekopieerd_op"] for rij in laag_op(LAAG_OVER).getFeatures()}


def inhoud():
    return {naam: sorted(rij["id"] for rij in laag_op(naam).getFeatures()) for naam in VAN_GEMENGD}


def test_verversen_van_begin_tot_eind(kaart):
    project, gpkg = kaart.project, kaart.gpkg
    oude_inhoud = {"Eén vlak": ["vlak"], "Lijnen": ["multilijn"], "Vlakken": ["boogvlak", "vlak"]}
    nieuwe_inhoud = {
        "Eén vlak": ["vlak"],
        "Lijnen": ["multilijn", "nieuwe lijn"],
        "Vlakken": ["boogvlak", "nieuw", "vlak"],
    }
    with bron_met(WIJZIG_GEMENGD, HERSTEL_GEMENGD):
        kaart.inloggen(gemengd=NIEUWER)
        assert verouderd(kaart) == set(VAN_GEMENGD)
        assert inhoud() == oude_inhoud
        datums = gekopieerd_op(kaart)
        assert len(datums) > 1 and set(datums.values()) == {OUD}
        anders = {tabel: tabel_stand(gpkg, tabel) for tabel in lees_kopie(gpkg).keys() - {"gemengd"}}
        voor, qgz = stand(project), Path(kaart.qgz).read_bytes()
        assert voor["gewijzigd"] is False

        kaart.paneel.ververs.click()
        melding = kaart.tot_rust()

    assert melding == op.VERVERST.format(lagen=", ".join(VAN_GEMENGD))
    nieuwe_datums = datums | {("gemengd", "geometrie"): NU}

    def controleer_lagen():
        assert inhoud() == nieuwe_inhoud
        assert {naam: laag_op(naam).featureCount() for naam in VAN_GEMENGD} == {
            naam: len(rijen) for naam, rijen in nieuwe_inhoud.items()
        }
        (vlak,) = laag_op("Eén vlak").getFeatures()  # dezelfde rij, met de waarde van nu
        assert "gewijzigd" in str(vlak["soorten"])
        assert gekopieerd_op(kaart) == nieuwe_datums
        assert all(laag.isValid() for laag in project.mapLayers().values())
        assert not project.isDirty()

    controleer_lagen()
    assert set(standen_in(kaart.tab).values()) == {ACTUEEL}
    assert not kaart.paneel.ververs.isEnabled()
    na = stand(project)
    for onderdeel in voor.keys() - {"bewerking"}:  # daar staat het aantal rijen in
        assert na[onderdeel] == voor[onderdeel], onderdeel
    assert lees_kopie(gpkg)["gemengd"] == Kopie("gemengd", "geometrie", NU, NIEUWER, 6)
    assert {tabel: tabel_stand(gpkg, tabel) for tabel in anders} == anders
    assert Path(kaart.qgz).read_bytes() == qgz
    assert resten(gpkg) == []

    # Opnieuw geopend en uitgelogd: het bestand zelf is ververst, niet alleen wat QGIS toonde.
    project.clear()
    kaart.plugin.sessie.huidig = None
    kaart.plugin.dock.login.sessie_gewijzigd.emit()
    assert project.read(kaart.qgz)
    controleer_lagen()
    assert standen_in(kaart.tab) == datum_per_laag(project)
    controleer_heel(gpkg)


@pytest.fixture
def poort(monkeypatch):
    """De taak staat stil terwijl GDAL de tweede van twee tabellen schrijft (`halverwege`), tot `door`."""
    p = SimpleNamespace(halverwege=threading.Event(), door=threading.Event(), gemeld=[])

    class TaakMetPoort(offline_verversen.VerversTask):
        def setProgress(self, waarde):
            p.gemeld.append(waarde)
            if waarde > 60:
                p.halverwege.set()
                p.door.wait(60)
            super().setProgress(waarde)

    monkeypatch.setattr(projects_tab, "VerversTask", TaakMetPoort)
    yield p
    p.door.set()


def test_afbreken_halverwege_op_een_echte_map(kaart, poort):
    gpkg = kaart.gpkg
    with bron_met(WIJZIG_GEMENGD, HERSTEL_GEMENGD), bron_met(VEEL_EIGENDOM, VEEL_EIGENDOM_WEG):
        kaart.inloggen(gemengd=NIEUWER, perceel__eigendom=NIEUWER)
        assert verouderd(kaart) == {*VAN_GEMENGD, "Eigendom"}
        oud = tabel_stand(gpkg, "perceel__eigendom")
        try:
            kaart.paneel.ververs.click()
            regel = ov.TABEL_REGEL.format(nummer=2, totaal=2, tabel="perceel__eigendom")
            pomp(lambda: poort.halverwege.is_set() and kaart.paneel.voortgang.text() == regel, 60)
            kaart.paneel.annuleren.click()
        finally:
            poort.door.set()  # ook als de test faalt: de taak mag niet blijven wachten
        melding = kaart.tot_rust()

    assert 60 < poort.gemeld[-1] < 90  # GDAL stopte midden in de tabel
    assert melding == f"{op.VERVERST.format(lagen=', '.join(VAN_GEMENGD))} {op.GESTOPT}"
    assert verouderd(kaart) == {"Eigendom"}
    assert {standen_in(kaart.tab)[naam] for naam in VAN_GEMENGD} == {ACTUEEL}
    assert laag_op("Vlakken").featureCount() == 3
    assert lees_kopie(gpkg)["gemengd"].gekopieerd_op == NU
    assert tabel_stand(gpkg, "perceel__eigendom") == oud and oud[2].gekopieerd_op == OUD
    assert laag_op("Eigendom").featureCount() == 2
    assert resten(gpkg) == []
    controleer_heel(gpkg)


@pytest.mark.parametrize("hoe", ["dock dicht", "uitloggen"])
def test_stoppen_zonder_annuleren_op_een_echte_map(kaart, poort, monkeypatch, hoe):
    """De taak schrijft nog als het tabblad haar loslaat: het paneel leest het bestand pas na haar einde."""
    gpkg, tab, dock = kaart.gpkg, kaart.tab, kaart.plugin.dock
    gelezen, echt = [], projects_tab.offline_lagen

    def lees(project):
        gelezen.append(poort.door.is_set())
        return echt(project)

    dock.tabs.setCurrentWidget(tab)
    dock.parentWidget().show()
    dock.show()
    assert tab.isVisible()
    with bron_met(WIJZIG_GEMENGD, HERSTEL_GEMENGD), bron_met(VEEL_EIGENDOM, VEEL_EIGENDOM_WEG):
        kaart.inloggen(gemengd=NIEUWER, perceel__eigendom=NIEUWER)
        oud = tabel_stand(gpkg, "perceel__eigendom")
        datums = gekopieerd_op(kaart)
        try:
            kaart.paneel.ververs.click()
            pomp(poort.halverwege.is_set, 60)
            pomp(lambda: laag_op("Vlakken").featureCount() == 3)
            (taak,) = [t for t in tab._beheer.taken if isinstance(t, offline_verversen.VerversTask)]
            monkeypatch.setattr(projects_tab, "offline_lagen", lees)
            if hoe == "dock dicht":
                dock.close()
                dock.show()  # meteen weer open: vergelijken wacht ook
                pomp(lambda: not tab.bezig, 30)
            else:
                kaart.plugin.sessie.huidig = None
                dock.login.sessie_gewijzigd.emit()
            tab._lagen_bijwerken()
            QCoreApplication.processEvents()
            assert taak.isCanceled() and taak in tab._beheer.taken and gelezen == []
            assert not kaart.paneel.ververs.isEnabled()
        finally:
            poort.door.set()
        pomp(lambda: gelezen and not tab._beheer.taken and not tab.bezig, 60)

    assert all(gelezen)
    nieuw = datums | {("gemengd", "geometrie"): NU}
    assert set(datums.values()) == {OUD} and gekopieerd_op(kaart) == nieuw
    assert kaart.plugin.meldingen == []
    assert laag_op("Vlakken").featureCount() == 3 and laag_op("Eigendom").featureCount() == 2
    assert tabel_stand(gpkg, "perceel__eigendom") == oud
    assert resten(gpkg) == []
    controleer_heel(gpkg)
    if hoe == "dock dicht":
        wacht_tot_vergeleken(tab)
        assert verouderd(kaart) == {"Eigendom"} and kaart.paneel.ververs.isEnabled()
    else:
        assert standen_in(tab) == datum_per_laag(kaart.project)
        assert kaart.paneel.ververs.toolTip() == op.TIP_GEEN_SESSIE
        kaart.inloggen(gemengd=NIEUWER, perceel__eigendom=NIEUWER)
        assert kaart.paneel.ververs.isEnabled()


def test_per_laag_op_een_echte_map(kaart):
    gpkg = kaart.gpkg
    with bron_met(PERCEEL_ERBIJ, PERCEEL_WEG), bron_met(WIJZIG_GEMENGD, HERSTEL_GEMENGD):
        kaart.inloggen()
        assert set(standen_in(kaart.tab).values()) == {ACTUEEL}
        assert not kaart.paneel.ververs.isEnabled()
        anders = {tabel: tabel_stand(gpkg, tabel) for tabel in lees_kopie(gpkg).keys() - {"perceel__geometry"}}
        datums = gekopieerd_op(kaart)
        kaart.plugin.dock.show()
        (menu,) = toon_menu(kaart.paneel, list(standen_in(kaart.tab)).index(NIEUWE_NAAM))
        (actie,) = menu.actions()
        assert actie.isEnabled()
        actie.trigger()
        menu.close()
        melding = kaart.tot_rust()

    assert melding == op.VERVERST.format(lagen=NIEUWE_NAAM)
    assert set(datums.values()) == {OUD}
    assert gekopieerd_op(kaart) == datums | {("perceel", "geometry"): NU}
    assert laag_op(NIEUWE_NAAM).featureCount() == 2
    assert anders and {tabel: tabel_stand(gpkg, tabel) for tabel in anders} == anders
    assert set(standen_in(kaart.tab).values()) == {ACTUEEL}


def test_eigen_laag_in_bewerking_op_een_echte_map(kaart):
    """Een laag die het lid zelf toevoegde, met een wijziging die nog niet is opgeslagen: na een wissel zou opslaan die
    in de nieuwe inhoud zetten. De andere verouderde tabel gaat wel door."""
    gpkg = kaart.gpkg
    eigen = QgsVectorLayer(f"{gpkg}|layername=gemengd", "Zelf", "ogr")
    assert eigen.isValid() and kaart.project.addMapLayer(eigen) is not None
    with bron_met(WIJZIG_GEMENGD, HERSTEL_GEMENGD), bron_met(EIGENDOM_ERBIJ, EIGENDOM_WEG):
        kaart.inloggen(gemengd=NIEUWER, perceel__eigendom=NIEUWER)
        oud = tabel_stand(gpkg, "gemengd")
        assert eigen.startEditing()
        (rij,) = eigen.getFeatures("\"id\" = 'vlak'")
        kolom = eigen.fields().indexOf("id")
        assert eigen.changeAttributeValue(rij.id(), kolom, "van mij")

        kaart.paneel.ververs.click()
        melding = kaart.tot_rust()

    reden = REDEN_IN_BEWERKING[:-1]
    assert melding == " ".join((
        op.VERVERST.format(lagen="Eigendom"),
        op.NIET_VERVERST.format(lagen="; ".join(f"{naam} ({reden})" for naam in VAN_GEMENGD)),
    ))
    assert tabel_stand(gpkg, "gemengd") == oud and oud[2].gekopieerd_op == OUD
    assert verouderd(kaart) == set(VAN_GEMENGD)
    assert lees_kopie(gpkg)["perceel__eigendom"] == Kopie("perceel__eigendom", "", NU, NIEUWER, 3)
    assert laag_op("Eigendom").featureCount() == 3
    assert eigen.isEditable() and eigen.isModified()
    assert eigen.getFeature(rij.id())["id"] == "van mij"
    assert eigen.rollBack()
    assert resten(gpkg) == []
    controleer_heel(gpkg)


@pytest.mark.parametrize("wanneer", ["tijdens het kopiëren", "na het kopiëren"])
def test_laag_in_bewerking_tijdens_het_verversen(kaart, monkeypatch, wanneer):
    """De taak loopt al als het lid een laag op de tweede tabel in bewerking zet. Opslaan daarna komt in de oude
    inhoud terecht, niet in een nieuwe."""
    gpkg, bereikt, door = kaart.gpkg, threading.Event(), threading.Event()

    class TaakMetPoort(offline_verversen.VerversTask):
        def setProgress(self, waarde):
            if waarde > 60 and wanneer == "tijdens het kopiëren":
                bereikt.set()
                door.wait(60)
            super().setProgress(waarde)

        def _vraag_bijgewerkt(self):
            if aanbouw_tabel("perceel__eigendom") in resten(gpkg):
                bereikt.set()
                door.wait(60)
            return super()._vraag_bijgewerkt()

    monkeypatch.setattr(projects_tab, "VerversTask", TaakMetPoort)
    eigen = QgsVectorLayer(f"{gpkg}|layername=perceel__eigendom", "Zelf", "ogr")
    assert eigen.isValid() and kaart.project.addMapLayer(eigen) is not None
    with bron_met(WIJZIG_GEMENGD, HERSTEL_GEMENGD), bron_met(VEEL_EIGENDOM, VEEL_EIGENDOM_WEG):
        kaart.inloggen(gemengd=NIEUWER, perceel__eigendom=NIEUWER)
        oud = tabel_stand(gpkg, "perceel__eigendom")
        try:
            kaart.paneel.ververs.click()
            pomp(bereikt.is_set, 60)
            assert not eigen.isEditable() and eigen.startEditing()
        finally:
            door.set()
        melding = kaart.tot_rust()

    reden = REDEN_IN_BEWERKING[:-1]
    assert melding == " ".join((
        op.VERVERST.format(lagen=", ".join(VAN_GEMENGD)),
        op.NIET_VERVERST.format(lagen=f"Eigendom ({reden}); Zelf ({reden})"),
    ))
    assert tabel_stand(gpkg, "perceel__eigendom") == oud and oud[2].gekopieerd_op == OUD
    assert lees_kopie(gpkg)["gemengd"].gekopieerd_op == NU
    # Niet `featureCount()`: QGIS telt ook zonder verversen verkeerd als een andere laag in het bestand in bewerking is.
    assert inhoud()["Vlakken"] == ["boogvlak", "nieuw", "vlak"]
    assert resten(gpkg) == []
    (rij,) = eigen.getFeatures("\"volgnummer\" = 1")
    assert eigen.changeAttributeValue(rij.id(), eigen.fields().indexOf("aard"), "van mij") and eigen.commitChanges()
    assert vraag(gpkg, 'SELECT count(*), max(aard) FROM "perceel__eigendom"') == [(2, "van mij")]
    controleer_heel(gpkg)
