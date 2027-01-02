# SPDX-License-Identifier: GPL-2.0-or-later
import os
import sys
from pathlib import Path

import pytest
from qgis.core import QgsCredentials
from qgis.PyQt.QtWidgets import QMainWindow
from qgis.testing import start_app

# De qgis-tests hergebruiken de testdubbels uit tests/unit (FakeTokens, json_response).
sys.path.append(str(Path(__file__).parents[1] / "unit"))

start_app()


@pytest.fixture(autouse=True)
def eigen_pg_map(tmp_path):
    """Elke test een eigen map voor de services van de plugin en geen PGSYSCONFDIR van een vorige test (initGui in
    test_plugin_loads zet hem): anders krijgen lagen een service naar de host uit de testlogin en maakt QGIS echt
    verbinding met die host. Zonder de fixture `monkeypatch`: die zou anders vóór de fixtures van een testmodule
    opgezet worden en pas ná hun opruimen terugzetten (test_store)."""
    from motomo.core import tls

    echt, oud = tls.pg_map, os.environ.pop("PGSYSCONFDIR", None)
    tls.pg_map = lambda: str(tmp_path / "motomo-pg")
    yield
    tls.pg_map = echt
    os.environ.pop("PGSYSCONFDIR", None)
    if oud is not None:
        os.environ["PGSYSCONFDIR"] = oud


@pytest.fixture(autouse=True)
def lagen_zonder_database(request):
    """De meeste tests hebben geen database: hun lagen zijn ongeldig (host `.example` of `.invalid`) en de controle
    van de database zou mislukken. Ze kijken naar de boom, de stijl, de bron en de meldingen. Daarom telt hier elke
    laag als geldig en controleert Zet op de database niet (`check_database` geeft None, zoals na een onverwachte
    fout) en leest hij er geen eigen standaardstijlen uit (`read_own_defaults` geeft niets). Het tabblad Stijlen vindt
    geen stijlopslag (`stijlopslag.lees` en `lees_qml`), en schrijven is een fout van de test. Een test met
    `@pytest.mark.echte_lagen` krijgt het echte gedrag. Zonder `monkeypatch`, om dezelfde reden als `eigen_pg_map`."""
    if request.node.get_closest_marker("echte_lagen"):
        yield
        return
    from motomo.core import layers, stijlopslag

    geldig, controle, standaarden = layers.is_valid, layers.check_database, layers.read_own_defaults
    lees, lees_qml = stijlopslag.lees, stijlopslag.lees_qml
    bewaar, verwijder = stijlopslag.bewaar, stijlopslag.verwijder
    maak_standaard, geen_standaard = stijlopslag.maak_standaard, stijlopslag.geen_standaard

    def bewaar_niet(verbinding, gebruiker, tabel, geometriekolom, geometrietype, naam, qml, sld, was_standaard=None):
        raise AssertionError("schrijft naar de database")

    def wijzig_niet(verbinding, gebruiker, stijl_id):
        raise AssertionError("schrijft naar de database")

    layers.is_valid = lambda laag: True
    layers.check_database = lambda qgz, authcfg: None
    layers.read_own_defaults = lambda qgz, authcfg: {}
    stijlopslag.lees = lambda verbinding, gebruiker: stijlopslag.Gelezen((), False)
    stijlopslag.lees_qml = lambda verbinding, stijl_id: ""
    stijlopslag.bewaar = bewaar_niet
    stijlopslag.maak_standaard = stijlopslag.geen_standaard = stijlopslag.verwijder = wijzig_niet
    yield
    layers.is_valid, layers.check_database, layers.read_own_defaults = geldig, controle, standaarden
    stijlopslag.lees, stijlopslag.lees_qml = lees, lees_qml
    stijlopslag.bewaar, stijlopslag.verwijder = bewaar, verwijder
    stijlopslag.maak_standaard, stijlopslag.geen_standaard = maak_standaard, geen_standaard


@pytest.fixture(autouse=True)
def verbindingen_dicht(request):
    """Sluit na elke test met de database wat de logins van de leden nog open hebben. De verbindingspool van QGIS houdt
    een ongebruikte verbinding 60 seconden vast, per verbindingstekst, en die is hier per test anders (een eigen
    `authcfg`); legen kan niet vanuit Python. Op een snelle machine liepen zo meer dan 97 verbindingen op, en dan
    weigert PostgreSQL de volgende. Opgezet vóór de fixtures van een testmodule, dus dit loopt nadat die hun lagen
    weghaalden."""
    yield
    host, beheer = os.environ.get("MOTOMO_TEST_PG"), os.environ.get("MOTOMO_TEST_PG_BEHEER")
    if not (host and beheer and request.node.get_closest_marker("echte_lagen")):
        return
    import psycopg2

    c = psycopg2.connect(host=host, dbname="klant", user="postgres", password=beheer, sslmode="require")
    c.autocommit = True
    c.cursor().execute(
        "SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity "
        "WHERE backend_type = 'client backend' AND usename <> 'postgres'"
    )
    c.close()


class Spion(QgsCredentials):
    """Elk venster "Enter Credentials" komt hier binnen in plaats van op het scherm; het antwoord is annuleren."""

    def __init__(self):
        super().__init__()
        self.vragen = []

    def request(self, realm, username, password, message=None, requestCredentials=True):
        geheim = os.environ.get("MOTOMO_TEST_PG_WACHTWOORD") or "\0"
        self.vragen.append((realm.replace(geheim, "<geheim>"), (message or "").replace(geheim, "<geheim>")))
        return False, username, password

    def requestMasterPassword(self, password, stored=False):
        return False, password


_SPION: list[Spion] = []  # vastgehouden tot het proces stopt: QgsCredentials::instance() blijft ernaar wijzen


@pytest.fixture(scope="session")
def spion():
    """Eén Spion voor de hele sessie, nooit losgelaten. Een Spion per module werd aan het einde van zijn module
    opgeruimd terwijl QgsCredentials er nog naar wees; de volgende vraag om inloggegevens las dan vrijgegeven geheugen
    (segfault in 3.44 als de databasetests en de rest in één run draaien)."""
    if not _SPION:
        s = Spion()
        s.setInstance(s)
        _SPION.append(s)
    return _SPION[0]


class FakeIface:
    """Net genoeg van QgisInterface voor de plugin: een hoofdvenster waar docks aan hangen."""

    def __init__(self):
        self.window = QMainWindow()
        self.brug = None  # de QgsLayerTreeMapCanvasBridge; geen kaart in de meeste tests

    def layerTreeCanvasBridge(self):
        return self.brug

    def mainWindow(self):
        return self.window

    def addDockWidget(self, area, dock):
        self.window.addDockWidget(area, dock)

    def removeDockWidget(self, dock):
        self.window.removeDockWidget(dock)


@pytest.fixture
def iface():
    return FakeIface()
