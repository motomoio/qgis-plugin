# SPDX-License-Identifier: GPL-2.0-or-later
"""De kopie van de brontabellen naar een GeoPackage, tegen een echte PostGIS met TLS (motomoio/core#4838).

Draait met dezelfde database als test_herverbinden.py (CI-job `herverbinden`, `scripts/ci/postgis-tls.sh`); zonder
die omgeving wordt de module overgeslagen.
"""

import os
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest
from osgeo import gdal, ogr
from qgis.core import NULL, QgsApplication, QgsVectorLayer
from qgis.PyQt.QtCore import QCoreApplication, Qt
from test_herverbinden import BEHEER, HOST, WACHTWOORD, breek_verbindingen_af
from test_ongeldige_laag import (
    beheer,
    db,  # noqa: F401 - fixture
    in_werkthread,
)
from test_projects_tab import pomp

from motomo.api.catalog import DbLogin
from motomo.core import layers, stijlopslag, tls
from motomo.core.offline_inventaris import REDEN_BESTAAT_NIET, REDEN_GEEN_LEESRECHT, Brontabel
from motomo.core.offline_kopie import gpkg_tabel, paden
from motomo.tasks import offline_kopie
from motomo.tasks.offline_kopie import MOTOMO_KOPIE, Gekopieerd, KopieFout, OfflineKopieTask, leesbaar

pytestmark = [
    pytest.mark.skipif(not (HOST and WACHTWOORD and BEHEER), reason="geen PostGIS (scripts/ci/postgis-tls.sh)"),
    pytest.mark.echte_lagen,
]

SCHRIJVER = os.environ.get("MOTOMO_TEST_PG_SCHRIJVER", "")  # een tweede lid
FOUT_WACHTWOORD = "fout-wachtwoord-4838"
VROEG = "2026-12-30T10:00:00.000Z"
LAAT = "2026-12-30T11:00:00.000Z"
LATER = "2026-12-30T12:00:00.000Z"


def bron(tabel, kolom=""):
    return Brontabel(tabel, kolom, gpkg_tabel(tabel, kolom), None, ())


GEMENGD = bron("gemengd", "geometrie")
HULPLIJN = bron("gemengd", "hulplijn")
EIGENDOM = bron("perceel__eigendom")
ALLE = (GEMENGD, HULPLIJN, EIGENDOM)


def login_van(gebruiker="meting", wachtwoord=WACHTWOORD):
    return DbLogin(gebruiker, wachtwoord, HOST, 5432, "klant", "verify-full")


def vraag(sql):
    import psycopg2

    c = psycopg2.connect(host=HOST, dbname="klant", user="meting", password=WACHTWOORD, sslmode="require")
    try:
        cur = c.cursor()
        cur.execute(sql)
        return cur.fetchall()
    finally:
        c.close()


@pytest.fixture
def doel(tmp_path):
    ouder = tmp_path / "kopie"
    ouder.mkdir()
    return paden(str(ouder), "Proef")


@pytest.fixture
def maak(db, doel):  # noqa: F811
    """Een taak met de service en de login van de plugin; `taak.uitkomst` krijgt wat `klaar` kreeg."""

    def bouw(tabellen=ALLE, bijgewerkt=dict, wachtwoord=WACHTWOORD, klasse=OfflineKopieTask):
        service = tls.service_for(db(wachtwoord))
        taak = klasse(tabellen, doel, login_van(wachtwoord=wachtwoord), service, bijgewerkt)
        taak.uitkomst = []
        taak.klaar = lambda fout, resultaat: taak.uitkomst.append((fout, resultaat))
        return taak

    return bouw


@pytest.fixture
def groot():
    """Een tabel die in meer dan één keer wordt opgehaald."""
    beheer(
        "DROP TABLE IF EXISTS motomo_data.groot;"
        "CREATE TABLE motomo_data.groot AS SELECT g AS id, md5(g::text) AS naam, "
        "ST_SetSRID(ST_MakePoint(5, 52), 4326)::geometry(Point, 4326) AS geometrie FROM generate_series(1, 50000) g;"
        "GRANT SELECT ON motomo_data.groot TO meting"
    )
    yield bron("groot", "geometrie")
    beheer("DROP TABLE motomo_data.groot")


def draai(taak):
    QgsApplication.taskManager().addTask(taak)
    pomp(lambda: bool(taak.uitkomst), 60)
    return taak.uitkomst[0]


@contextmanager
def logboek():
    """Alles wat in het logboek van QGIS komt, in elke categorie."""
    berichten = []

    def ontvang(tekst, tag, _niveau):
        berichten.append(f"{tag}: {tekst}")

    signaal = QgsApplication.messageLog().messageReceived[str, str, "Qgis::MessageLevel"]
    signaal.connect(ontvang)
    try:
        yield berichten
        QCoreApplication.processEvents()
    finally:
        signaal.disconnect(ontvang)


def gpkg(doel, tabel):
    laag = QgsVectorLayer(f"{doel.gpkg}|layername={tabel}", tabel, "ogr")
    assert laag.isValid()
    return laag


def geometrieen(laag):
    return {
        f["id"]: None if f.geometry().isNull() else bytes(f.geometry().asWkb()).hex()
        for f in laag.getFeatures()
    }


def test_kopie_is_byte_gelijk(maak, doel):
    taak = maak()
    fout, resultaat = draai(taak)

    assert fout is None and taak.fout is None
    assert resultaat == taak.resultaat
    assert os.listdir(doel.map) == [os.path.basename(doel.gpkg)]
    assert [(g.brontabel, g.geometriekolom, g.gpkg_tabel, g.rijen) for g in resultaat] == [
        ("gemengd", "geometrie", "gemengd", 4),
        ("gemengd", "hulplijn", "gemengd__hulplijn", 4),
        ("perceel__eigendom", "", "perceel__eigendom", 2),
    ]
    for kolom, tabel in (("geometrie", "gemengd"), ("hulplijn", "gemengd__hulplijn")):
        verwacht = dict(vraag(f"SELECT id, encode(ST_AsBinary({kolom}, 'NDR'), 'hex') FROM motomo_data.gemengd"))
        laag = gpkg(doel, tabel)
        assert geometrieen(laag) == verwacht
        assert laag.crs().authid() == "EPSG:4326"
        assert laag.dataProvider().geometryColumnName() == kolom
    assert gpkg(doel, "gemengd").fields().names() == ["fid", "id", "soorten", "details"]
    eigendom = gpkg(doel, "perceel__eigendom")
    assert not eigendom.isSpatial()
    assert sorted((f["identificatie"], f["volgnummer"], f["aard"]) for f in eigendom.getFeatures()) == [
        ("p1", 1, "2"),
        ("p1", 2, "10"),
    ]


def test_motomo_kopie(maak, doel):
    aanroepen = []

    def bijgewerkt():
        aanroepen.append(1)
        # Voor de eerste tabel en na elke tabel. De bron is ververst tijdens elke kopie van `gemengd`.
        return {"gemengd": (VROEG, LAAT, LATER)[min(len(aanroepen), 3) - 1]}

    fout, resultaat = draai(maak(bijgewerkt=bijgewerkt))
    nu = datetime.now(timezone.utc)

    assert fout is None
    assert len(aanroepen) == 4
    laag = gpkg(doel, MOTOMO_KOPIE)
    assert laag.fields().names() == ["fid", "brontabel", "geometriekolom", "gekopieerd_op", "bron_bijgewerkt", "rijen"]
    rijen = list(laag.getFeatures())
    assert [(r["brontabel"], r["geometriekolom"], r["bron_bijgewerkt"], r["rijen"]) for r in rijen] == [
        ("gemengd", "geometrie", VROEG, 4),
        ("gemengd", "hulplijn", LAAT, 4),
        ("perceel__eigendom", "", NULL, 2),
    ]
    assert [g.bron_bijgewerkt for g in resultaat] == [VROEG, LAAT, None]
    for rij in rijen:
        assert rij["gekopieerd_op"].endswith("Z")
        moment = datetime.fromisoformat(rij["gekopieerd_op"][:-1] + "+00:00")
        assert timedelta(0) <= nu - moment < timedelta(minutes=1)


def test_een_onleesbaar_tijdstip_telt_als_onbekend(maak):
    fout, resultaat = draai(maak((EIGENDOM,), lambda: {"perceel__eigendom": "gisteren"}))
    assert fout is None
    assert resultaat[0].bron_bijgewerkt is None


def test_tekst_kolommen(maak):
    _fout, resultaat = draai(maak())
    assert resultaat[0] == Gekopieerd("gemengd", "geometrie", "gemengd", 4, None, ("soorten", "details"))
    assert [g.tekst_kolommen for g in resultaat[1:]] == [("soorten", "details"), ()]


def test_annuleren_laat_niets_achter(maak, doel):
    taak = maak()
    begonnen = []

    def begin(nummer, totaal, tabel):
        begonnen.append((nummer, totaal, tabel))
        if nummer == 2:
            taak.cancel()

    taak.tabel_begonnen.connect(begin, Qt.ConnectionType.DirectConnection)
    assert draai(taak) == (None, None)
    assert begonnen == [(1, 3, "gemengd"), (2, 3, "gemengd")]
    assert taak.resultaat == () and taak.fout is None
    assert not os.path.exists(doel.map)


class HalverwegeTaak(OfflineKopieTask):
    """Roept `halverwege()` één keer aan terwijl GDAL een tabel schrijft."""

    halverwege = None

    def setProgress(self, waarde):
        if waarde > 20 and self.halverwege is not None:
            doe, self.halverwege = self.halverwege, None
            doe()
        super().setProgress(waarde)


def test_annuleren_tijdens_een_tabel_laat_niets_achter(maak, doel, groot):
    taak = maak((groot,), klasse=HalverwegeTaak)
    taak.halverwege = taak.cancel
    assert draai(taak) == (None, None)
    assert taak.halverwege is None
    assert not os.path.exists(doel.map)


def test_een_verbinding_die_wegvalt_geeft_geen_halve_tabel_en_lekt_niets(maak, doel, groot, capfd):
    taak = maak((groot,), klasse=HalverwegeTaak)
    taak.halverwege = breek_verbindingen_af
    with logboek() as berichten:
        fout, resultaat = draai(taak)
    assert taak.halverwege is None
    assert isinstance(fout, KopieFout) and resultaat is None
    assert fout.tekst == offline_kopie.MISLUKT
    assert not os.path.exists(doel.map)
    assert berichten == [f"motomo: {offline_kopie.TITEL}: _GdalFout"]
    uit, err = capfd.readouterr()
    assert err == ""
    # Het logboek van QGIS schrijft in de tests ook naar stdout: alleen onze eigen regel, niets van de server.
    assert [r for r in uit.splitlines() if offline_kopie.TITEL not in r] == []
    assert WACHTWOORD not in uit and HOST not in uit


def test_de_bron_sluit_in_stilte(maak, monkeypatch, capfd):
    """Wat GDAL bij het sluiten van de verbinding meldt, komt ook niet naar buiten."""

    class LuidruchtigeBron:
        def __del__(self):
            gdal.Error(gdal.CE_Failure, gdal.CPLE_AppDefined, "geheim bij het sluiten")

    taak = maak((EIGENDOM,))
    monkeypatch.setattr(taak, "_open_bron", LuidruchtigeBron)
    with logboek() as berichten:
        fout, _resultaat = draai(taak)  # de kopie zelf mislukt: dit is geen bron van GDAL
    assert isinstance(fout, KopieFout)
    uit, err = capfd.readouterr()
    assert "geheim" not in "".join((uit, err, *berichten))


@pytest.mark.parametrize("aan", [True, False])
def test_zonder_exceptionmgr_van_gdal(maak, doel, monkeypatch, capfd, aan):
    """GDAL ouder dan 3.7 heeft geen `ExceptionMgr`; de instelling van een ander blijft zoals ze was."""
    was = gdal.GetUseExceptions()
    (gdal.UseExceptions if aan else gdal.DontUseExceptions)()
    try:
        monkeypatch.delattr(gdal, "ExceptionMgr")
        monkeypatch.delattr(ogr, "ExceptionMgr")
        fout, resultaat = draai(maak())
        assert fout is None
        assert [g.rijen for g in resultaat] == [4, 4, 2]
        assert gpkg(doel, MOTOMO_KOPIE).featureCount() == 3
        assert bool(gdal.GetUseExceptions()) is aan and bool(ogr.GetUseExceptions()) is aan
        assert capfd.readouterr().err == ""
    finally:
        (gdal.UseExceptions if was else gdal.DontUseExceptions)()


def test_fout_laat_niets_achter_en_lekt_niets(maak, doel, spion, capfd):
    vragen = len(spion.vragen)
    taak = maak(wachtwoord=FOUT_WACHTWOORD)
    with logboek() as berichten:
        fout, resultaat = draai(taak)

    assert isinstance(fout, KopieFout) and resultaat is None
    assert fout.tekst == offline_kopie.GEEN_VERBINDING
    assert fout.__context__ is None and fout.__cause__ is None
    assert not os.path.exists(doel.map)
    assert [b for b in berichten if b.startswith("motomo: ")]
    assert len(spion.vragen) == vragen  # QGIS vraagt niet om een login
    uit, err = capfd.readouterr()
    for tekst in (fout.tekst, str(fout), repr(fout), *berichten, uit, err):
        assert FOUT_WACHTWOORD not in tekst
        assert HOST not in tekst


def test_bestaande_map_wordt_niet_overschreven(maak, doel):
    os.mkdir(doel.map)
    with open(doel.gpkg, "w") as f:
        f.write("van de gebruiker")
    fout, resultaat = draai(maak())
    assert isinstance(fout, KopieFout) and resultaat is None
    assert fout.tekst == offline_kopie.MAP_BESTAAT
    assert os.listdir(doel.map) == [os.path.basename(doel.gpkg)]
    with open(doel.gpkg) as f:
        assert f.read() == "van de gebruiker"


def test_een_map_die_niet_te_maken_is_geeft_een_melding(maak, doel):
    os.rmdir(os.path.dirname(doel.map))
    fout, _resultaat = draai(maak())
    assert isinstance(fout, KopieFout)
    assert fout.tekst == offline_kopie.MAP_NIET_GEMAAKT


def test_leesbaar(db):  # noqa: F811
    authcfg = db()
    tabellen = (
        bron("verboden"),
        bron("bestaat_niet", "geometrie"),
        bron("perceel", "geometry"),
        bron("perceel", "bestaat_niet"),
        *ALLE,
    )
    onleesbaar, werkthread = in_werkthread(lambda: leesbaar(tabellen, authcfg, tls.service_for(authcfg), login_van()))
    assert werkthread
    assert onleesbaar == {
        ("verboden", ""): REDEN_GEEN_LEESRECHT,
        ("bestaat_niet", "geometrie"): REDEN_BESTAAT_NIET,
        ("perceel", "bestaat_niet"): REDEN_BESTAAT_NIET,
    }


def test_leesbaar_zonder_verbinding_is_onbereikbaar(db):  # noqa: F811
    authcfg = db(FOUT_WACHTWOORD)
    with pytest.raises(stijlopslag.Onbereikbaar) as fout:
        leesbaar(ALLE, authcfg, tls.service_for(authcfg), login_van(wachtwoord=FOUT_WACHTWOORD))
    assert FOUT_WACHTWOORD not in str(fout.value) and HOST not in str(fout.value)


def test_leesbaar_geeft_na_een_wissel_van_lid_niet_de_rechten_van_het_vorige_lid(db):  # noqa: F811
    """Eén auth-configuratie per database: QGIS geeft de open verbinding van het vorige lid terug."""
    beheer("GRANT SELECT ON motomo_data.verboden TO schrijver")
    tabellen = (bron("verboden"),)
    vorige = login_van("schrijver", SCHRIJVER)
    authcfg = layers.ensure_db_authcfg(vorige, "db-offline-wissel")
    try:
        assert leesbaar(tabellen, authcfg, tls.service_for(authcfg), vorige) == {}
        nu = login_van()
        assert layers.ensure_db_authcfg(nu, "db-offline-wissel") == authcfg
        with pytest.raises(stijlopslag.AndereLogin):
            leesbaar(tabellen, authcfg, tls.service_for(authcfg), nu)
    finally:
        QgsApplication.authManager().removeAuthenticationConfig(authcfg)
        beheer("REVOKE SELECT ON motomo_data.verboden FROM schrijver")
