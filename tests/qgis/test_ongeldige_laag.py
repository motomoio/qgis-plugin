# SPDX-License-Identifier: GPL-2.0-or-later
"""Zet op tegen een echte PostGIS waarin één tabel uit het project van motomo (nog) niet bestaat (motomoio/core#4431).

Draait met dezelfde database als test_herverbinden.py (CI-job `herverbinden`, `scripts/ci/postgis-tls.sh`); zonder
die omgeving wordt de module overgeslagen. De tabel `motomo_data.drone` maakt en verwijdert de test zelf met de login
`postgres`.

Gemeten vóór het herstel (0.1.3, QGIS 3.44.16 en 4.4.0): de laag op de ontbrekende tabel kwam als ongeldige laag in
het project, telde in `added` mee en daarna als aanwezig, ook nadat de tabel er was. Een ongeldige laag die er al staat
wordt nooit vervangen of weggehaald, maar ter plekke hersteld (`setDataSource`, docs/METING.md).
"""

import os
import re
import socket
import threading
import time

import pytest
from qgis.core import (
    QgsApplication,
    QgsDataProvider,
    QgsPalLayerSettings,
    QgsProject,
    QgsSettings,
    QgsTask,
    QgsVectorLayerSimpleLabeling,
)
from qgis.PyQt.QtCore import QCoreApplication, QTimer
from qgis.PyQt.QtGui import QColor
from test_herverbinden import BEHEER, HOST, WACHTWOORD, qgz_voor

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

    # De beheerlogin van de test zelf (tabel maken en weghalen); de plugin verbindt nooit zo.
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
def db(tmp_path, monkeypatch, spion):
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


def zet_bron(laag, bron: str) -> None:
    """Zoals "Gegevensbron wijzigen" in QGIS: zelfde laag, andere bron."""
    laag.setDataSource(bron, laag.name(), laag.providerType(), QgsDataProvider.ProviderOptions(), False)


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


def oude_drones(authcfg, monkeypatch):
    """Zoals 0.1.3 het deed: de laag op de ontbrekende tabel komt ongeldig in het project."""
    with monkeypatch.context() as m:
        m.setattr(layers, "is_valid", lambda laag: True)
        zet_op(authcfg, controleren=False)
    oud = lagen()[DRONE]
    assert not oud.isValid()
    return oud.id()


def test_een_ongeldige_laag_uit_een_eerdere_versie_wordt_ter_plekke_hersteld(db, monkeypatch):
    authcfg = db()
    oud_id = oude_drones(authcfg, monkeypatch)
    perceel = lagen()[PERCEEL]
    assert DRONE in layers.keys_in(QgsProject.instance(), PID)  # er komt geen tweede laag voor deze sleutel
    assert layers.invalid_keys_in(QgsProject.instance(), PID) == {DRONE}
    maak_drones()
    uitkomst = zet_op(authcfg)
    assert uitkomst.added == () and uitkomst.repaired == (DRONE,)
    drones = [la for la in QgsProject.instance().mapLayers().values() if la.name() == "Drones"]
    assert [la.id() for la in drones] == [oud_id] and drones[0].isValid()
    assert lagen()[PERCEEL] is perceel
    assert layers.removed_keys(QgsProject.instance(), PID) == []


def test_een_ongeldige_laag_blijft_staan_zolang_de_tabel_er_niet_is(db, monkeypatch):
    authcfg = db()
    oud_id = oude_drones(authcfg, monkeypatch)
    uitkomst = zet_op(authcfg)
    assert uitkomst.still_missing_table == (DRONE,) and uitkomst.added == () and uitkomst.repaired == ()
    assert [la.id() for la in QgsProject.instance().mapLayers().values() if la.name() == "Drones"] == [oud_id]


def test_een_gedupliceerde_ongeldige_laag_wordt_nooit_weggehaald(db, monkeypatch):
    authcfg = db()
    oude_drones(authcfg, monkeypatch)
    kopie = lagen()[DRONE].clone()  # "Laag dupliceren" neemt de eigenschappen van motomo mee
    QgsProject.instance().addMapLayer(kopie)
    ids = {la.id() for la in QgsProject.instance().mapLayers().values()}
    zet_op(authcfg)  # de tabel ontbreekt nog
    maak_drones()
    uitkomst = zet_op(authcfg)
    assert uitkomst.repaired == (DRONE,)
    assert {la.id() for la in QgsProject.instance().mapLayers().values()} == ids
    assert all(la.isValid() for la in QgsProject.instance().mapLayers().values())


def test_herstel_houdt_stijl_labels_filter_id_en_plek_in_de_boom(db, tmp_path, monkeypatch):
    # Opgezet en door de gebruiker aangepast, opgeslagen, en geopend toen de service niet te vinden was (zoals zonder
    # de plugin of zonder netwerk): de laag is ongeldig. Daarna herstelt Zet op hem.
    authcfg = db()
    project = QgsProject.instance()
    zet_op(authcfg, qgz_voor(HOST))
    perceel = lagen()[PERCEEL]
    perceel.renderer().symbol().setColor(QColor("#ff0000"))
    label = QgsPalLayerSettings()
    label.fieldName = "gemeente"
    label.enabled = True
    perceel.setLabeling(QgsVectorLayerSimpleLabeling(label))
    perceel.setLabelsEnabled(True)
    perceel.setSubsetString("gemeente = 'Utrecht'")
    knoop = project.layerTreeRoot().findLayer(perceel.id())
    eigen = project.layerTreeRoot().addGroup("Eigen groep")
    eigen.addGroup("Iets anders")
    eigen.insertChildNode(1, knoop.clone())
    knoop.parent().removeChildNode(knoop)
    voor = beeld(perceel)
    pad = str(tmp_path / "eigen.qgz")
    assert project.write(pad)
    project.clear()
    pg = os.environ.pop("PGSYSCONFDIR")
    assert project.read(pad)
    assert not lagen()[PERCEEL].isValid()
    os.environ["PGSYSCONFDIR"] = pg
    uitkomst = zet_op(authcfg, qgz_voor(HOST))
    assert set(uitkomst.repaired) == {PERCEEL, "meetpunt|geometry|", EIGENDOM}
    assert beeld(lagen()[PERCEEL]) == voor
    assert lagen()[PERCEEL].featureCount() == 1


def beeld(laag) -> dict:
    knoop = QgsProject.instance().layerTreeRoot().findLayer(laag.id())
    return {
        "id": laag.id(),
        "kleur": laag.renderer().symbol().color().name(),
        "labels": laag.labeling().settings().fieldName if laag.labelsEnabled() else None,
        "filter": laag.subsetString(),
        "groep": knoop.parent().name(),
        "plek": knoop.parent().children().index(knoop),
        "geldig": laag.isValid(),
    }


def test_een_mislukte_tabellenquery_is_niet_onbereikbaar(db, monkeypatch):
    # Verbinden lukt, de tabellenlijst niet (beperkte pg_catalog, statement_timeout): laden, en de controle na het
    # laden beslist.
    monkeypatch.setattr(layers, "TABELLEN_SQL", "SELECT * FROM tabel_die_er_niet_is")
    authcfg = db()
    controle, _ = in_werkthread(lambda: layers.check_database(met_drones(qgz_voor(HOST)), authcfg))
    assert controle.reachable and controle.tables is None
    uitkomst = zet_op(authcfg)
    assert set(uitkomst.added) == {PERCEEL, EIGENDOM}
    assert uitkomst.not_valid == (DRONE,) and uitkomst.missing_table == ()


def vrije_poort() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    poort = s.getsockname()[1]
    s.close()
    return poort


@pytest.mark.parametrize("geval", ["verkeerde login", "poort dicht"])
def test_een_onbereikbare_database_laadt_geen_enkele_laag(db, geval):
    nummer = vrije_poort()
    authcfg = db("verkeerd") if geval == "verkeerde login" else db(poort=nummer)
    uitkomst = zet_op(authcfg, qgz_voor(HOST) if geval == "verkeerde login" else poort(qgz_voor(HOST), nummer))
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


@pytest.fixture
def korte_time_out():
    """De time-out van QGIS voor een PostgreSQL-verbinding (standaard 30 s) voor deze test op 3 s."""
    instellingen = QgsSettings()
    sleutel, sectie = "PostgreSQL/default_timeout", QgsSettings.Section.Providers
    oud = instellingen.value(sleutel, None, section=sectie)
    instellingen.setValue(sleutel, 3, section=sectie)
    yield
    if oud is None:
        instellingen.remove(sleutel, sectie)
    else:
        instellingen.setValue(sleutel, oud, section=sectie)


def test_een_database_die_niet_antwoordt_houdt_de_hoofdthread_niet_vast(db, korte_time_out):
    # Een poort die verbindingen aanneemt en nooit antwoordt: de controle wacht in de werkthread tot de time-out,
    # en de hoofdthread verwerkt intussen gewoon events.
    luisteraar = socket.socket()
    luisteraar.bind(("127.0.0.1", 0))
    luisteraar.listen(16)
    nummer = luisteraar.getsockname()[1]
    tikken = []
    klok = QTimer()
    klok.timeout.connect(lambda: tikken.append(time.monotonic()))
    klok.start(50)
    try:
        authcfg = db(poort=nummer)
        begin = time.monotonic()
        controle, werkthread = in_werkthread(lambda: layers.check_database(poort(qgz_voor(HOST), nummer), authcfg))
        duur = time.monotonic() - begin
    finally:
        klok.stop()
        luisteraar.close()
    assert werkthread and controle.reachable is False
    assert duur >= 2.5  # hij wachtte echt op de time-out
    assert len(tikken) >= duur / 0.05 * 0.5  # en de hoofdthread liep door
    assert max(b - a for a, b in zip(tikken, tikken[1:])) < 1


# -- herstel alleen op de eigen bron (herstelronde 2) ---------------------------------------------------


@pytest.mark.parametrize(
    "andere_bron",
    [
        lambda bron: re.sub(r"service='[^']*'", "service='eigen-dienst'", bron),  # een eigen service
        lambda bron: re.sub(r"service='[^']*'", "host=ander.example port=5432", bron),  # een andere host
        lambda bron: re.sub(r"service='motomo-[^']*'", "service='motomo-andere-organisatie'", bron),
    ],
    ids=["eigen service", "andere host", "service van een andere database"],
)
def test_een_laag_op_een_andere_verbinding_wordt_niet_aangeraakt(db, monkeypatch, andere_bron):
    # De gebruiker wees de laag naar een andere bron (Gegevensbron wijzigen neemt de motomo-eigenschappen mee). In de
    # database van de plugin staat wel een tabel met dezelfde naam: een herstel zou de laag stil daarnaar wijzen.
    authcfg = db()
    oude_drones(authcfg, monkeypatch)
    laag = lagen()[DRONE]
    zet_bron(laag, andere_bron(laag.source()))
    bron = laag.source()
    maak_drones()
    uitkomst = zet_op(authcfg)
    assert lagen()[DRONE].source() == bron
    assert not lagen()[DRONE].isValid()
    assert uitkomst.still_invalid == (DRONE,) and uitkomst.repaired == ()


def test_blijft_een_laag_met_een_nieuwe_bron_ongeldig_dan_komt_de_oude_bron_terug(db, monkeypatch):
    # De laag staat op de ruwe bron uit het projectbestand (zonder service en authcfg). De controle zegt dat de tabel
    # er is, maar hij is er niet: de nieuwe bron laadt niet, en de oude komt terug. Het project is niet gewijzigd.
    authcfg = db()
    qgz = met_drones(qgz_voor(HOST))
    oude_drones(authcfg, monkeypatch)
    [ruw] = [b.datasource for b in layers._lees(qgz) if b.source.key == DRONE]
    laag = lagen()[DRONE]
    zet_bron(laag, ruw)
    bron = laag.source()
    QgsProject.instance().setDirty(False)
    controle = layers.DatabaseCheck(True, frozenset({("motomo_data", "drone")}), layers._verbinding(ruw))
    uitkomst = layers.import_layers(qgz, QgsProject.instance(), PID, "Drones", authcfg, database=controle)
    assert uitkomst.still_invalid == (DRONE,)
    assert lagen()[DRONE].source() == bron
    assert not QgsProject.instance().isDirty()


def test_een_bestaande_laag_zonder_tabel_noemt_de_reden(db, monkeypatch):
    authcfg = db()
    oude_drones(authcfg, monkeypatch)
    bron = lagen()[DRONE].source()
    uitkomst = zet_op(authcfg)
    assert uitkomst.still_missing_table == (DRONE,) and uitkomst.still_invalid == ()
    assert lagen()[DRONE].source() == bron  # niet aangeraakt: geen verbinding geprobeerd


# -- een projectbestand uit een ander profiel of van een collega (herstelronde 3) ------------------------


@pytest.mark.parametrize(
    "vreemd",
    [
        lambda b: re.sub(r"authcfg=\S+", "authcfg=wees999", re.sub(r"service='[^']*'", "service='motomo-wees999'", b)),
        lambda b: re.sub(
            r"authcfg=\S+",
            "authcfg=wees999",
            re.sub(r"service='[^']*'", f"host={HOST} port=5432 sslmode=verify-full", b),
        ),
    ],
    ids=["verweesd motomo-id", "oude hostvorm"],
)
def test_een_laag_uit_een_ander_profiel_wordt_hersteld_met_de_huidige_login(db, vreemd):
    authcfg = db()
    project = QgsProject.instance()
    zet_op(authcfg, qgz_voor(HOST))
    perceel = lagen()[PERCEEL]
    perceel.renderer().symbol().setColor(QColor("#ff0000"))
    perceel.setSubsetString("gemeente = 'Utrecht'")
    knoop = project.layerTreeRoot().findLayer(perceel.id())
    eigen = project.layerTreeRoot().addGroup("Eigen groep")
    eigen.insertChildNode(0, knoop.clone())
    knoop.parent().removeChildNode(knoop)
    voor = {k: v for k, v in beeld(perceel).items() if k != "geldig"}
    zet_bron(perceel, vreemd(perceel.source()))  # zoals de lagen van de maker van het bestand
    assert not perceel.isValid()
    assert f"authcfg={authcfg}" not in perceel.source()
    uitkomst = zet_op(authcfg, qgz_voor(HOST))
    assert PERCEEL in uitkomst.repaired
    na = beeld(lagen()[PERCEEL])
    assert na.pop("geldig") and na == voor
    assert f"authcfg={authcfg}" in lagen()[PERCEEL].source()
    assert f"service='{tls.service_name(authcfg)}'" in lagen()[PERCEEL].source()
