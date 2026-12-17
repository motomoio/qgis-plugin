# SPDX-License-Identifier: GPL-2.0-or-later
"""De lagen van motomo na een verbroken verbinding, tegen een echte PostGIS met TLS (docs/METING.md, "TLS").

Draait alleen met een database: `scripts/meting/meet-herverbinden.sh <uitmap> test` zet hem neer (servercertificaat
van een eigen CA, die CA in de systeemopslag van de container) en geeft MOTOMO_TEST_PG (host),
MOTOMO_TEST_PG_WACHTWOORD (login `meting`, alleen lezen) en MOTOMO_TEST_PG_BEHEER (wachtwoord van `postgres`, om de
verbindingen van `meting` af te breken). Zonder die omgeving wordt de module overgeslagen.

Gemeten fout (QGIS 3.44 en 4.4): QGIS geeft bij `authcfg` (Basic) en `sslmode=verify-*` de vertrouwde wortels als
tijdelijk bestand mee en wist dat bestand direct na het verbinden. Valt de verbinding weg, dan herverbindt libpq
(`PQreset`) met de oude opties en vindt het bestand niet meer; en `hasSpatialIndex` (laageigenschappen, processing)
bouwt een verbinding uit de uitgeschreven bron zonder `sslrootcert` en vraagt dan om een login.
"""

import os
import re
import zipfile
from io import BytesIO
from pathlib import Path

import pytest
from qgis.core import (
    QgsApplication,
    QgsCredentials,
    QgsMapRendererParallelJob,
    QgsMapSettings,
    QgsProject,
    QgsRectangle,
)
from qgis.PyQt.QtCore import QCoreApplication, QEventLoop, QSize

from motomo.api.catalog import DbLogin
from motomo.core import layers, tls

HOST = os.environ.get("MOTOMO_TEST_PG", "")
WACHTWOORD = os.environ.get("MOTOMO_TEST_PG_WACHTWOORD", "")
BEHEER = os.environ.get("MOTOMO_TEST_PG_BEHEER", "")
pytestmark = pytest.mark.skipif(not (HOST and WACHTWOORD and BEHEER), reason="geen PostGIS (meet-herverbinden.sh)")

REFERENTIE = Path(__file__).parent / "fixtures" / "referentie-4.4.qgz"
PID = "6f1c1d6a-0000-4000-8000-0000000000aa"


class Spion(QgsCredentials):
    """Elk venster "Enter Credentials" komt hier binnen in plaats van op het scherm; het antwoord is annuleren."""

    def __init__(self):
        super().__init__()
        self.vragen = []

    def request(self, realm, username, password, message=None, requestCredentials=True):
        self.vragen.append((realm.replace(WACHTWOORD, "<geheim>"), (message or "").replace(WACHTWOORD, "<geheim>")))
        return False, username, password

    def requestMasterPassword(self, password, stored=False):
        return False, password


@pytest.fixture(scope="module")
def spion():
    s = Spion()
    s.setInstance(s)
    return s


@pytest.fixture
def opgezet(tmp_path, monkeypatch, spion):
    """Zet de lagen op zoals "Zet op in QGIS": de wortels en de login van de plugin, dan het QGIS-project."""
    monkeypatch.setattr(tls, "pg_map", lambda: str(tmp_path / "profiel met spatie" / "motomo" / "pg"))
    monkeypatch.setenv("PGSYSCONFDIR", "")  # zo zet monkeypatch hem na de test terug zoals hij was
    monkeypatch.delenv("PGSYSCONFDIR")
    tls.ensure_tls_roots()
    QgsApplication.authManager().setMasterPassword("testwachtwoord", True)
    login = DbLogin("meting", WACHTWOORD, HOST, 5432, "klant", "verify-full")
    authcfg = layers.ensure_db_authcfg(login, "db-herverbinden")
    project = QgsProject.instance()
    project.clear()
    layers.import_layers(qgz_voor(HOST), project, PID, "Herverbinden", authcfg)
    lagen = {la.name(): la for la in project.mapLayers().values()}
    yield lagen
    project.clear()
    QgsApplication.authManager().removeAuthenticationConfig(authcfg)


def qgz_voor(host: str) -> bytes:
    """Het referentieproject met de lagen op deze server en `sslmode=verify-full`, zoals motomo ze levert."""
    with zipfile.ZipFile(REFERENTIE) as z:
        tekst = z.read("motomo.qgs").decode("utf-8")
    tekst = re.sub(r"host=\S+", f"host={host}", tekst).replace("sslmode=disable", "sslmode=verify-full")
    uit = BytesIO()
    with zipfile.ZipFile(uit, "w") as z:
        z.writestr("motomo.qgs", tekst)
    return uit.getvalue()


def breek_verbindingen_af() -> int:
    import psycopg2

    c = psycopg2.connect(host=HOST, dbname="klant", user="postgres", password=BEHEER, sslmode="require")
    c.autocommit = True
    cur = c.cursor()
    cur.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = 'meting'")
    n = cur.rowcount
    c.close()
    return n


def teken(laag) -> list[str]:
    """Tekenen en labels in werkthreads, zoals het kaartvenster (QgsPostgresConnPool)."""
    ms = QgsMapSettings()
    ms.setLayers([laag])
    ms.setDestinationCrs(laag.crs())
    ms.setOutputSize(QSize(100, 100))
    ms.setExtent(QgsRectangle(5.11, 52.08, 5.13, 52.10))
    job = QgsMapRendererParallelJob(ms)
    lus = QEventLoop()
    job.finished.connect(lus.quit)
    job.start()
    lus.exec()
    return sorted({e.message for e in job.errors()})


def test_de_lagen_zijn_geldig_en_tekenen(opgezet):
    perceel = opgezet["Perceel"]
    assert perceel.isValid()
    assert teken(perceel) == []


def test_na_een_verbroken_verbinding_blijft_de_laag_werken(opgezet):
    perceel = opgezet["Perceel"]
    assert perceel.isValid()
    assert breek_verbindingen_af() > 0
    # De vaste verbinding van de laag (zoals aantallen, unieke waarden, de omvang)
    assert perceel.dataProvider().uniqueValues(1) == {"Utrecht"}
    # Tekenen en labels in werkthreads, twee keer: de pool hergebruikt zijn verbindingen
    assert teken(perceel) == []
    assert teken(perceel) == []
    # Een tweede laag op dezelfde bron deelt de verbinding van de eerste
    assert perceel.clone().isValid()


def test_laageigenschappen_vragen_niet_om_een_login(opgezet, spion):
    # hasSpatialIndex: het tabblad Informatie van de laageigenschappen en de processing-algoritmen
    voor = len(spion.vragen)
    opgezet["Perceel"].dataProvider().hasSpatialIndex()
    assert spion.vragen[voor:] == []


def test_het_wachtwoord_staat_niet_in_de_bron_of_het_project(opgezet, tmp_path):
    pad = tmp_path / "proef.qgs"
    assert QgsProject.instance().write(str(pad))
    inhoud = pad.read_text(encoding="utf-8")
    assert WACHTWOORD not in inhoud
    for laag in opgezet.values():
        assert WACHTWOORD not in laag.source()
        assert not re.search(r"\b(user|password)=", laag.source())


def test_een_opgeslagen_project_gaat_weer_open_en_werkt_na_een_verbroken_verbinding(opgezet, tmp_path):
    pad = tmp_path / "proef.qgz"
    project = QgsProject.instance()
    assert project.write(str(pad))
    project.clear()
    assert project.read(str(pad))
    [perceel] = [la for la in project.mapLayers().values() if la.name() == "Perceel"]
    assert perceel.isValid()
    assert breek_verbindingen_af() > 0
    assert perceel.dataProvider().uniqueValues(1) == {"Utrecht"}
    assert teken(perceel) == []


def test_zonder_de_plugin_meldt_libpq_dat_de_service_ontbreekt(opgezet, tmp_path, monkeypatch):
    # README en CHANGELOG (review I5): zonder PGSYSCONFDIR van de plugin vindt libpq de service niet.
    pad = tmp_path / "proef.qgz"
    project = QgsProject.instance()
    assert project.write(str(pad))
    project.clear()
    monkeypatch.delenv("PGSYSCONFDIR")
    meldingen = []
    QgsApplication.messageLog().messageReceived.connect(lambda m, *_: meldingen.append(m))
    assert project.read(str(pad))
    QCoreApplication.processEvents()
    [perceel] = [la for la in project.mapLayers().values() if la.name() == "Perceel"]
    assert not perceel.isValid()
    assert any('definition of service "motomo-' in m for m in meldingen)
