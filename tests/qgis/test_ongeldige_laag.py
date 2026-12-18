# SPDX-License-Identifier: GPL-2.0-or-later
"""Zet op tegen een echte PostGIS waarin één tabel uit het project van motomo (nog) niet bestaat (motomoio/core#4431).

Draait met dezelfde database als test_herverbinden.py (CI-job `herverbinden`, `scripts/ci/postgis-tls.sh`); zonder
die omgeving wordt de module overgeslagen. De tabel `motomo_data.drone` maakt en verwijdert de test zelf met de login
`postgres`.

Gemeten vóór het herstel (0.1.3, QGIS 3.44.16 en 4.4.0): de laag op de ontbrekende tabel kwam als ongeldige laag in
het project, telde in `added` mee en daarna als aanwezig, ook nadat de tabel er was.
"""

import socket
import threading
import time

import pytest
from qgis.core import QgsApplication, QgsProject, QgsTask
from qgis.PyQt.QtCore import QCoreApplication
from test_herverbinden import BEHEER, HOST, WACHTWOORD, qgz_voor, spion  # noqa: F401 - spion: geen loginvenster

from motomo.api.catalog import DbLogin
from motomo.core import layers, tls

pytestmark = [
    pytest.mark.skipif(not (HOST and WACHTWOORD and BEHEER), reason="geen PostGIS (scripts/ci/postgis-tls.sh)"),
    pytest.mark.echte_lagen,
]

PID = "6f1c1d6a-0000-4000-8000-0000000000bb"
DRONE = "drone|geometry|"
PERCEEL = "perceel|geometry|"
EIGENDOM = "perceel__eigendom||"


def met_drones(qgz: bytes) -> bytes:
    """Het referentieproject met Meetpunt op de tabel `drone` (die er bij het begin van elke test niet is)."""
    import zipfile
    from io import BytesIO

    with zipfile.ZipFile(BytesIO(qgz)) as z:
        tekst = z.read("motomo.qgs").decode("utf-8")
    tekst = tekst.replace('"motomo_data"."meetpunt"', '"motomo_data"."drone"')
    tekst = tekst.replace("&quot;motomo_data&quot;.&quot;meetpunt&quot;", "&quot;motomo_data&quot;.&quot;drone&quot;")
    tekst = tekst.replace("<layername>Meetpunt</layername>", "<layername>Drones</layername>")
    uit = BytesIO()
    with zipfile.ZipFile(uit, "w") as z:
        z.writestr("motomo.qgs", tekst)
    return uit.getvalue()


def beheer(sql: str) -> None:
    import psycopg2

    c = psycopg2.connect(host=HOST, dbname="klant", user="postgres", password=BEHEER, sslmode="require")
    c.autocommit = True
    c.cursor().execute(sql)
    c.close()


def maak_drones() -> None:
    beheer(
        "CREATE TABLE motomo_data.drone (identificatie text PRIMARY KEY, soort text, geometry geometry(Point, 4326));"
        "GRANT SELECT ON motomo_data.drone TO meting"
    )


@pytest.fixture
def db(tmp_path, monkeypatch, spion):  # noqa: F811
    """De wortels, de service en de login van de plugin, zoals bij "Zet op in QGIS"; een leeg project."""
    monkeypatch.setattr(tls, "pg_map", lambda: str(tmp_path / "motomo" / "pg"))
    monkeypatch.setenv("PGSYSCONFDIR", "")
    monkeypatch.delenv("PGSYSCONFDIR")
    tls.ensure_tls_roots()
    QgsApplication.authManager().setMasterPassword("testwachtwoord", True)
    beheer("DROP TABLE IF EXISTS motomo_data.drone")
    project = QgsProject.instance()
    project.clear()
    volger = layers.RemovalTracker(project)
    gemaakt = []

    def login(wachtwoord=WACHTWOORD, poort=5432) -> str:
        authcfg = layers.ensure_db_authcfg(
            DbLogin("meting", wachtwoord, HOST, poort, "klant", "verify-full"), f"db-ongeldig-{len(gemaakt)}"
        )
        gemaakt.append(authcfg)
        return authcfg

    yield login
    volger.detach()
    project.clear()
    beheer("DROP TABLE IF EXISTS motomo_data.drone")
    for authcfg in gemaakt:
        QgsApplication.authManager().removeAuthenticationConfig(authcfg)


def in_werkthread(werk):
    """`werk()` in een QgsTask, zoals de plugin de controle doet; geeft (resultaat, liep buiten de hoofdthread)."""
    uit = {}

    def taak(_task):
        uit["thread"] = threading.current_thread() is not threading.main_thread()
        uit["resultaat"] = werk()
        return True

    t = QgsTask.fromFunction("controle", taak)
    QgsApplication.taskManager().addTask(t)
    einde = time.monotonic() + 60
    while "resultaat" not in uit and time.monotonic() < einde:
        QCoreApplication.processEvents()
        time.sleep(0.01)
    return uit["resultaat"], uit["thread"]


def zet_op(authcfg, qgz=None, controleren=True, **kw):
    qgz = qgz or met_drones(qgz_voor(HOST))
    controle = in_werkthread(lambda: layers.check_database(qgz, authcfg))[0] if controleren else None
    return layers.import_layers(qgz, QgsProject.instance(), PID, "Drones", authcfg, database=controle, **kw)


def lagen():
    return {la.customProperty(layers.KEY_PROPERTY): la for la in QgsProject.instance().mapLayers().values()}


def test_de_controle_ziet_welke_tabellen_de_login_kan_lezen_in_een_werkthread(db):
    authcfg = db()
    controle, werkthread = in_werkthread(lambda: layers.check_database(met_drones(qgz_voor(HOST)), authcfg))
    assert werkthread
    assert controle.reachable
    assert ("motomo_data", "perceel") in controle.tables
    assert ("motomo_data", "perceel__eigendom") in controle.tables
    assert ("motomo_data", "drone") not in controle.tables


def test_een_laag_op_een_ontbrekende_tabel_komt_niet_in_het_project(db):
    uitkomst = zet_op(db())
    assert set(uitkomst.added) == {PERCEEL, EIGENDOM}
    assert uitkomst.missing_table == (DRONE,)
    assert set(lagen()) == {PERCEEL, EIGENDOM}
    assert all(la.isValid() for la in lagen().values())
    assert layers.removed_keys(QgsProject.instance(), PID) == []
    assert [s.name for s in layers.missing_layers(met_drones(qgz_voor(HOST)), QgsProject.instance(), PID)] == ["Drones"]


def test_zonder_controle_komt_een_ongeldige_laag_na_het_laden_ook_niet_in_het_project(db):
    uitkomst = zet_op(db(), controleren=False)
    assert set(uitkomst.added) == {PERCEEL, EIGENDOM}
    assert uitkomst.not_valid == (DRONE,)
    assert set(lagen()) == {PERCEEL, EIGENDOM}
    assert not [
        g for g in QgsProject.instance().layerTreeRoot().findGroups(True) if g.customProperty(layers.TEMP_PROPERTY)
    ]
    assert layers.removed_keys(QgsProject.instance(), PID) == []


def test_als_de_tabel_er_is_komt_de_laag_er_bij_de_volgende_zet_op(db):
    authcfg = db()
    zet_op(authcfg)
    maak_drones()
    uitkomst = zet_op(authcfg)
    assert uitkomst.added == (DRONE,)
    assert set(uitkomst.skipped_present) == {PERCEEL, EIGENDOM}
    assert lagen()[DRONE].isValid() and lagen()[DRONE].name() == "Drones"
    assert len(QgsProject.instance().mapLayers()) == 3


def test_een_ongeldige_laag_uit_een_eerdere_versie_wordt_vervangen_door_een_werkende(db, monkeypatch):
    authcfg = db()
    with monkeypatch.context() as m:
        m.setattr(layers, "is_valid", lambda laag: True)  # zoals 0.1.3: de ongeldige laag komt erin
        zet_op(authcfg, controleren=False)
    oud = lagen()[DRONE]
    assert not oud.isValid()
    oud_id = oud.id()  # de oude laag wordt weggehaald: daarna bestaat het object niet meer
    perceel = lagen()[PERCEEL]
    assert DRONE not in layers.keys_in(QgsProject.instance(), PID)  # telt niet als "staat al in het project"
    maak_drones()
    uitkomst = zet_op(authcfg)
    assert uitkomst.added == (DRONE,)
    drones = [la for la in QgsProject.instance().mapLayers().values() if la.name() == "Drones"]
    assert len(drones) == 1 and drones[0].isValid() and drones[0].id() != oud_id
    assert lagen()[PERCEEL] is perceel  # een geldige laag blijft zoals hij was
    assert layers.removed_keys(QgsProject.instance(), PID) == []


def test_een_ongeldige_laag_blijft_staan_zolang_de_tabel_er_niet_is(db, monkeypatch):
    authcfg = db()
    with monkeypatch.context() as m:
        m.setattr(layers, "is_valid", lambda laag: True)
        zet_op(authcfg, controleren=False)
    oud = lagen()[DRONE]
    uitkomst = zet_op(authcfg)
    assert uitkomst.missing_table == (DRONE,) and uitkomst.added == ()
    assert [la.id() for la in QgsProject.instance().mapLayers().values() if la.name() == "Drones"] == [oud.id()]


@pytest.mark.parametrize("geval", ["verkeerde login", "poort dicht"])
def test_een_onbereikbare_database_laadt_geen_enkele_laag(db, geval):
    authcfg = db("verkeerd") if geval == "verkeerde login" else db(poort=5998)
    uitkomst = zet_op(authcfg, qgz_voor(HOST) if geval == "verkeerde login" else poort(qgz_voor(HOST), 5998))
    assert uitkomst.added == ()
    assert set(uitkomst.unreachable) == {"meetpunt|geometry|", PERCEEL, EIGENDOM}
    assert QgsProject.instance().mapLayers() == {}
    assert QgsProject.instance().layerTreeRoot().children() == []


def poort(qgz: bytes, nummer: int) -> bytes:
    import zipfile
    from io import BytesIO

    with zipfile.ZipFile(BytesIO(qgz)) as z:
        tekst = z.read("motomo.qgs").decode("utf-8").replace("port=5432", f"port={nummer}")
    uit = BytesIO()
    with zipfile.ZipFile(uit, "w") as z:
        z.writestr("motomo.qgs", tekst)
    return uit.getvalue()


def test_een_database_die_niet_antwoordt_houdt_de_hoofdthread_niet_vast(db):
    # Een poort die verbindingen aanneemt en nooit antwoordt: libpq wacht 30 s per verbinding (gemeten). Na een
    # controle die "niet bereikbaar" zei, probeert import_layers geen enkele laag.
    luisteraar = socket.socket()
    luisteraar.bind(("127.0.0.1", 5997))
    luisteraar.listen(16)
    try:
        authcfg = db(poort=5997)
        begin = time.monotonic()
        uitkomst = layers.import_layers(
            poort(qgz_voor(HOST), 5997),
            QgsProject.instance(),
            PID,
            "Drones",
            authcfg,
            database=layers.DatabaseCheck(reachable=False),
        )
        assert time.monotonic() - begin < 2
        assert uitkomst.added == () and len(uitkomst.unreachable) == 3
    finally:
        luisteraar.close()
