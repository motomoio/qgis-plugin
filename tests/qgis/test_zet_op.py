# SPDX-License-Identifier: GPL-2.0-or-later
"""De knop "Zet op in QGIS" en het bijhouden van nieuwe lagen in het tabblad Mijn projecten."""

import threading
from pathlib import Path

import pytest
from fakes import json_response
from qgis.core import QgsApplication, QgsCoordinateReferenceSystem, QgsProject, QgsVectorLayer
from qgis.gui import QgsLayerTreeMapCanvasBridge, QgsMapCanvas
from qgis.PyQt.QtCore import QCoreApplication
from test_layers import met_extra_laag, qml_met_kleur
from test_projects_tab import (
    BASIS,
    ENTITEITEN,
    PID,
    Opzet,
    Routes,
    pomp,
    project,
    tabs_sluiten,  # noqa: F401 - autouse: de tabs na elke test sluiten
)

from motomo import config
from motomo.api.transport import Response
from motomo.core import layers
from motomo.ui import projects_tab

ZONDER_WHEN = (Path(__file__).parent / "fixtures" / "zonder-when.qgz").read_bytes()
WACHTWOORD = "db-wachtwoord-dat-nergens-mag-staan"
LOGIN = {
    "username": "mila_r",
    "password": WACHTWOORD,
    "host": "data-utrecht.db.motomo.invalid",
    "port": 5432,
    "database": "data",
    "sslMode": "verify-full",
}
DB_URL = f"{config.API_URL}/databases/db1/credentials?role=mijn"


ENTITEITEN_MET_LAAG = [{**e, "table": "pand_actueel"} if e["entity"] == "pand" else e for e in ENTITEITEN]


def qgz_antwoord(qgz=ZONDER_WHEN):
    return Response(200, {"content-type": "application/zip"}, qgz)


class ZetOpRoutes(Routes):
    """De catalogusroutes plus het QGIS-project en de databaselogin."""

    def __init__(self, qgz=None, login=None, **antwoorden):
        # Pand met de tabel uit het project van motomo, zodat elke entiteit met een tabel een laag heeft.
        antwoorden.setdefault("entities", json_response(200, ENTITEITEN_MET_LAAG))
        super().__init__(**antwoorden)
        self.antwoorden.setdefault(f"/projects/{PID}/qgis", qgz or qgz_antwoord())
        self.login = login or json_response(200, LOGIN)

    def request(self, method, url, headers, body, timeout_s=30):
        if url == DB_URL:
            self.calls.append(url)
            self.threads.append(threading.current_thread())
            antwoord = self.login() if callable(self.login) else self.login
            if isinstance(antwoord, Exception):
                raise antwoord
            return antwoord
        return super().request(method, url, headers, body, timeout_s)


@pytest.fixture(autouse=True)
def schoon_project():
    QgsApplication.authManager().setMasterPassword("testwachtwoord", True)
    project = QgsProject.instance()
    project.clear()
    volger = layers.RemovalTracker(project)
    yield project
    volger.detach()
    project.clear()


def motomo_lagen():
    return [la for la in QgsProject.instance().mapLayers().values() if la.customProperty(layers.PROJECT_PROPERTY)]


def zet_op(o, aantal_meldingen=1):
    o.kies(0)
    assert o.tab.zet_op.isEnabled()
    o.tab.zet_op.click()
    pomp(lambda: len(o.meldingen) + len(o.succes) >= aantal_meldingen and not o.tab.zet_op_bezig)


class ZetOpOpzet(Opzet):
    def __init__(self, routes=None, ingelogd=True):
        self.succes = []
        super().__init__(routes or ZetOpRoutes(), ingelogd)
        self.tab._succes = self.succes.append


# -- zet op ----------------------------------------------------------------------------------------------


@pytest.fixture
def kaart():
    """De kaart van QGIS met zijn brug naar de lagenboom. De brug neemt (uitgesteld) het CRS van de eerste laag over
    in een project zonder lagen, zoals de standaardinstelling "CRS van de eerste laag" in QGIS doet."""
    canvas = QgsMapCanvas()
    brug = QgsLayerTreeMapCanvasBridge(QgsProject.instance().layerTreeRoot(), canvas)
    yield brug
    brug.deleteLater()
    canvas.deleteLater()


def even_wachten():
    """Laat de uitgestelde bijwerkingen van de kaart lopen."""
    for _ in range(20):
        QCoreApplication.processEvents()


def test_een_leeg_project_krijgt_het_crs_van_het_motomo_project_ook_met_de_kaart_erbij(kaart):
    assert kaart.autoSetupOnFirstLayer()
    o = ZetOpOpzet()
    o.tab._kaartbrug = lambda: kaart
    o.laad()
    zet_op(o)
    even_wachten()
    assert QgsProject.instance().crs().authid() == "EPSG:28992"
    assert kaart.autoSetupOnFirstLayer()  # na Zet op weer zoals het was
    QgsProject.instance().addMapLayer(QgsVectorLayer("Point?crs=EPSG:3857", "eigen", "memory"))
    even_wachten()
    assert QgsProject.instance().crs().authid() == "EPSG:28992"


def test_een_project_met_lagen_van_de_gebruiker_houdt_zijn_crs_ook_met_de_kaart_erbij(kaart):
    QgsProject.instance().addMapLayer(QgsVectorLayer("Point?crs=EPSG:3857", "eigen", "memory"))
    even_wachten()
    QgsProject.instance().setCrs(QgsCoordinateReferenceSystem("EPSG:3857"))
    o = ZetOpOpzet()
    o.tab._kaartbrug = lambda: kaart
    o.laad()
    zet_op(o)
    even_wachten()
    assert QgsProject.instance().crs().authid() == "EPSG:3857"


def test_zet_op_haalt_netwerk_op_een_werkthread_en_wijzigt_het_project_op_de_hoofdthread(monkeypatch):
    threads = {}
    echt_import, echt_auth = layers.import_layers, layers.ensure_db_authcfg

    def import_layers(*a, **kw):
        threads["import_layers"] = threading.current_thread()
        return echt_import(*a, **kw)

    def ensure_db_authcfg(*a, **kw):
        threads["ensure_db_authcfg"] = threading.current_thread()
        return echt_auth(*a, **kw)

    monkeypatch.setattr(projects_tab.layers, "import_layers", import_layers)
    monkeypatch.setattr(projects_tab.layers, "ensure_db_authcfg", ensure_db_authcfg)
    o = ZetOpOpzet()
    o.laad()
    n = len(o.routes.calls)
    zet_op(o)
    assert o.routes.calls[n:] == [f"{BASIS}/delivery", DB_URL, f"{BASIS}/projects/{PID}/qgis"]
    assert all(t is not threading.main_thread() for t in o.routes.threads[n:])
    assert threads == {"import_layers": threading.main_thread(), "ensure_db_authcfg": threading.main_thread()}
    assert o.succes == ["9 lagen toegevoegd"] and o.meldingen == []
    assert len(motomo_lagen()) == 9
    [groep] = [
        g for g in QgsProject.instance().layerTreeRoot().findGroups(True) if g.customProperty(layers.PROJECT_PROPERTY)
    ]
    assert groep.name() == "Utrecht"


def test_de_lagen_krijgen_de_entiteit_uit_de_catalogus():
    o = ZetOpOpzet()
    o.laad()
    zet_op(o)
    pand = [la for la in motomo_lagen() if la.customProperty(layers.KEY_PROPERTY) == "pand_actueel|geometrie|"]
    assert pand[0].customProperty(layers.ENTITY_PROPERTY) == "pand"


def test_het_wachtwoord_staat_niet_in_een_laag_een_melding_of_het_project(tmp_path):
    o = ZetOpOpzet()
    o.laad()
    zet_op(o)
    for laag in motomo_lagen():
        assert WACHTWOORD not in laag.source() and "password=" not in laag.source()
    assert all(WACHTWOORD not in m for m in o.meldingen + o.succes)
    pad = tmp_path / "p.qgs"
    QgsProject.instance().write(str(pad))
    assert WACHTWOORD not in pad.read_text(encoding="utf-8")


def test_zonder_gekozen_project_is_zet_op_uitgegrijsd():
    o = ZetOpOpzet()
    o.laad()
    o.tab.boom.clearSelection()
    o.tab.boom.setCurrentItem(None)
    assert not o.tab.zet_op.isEnabled()
    assert o.tab.zet_op.text() == "Zet op in QGIS"


def weigering(code, status=404):
    return json_response(status, {"statusCode": status, "code": code, "message": "tekst van de server"})


@pytest.mark.parametrize(
    "routes, tekst",
    [
        (
            lambda: ZetOpRoutes(qgz=weigering("NO_QGIS_PROJECT")),
            "Het QGIS-project verschijnt zodra de eerste data is ontvangen.",
        ),
        (
            lambda: ZetOpRoutes(qgz=weigering("DB_UNAVAILABLE", 503)),
            "De database is nu niet bereikbaar. Probeer het straks opnieuw.",
        ),
        (
            lambda: ZetOpRoutes(qgz=weigering("NO_DATABASE")),
            "Je organisatie heeft nog geen gehoste database. Lagen laden kan daarom niet.",
        ),
        (
            lambda: ZetOpRoutes(login=weigering("NO_DB_LOGIN")),
            "Je hebt nog geen eigen login op deze database. Vraag je beheerder.",
        ),
        (
            lambda: ZetOpRoutes(delivery=json_response(200, {"state": "not-delivering", "reason": "no-right"})),
            "Je abonnement levert geen catalogus.",
        ),
        (
            lambda: ZetOpRoutes(delivery=json_response(200, {"state": "not-delivering", "reason": "no-database"})),
            "Je organisatie heeft nog geen gehoste database. Lagen laden kan daarom niet.",
        ),
        (lambda: ZetOpRoutes(qgz=ConnectionError("boem")), "Geen verbinding met motomo."),
    ],
)
def test_elke_weigering_heeft_een_eigen_uitleg_en_het_tabblad_blijft_werken(routes, tekst):
    o = ZetOpOpzet(routes())
    o.laad()
    zet_op(o)
    assert o.meldingen == [tekst] and o.succes == []
    assert motomo_lagen() == []
    assert o.tab.zet_op.isEnabled() and o.tab.vernieuwen_knop.isEnabled()
    assert len(o.projecten()) == 2


def test_een_fout_in_de_code_veld_niet_uit_de_tekst_of_status():
    # Zelfde status en tekst, geen code: de tekst van de server, niet een van de eigen uitleggen.
    o = ZetOpOpzet(ZetOpRoutes(qgz=json_response(404, {"statusCode": 404, "message": "Niet gevonden."})))
    o.laad()
    zet_op(o)
    assert o.meldingen == ["Niet gevonden."]


def test_een_kapot_project_is_een_melding_en_geen_traceback():
    o = ZetOpOpzet(ZetOpRoutes(qgz=Response(200, {}, b"geen zip")))
    o.laad()
    zet_op(o)
    assert o.meldingen == ["Het QGIS-project is geen geldig .qgz."]


def test_tijdens_zet_op_is_de_knop_uitgegrijsd():
    poort = threading.Event()

    def traag():
        poort.wait(5)
        return qgz_antwoord()

    o = ZetOpOpzet(ZetOpRoutes(qgz=traag))
    o.laad()
    o.kies(0)
    o.tab.zet_op.click()
    pomp(lambda: o.tab.zet_op_bezig)
    assert not o.tab.zet_op.isEnabled()
    poort.set()
    pomp(lambda: o.succes)
    assert o.tab.zet_op.isEnabled()


# -- verwijderde lagen terugzetten -----------------------------------------------------------------------


def test_eerder_verwijderde_lagen_krijgen_een_knop_om_ze_terug_te_zetten():
    o = ZetOpOpzet()
    o.laad()
    zet_op(o)
    project = QgsProject.instance()
    for laag in motomo_lagen():
        if laag.customProperty(layers.KEY_PROPERTY) in ("pand_actueel|geometrie|", "bgt_wegdeel|geometrie|"):
            project.removeMapLayer(laag.id())
    assert o.tab.terugzetten.isHidden()
    zet_op(o, 2)
    assert o.succes[-1] == "Geen lagen toegevoegd."
    assert not o.tab.terugzetten.isHidden()
    assert o.tab.terugzetten.text() == "2 eerder verwijderde lagen terugzetten"
    o.tab.terugzetten.click()
    pomp(lambda: len(o.succes) == 3 and not o.tab.zet_op_bezig)
    assert o.succes[-1] == "2 lagen toegevoegd"
    assert len(motomo_lagen()) == 9
    assert o.tab.terugzetten.isHidden()


# -- bijhouden -------------------------------------------------------------------------------------------


def test_vernieuwen_toont_nieuwe_lagen_bij_een_opgezet_project_en_toevoegen_voegt_ze_toe():
    routes = ZetOpRoutes()
    o = ZetOpOpzet(routes)
    o.laad()
    zet_op(o)
    routes.antwoorden[f"/projects/{PID}/qgis"] = qgz_antwoord(met_extra_laag(ZONDER_WHEN))
    o.tab.vernieuwen()
    pomp(lambda: "nieuwe laag" in o.projecten()[0].text(1))
    assert o.projecten()[0].text(1) == "werkgebied · 1 nieuwe laag beschikbaar"
    o.kies(0)
    assert not o.tab.toevoegen.isHidden() and o.tab.toevoegen.isEnabled()
    assert o.tab.nieuw.text() == "1 nieuwe laag beschikbaar"
    assert len(motomo_lagen()) == 9  # niets ongevraagd toegevoegd
    o.kies(1)
    assert o.tab.toevoegen.isHidden()  # het andere project heeft niets nieuws
    o.kies(0)
    o.tab.toevoegen.click()
    pomp(lambda: len(o.succes) == 2 and not o.tab.zet_op_bezig)
    assert o.succes[-1] == "1 laag toegevoegd"
    assert len(motomo_lagen()) == 10
    assert o.projecten()[0].text(1) == "werkgebied"
    assert o.tab.toevoegen.isHidden()


def test_zonder_verschil_geen_regel_en_een_niet_opgezet_project_wordt_niet_opgehaald():
    routes = ZetOpRoutes()
    o = ZetOpOpzet(routes)
    o.laad()
    assert f"{BASIS}/projects/{PID}/qgis" not in routes.calls  # nog niet opgezet: niets ophalen
    zet_op(o)
    n = len(routes.calls)
    o.tab.vernieuwen()
    pomp(lambda: f"{BASIS}/projects/{PID}/qgis" in routes.calls[n:] and not o.tab.bezig and not o.tab.controle_bezig)
    QCoreApplication.processEvents()
    assert o.projecten()[0].text(1) == "werkgebied"
    o.kies(0)
    assert o.tab.toevoegen.isHidden()


def test_een_project_openen_met_een_motomo_groep_kijkt_naar_nieuwe_lagen(tmp_path):
    routes = ZetOpRoutes()
    o = ZetOpOpzet(routes)
    o.laad()
    zet_op(o)
    pad = tmp_path / "opgezet.qgz"
    assert QgsProject.instance().write(str(pad))
    QgsProject.instance().clear()
    routes.antwoorden[f"/projects/{PID}/qgis"] = qgz_antwoord(met_extra_laag(ZONDER_WHEN))
    assert QgsProject.instance().read(str(pad))
    o.tab.project_geopend()
    pomp(lambda: "nieuwe laag" in o.projecten()[0].text(1))


def test_een_verwijderde_laag_telt_niet_als_nieuw():
    routes = ZetOpRoutes()
    o = ZetOpOpzet(routes)
    o.laad()
    zet_op(o)
    pand = [la for la in motomo_lagen() if la.customProperty(layers.KEY_PROPERTY) == "pand_actueel|geometrie|"][0]
    QgsProject.instance().removeMapLayer(pand.id())
    n = len(routes.calls)
    o.tab.vernieuwen()
    pomp(lambda: f"{BASIS}/projects/{PID}/qgis" in routes.calls[n:] and not o.tab.controle_bezig)
    QCoreApplication.processEvents()
    assert o.projecten()[0].text(1) == "werkgebied"


def test_een_weigering_bij_het_stille_controleren_is_een_regel_bij_het_project_en_geen_melding():
    routes = ZetOpRoutes()
    o = ZetOpOpzet(routes)
    o.laad()
    zet_op(o)
    routes.antwoorden[f"/projects/{PID}/qgis"] = weigering("DB_UNAVAILABLE", 503)
    n = len(routes.calls)
    o.tab.vernieuwen()
    pomp(lambda: f"{BASIS}/projects/{PID}/qgis" in routes.calls[n:] and not o.tab.controle_bezig)
    QCoreApplication.processEvents()
    assert o.meldingen == []
    o.kies(0)
    assert not o.tab.regel.isHidden()
    assert o.tab.regel.text() == "De database is nu niet bereikbaar. Probeer het straks opnieuw."
    o.kies(1)
    assert o.tab.regel.isHidden()


# -- uitkomst en entiteiten zonder laag ------------------------------------------------------------------


def entiteit(naam, titel, tabel):
    return {
        "entity": naam,
        "known": True,
        "refresh": "auto",
        "title": titel,
        "table": tabel,
        "aspects": [],
        "projectIds": [PID],
    }


def test_de_melding_noemt_de_entiteiten_zonder_laag_op_tabelnaam():
    entiteiten = ENTITEITEN_MET_LAAG + [entiteit("fauna", "Faunavoorzieningen", "faunavoorziening")]
    projecten = [project(entiteiten=("pand", "perceel", "fauna"), werkgebied=True)]
    o = ZetOpOpzet(ZetOpRoutes(entities=json_response(200, entiteiten), projects=json_response(200, projecten)))
    o.laad()
    zet_op(o)
    assert o.succes == ["9 lagen toegevoegd. Nog geen laag voor: Faunavoorzieningen."]


def test_meer_dan_drie_entiteiten_zonder_laag_worden_ingekort():
    extra = [entiteit(f"e{i}", f"Entiteit {i}", f"tabel_{i}") for i in range(1, 6)]
    projecten = [project(entiteiten=("pand",) + tuple(e["entity"] for e in extra))]
    o = ZetOpOpzet(
        ZetOpRoutes(entities=json_response(200, ENTITEITEN_MET_LAAG + extra), projects=json_response(200, projecten))
    )
    o.laad()
    zet_op(o)
    assert o.succes == ["9 lagen toegevoegd. Nog geen laag voor: Entiteit 1, Entiteit 2, Entiteit 3 en 2 andere."]


def test_de_uitkomst_staat_ook_als_regel_bij_het_project_tot_vernieuwen():
    o = ZetOpOpzet()
    o.laad()
    zet_op(o)
    o.kies(0)
    assert not o.tab.regel.isHidden() and o.tab.regel.text() == "9 lagen toegevoegd"
    o.kies(1)
    assert o.tab.regel.isHidden()
    o.kies(0)
    o.tab.vernieuwen()
    pomp(lambda: not o.tab.bezig and not o.tab.controle_bezig)
    QCoreApplication.processEvents()
    assert o.tab.regel.isHidden()


def test_een_weigering_bij_zet_op_staat_in_de_balk_en_als_regel():
    o = ZetOpOpzet(ZetOpRoutes(qgz=weigering("NO_QGIS_PROJECT")))
    o.laad()
    zet_op(o)
    assert o.meldingen == ["Het QGIS-project verschijnt zodra de eerste data is ontvangen."]
    assert o.tab.regel.text() == o.meldingen[0] and not o.tab.regel.isHidden()


def test_een_nieuwe_actie_wist_de_vorige_uitkomst():
    poort = threading.Event()
    routes = ZetOpRoutes()
    o = ZetOpOpzet(routes)
    o.laad()
    zet_op(o)

    def traag():
        poort.wait(5)
        return qgz_antwoord()

    routes.antwoorden[f"/projects/{PID}/qgis"] = traag
    o.tab.zet_op.click()
    pomp(lambda: o.tab.zet_op_bezig)
    assert o.tab.regel.isHidden()
    poort.set()
    pomp(lambda: not o.tab.zet_op_bezig and len(o.succes) == 2)


# -- kiezen ----------------------------------------------------------------------------------------------


def test_na_het_laden_is_het_eerste_project_gekozen():
    o = ZetOpOpzet()
    o.laad()
    assert o.tab.boom.currentItem() is o.projecten()[0]
    assert o.tab.zet_op.isEnabled()
    assert o.tab.kies_regel.isHidden()


def test_vernieuwen_houdt_de_keuze_op_project_id():
    o = ZetOpOpzet()
    o.laad()
    o.kies(1)
    o.tab.vernieuwen()
    pomp(lambda: not o.tab.bezig)
    assert o.tab.boom.currentItem() is o.projecten()[1]


def test_een_entiteit_kiezen_maakt_zet_op_bruikbaar():
    o = ZetOpOpzet()
    o.laad()
    o.tab.boom.clearSelection()
    o.tab.boom.setCurrentItem(o.projecten()[0].child(0))
    assert o.tab.zet_op.isEnabled() and o.tab.kies_regel.isHidden()


def test_zonder_keuze_staat_er_kies_een_project():
    o = ZetOpOpzet()
    o.laad()
    o.tab.boom.clearSelection()
    o.tab.boom.setCurrentItem(None)
    assert not o.tab.kies_regel.isHidden()
    assert o.tab.kies_regel.text() == "Kies een project."
    o.kies(0)
    assert o.tab.kies_regel.isHidden()


# -- weergave --------------------------------------------------------------------------------------------


def test_de_projectkolom_rekt_mee_en_de_standkolom_past_zich_aan():
    from qgis.PyQt.QtWidgets import QHeaderView

    o = ZetOpOpzet()
    kop = o.tab.boom.header()
    assert kop.sectionResizeMode(0) == QHeaderView.ResizeMode.Stretch
    assert kop.sectionResizeMode(1) == QHeaderView.ResizeMode.ResizeToContents
    assert not kop.stretchLastSection()


def test_lege_labels_boven_de_boom_nemen_geen_ruimte():
    o = ZetOpOpzet()
    o.laad()
    assert o.tab.status.text() == "" and o.tab.status.isHidden()
    assert o.tab.levering.isHidden()
    o.tab.vernieuwen()
    assert not o.tab.status.isHidden()  # "Bezig met laden…"
    pomp(lambda: not o.tab.bezig)
    assert o.tab.status.isHidden()


LANG = "Faunavoorzieningen langs rijkswegen en rijkswateren: ecoducten, ecotunnels en faunapassages"


@pytest.mark.parametrize(
    "titel, kort",
    [
        ("Faunavoorzieningen", "Faunavoorzieningen"),
        (LANG, "Faunavoorzieningen langs rijkswegen en…"),
        ("Wegen en water: een heel lange uitleg die niet past", "Wegen en water…"),
        ("A" * 60, "A" * 39 + "…"),
        ("x" * 40, "x" * 40),
    ],
)
def test_korte_titel_hooguit_40_tekens(titel, kort):
    assert projects_tab.korte_titel(titel) == kort
    assert len(projects_tab.korte_titel(titel)) <= 40


def test_een_lange_titel_wordt_ingekort_in_de_melding_en_de_regel():
    entiteiten = ENTITEITEN_MET_LAAG + [entiteit("fauna", LANG, "faunavoorziening")]
    projecten = [project(entiteiten=("pand", "perceel", "fauna"), werkgebied=True)]
    o = ZetOpOpzet(ZetOpRoutes(entities=json_response(200, entiteiten), projects=json_response(200, projecten)))
    o.laad()
    zet_op(o)
    tekst = "9 lagen toegevoegd. Nog geen laag voor: Faunavoorzieningen langs rijkswegen en…"
    assert o.succes == [tekst]
    assert o.tab.regel.text() == tekst


def test_lagen_zonder_vaste_certificaatinstelling_geven_een_melding_per_sessie_en_een_regel():
    # Review I6: de terugval op de oude bron (geen service) is zichtbaar, niet stil.
    from test_layers import met_verify_full

    o = ZetOpOpzet(ZetOpRoutes(qgz=qgz_antwoord(met_verify_full(ZONDER_WHEN))))
    o.laad()
    zet_op(o, aantal_meldingen=2)
    assert o.meldingen == [projects_tab.ZONDER_SERVICE]
    assert o.succes == [f"9 lagen toegevoegd. {projects_tab.ZONDER_SERVICE_REGEL}"]
    o.kies(0)
    assert o.tab.regel.text() == o.succes[0]
    QgsProject.instance().clear()
    zet_op(o, aantal_meldingen=3)
    assert o.meldingen == [projects_tab.ZONDER_SERVICE]  # één keer per sessie in de balk
    assert o.succes[-1].endswith(projects_tab.ZONDER_SERVICE_REGEL)


# -- lagen die niet geladen kunnen worden (motomoio/core#4431) ---------------------------------------------

ALLE_TABELLEN = frozenset(("motomo_data", s.table) for s in layers.read_layers(ZONDER_WHEN))
VERBINDING = ("db.example", "5432", "o'brien", "")  # de database van de lagen in zonder-when.qgz


def met_tabellen(tabellen):
    return layers.DatabaseCheck(True, frozenset(tabellen), VERBINDING)


def controle(monkeypatch, *uitkomsten):
    """`check_database` geeft achtereenvolgens deze uitkomsten; onthoudt in welke thread hij liep."""
    rij, threads = list(uitkomsten), []

    def check_database(qgz, authcfg):
        threads.append(threading.current_thread())
        return rij.pop(0) if len(rij) > 1 else rij[0]

    monkeypatch.setattr(layers, "check_database", check_database)
    return threads


def test_een_laag_op_een_tabel_die_er_nog_niet_is_wordt_overgeslagen_met_een_melding(monkeypatch):
    threads = controle(monkeypatch, met_tabellen(ALLE_TABELLEN - {("motomo_data", "meetpunt")}))
    o = ZetOpOpzet()
    o.laad()
    zet_op(o)
    tekst = "8 lagen toegevoegd; 1 overgeslagen omdat de data nog niet in je database staat: Meetpunt."
    assert o.meldingen == [tekst] and o.succes == []
    assert o.tab.regel.text() == tekst
    assert len(motomo_lagen()) == 8
    assert "meetpunt|geometrie|" not in layers.keys_in(QgsProject.instance(), PID)
    assert threads and all(t is not threading.main_thread() for t in threads)


def test_een_overgeslagen_laag_komt_er_bij_de_volgende_zet_op_wel(monkeypatch):
    controle(
        monkeypatch,
        met_tabellen(ALLE_TABELLEN - {("motomo_data", "meetpunt")}),
        met_tabellen(ALLE_TABELLEN),
    )
    o = ZetOpOpzet()
    o.laad()
    zet_op(o)
    zet_op(o, aantal_meldingen=2)
    assert o.succes == ["1 laag toegevoegd"]
    assert len(motomo_lagen()) == 9
    assert layers.removed_keys(QgsProject.instance(), PID) == []


def test_een_onbereikbare_database_geeft_een_melding_en_zet_niets_op(monkeypatch):
    controle(monkeypatch, layers.DatabaseCheck(reachable=False))
    o = ZetOpOpzet()
    o.laad()
    zet_op(o)
    assert o.meldingen == [projects_tab.ONBEREIKBAAR] and o.succes == []
    assert QgsProject.instance().mapLayers() == {}
    assert not o.tab.zet_op_bezig and o.tab.zet_op.isEnabled()


@pytest.mark.echte_lagen
def test_met_de_echte_controle_is_een_onbekende_host_onbereikbaar():
    # db.example (de host van de lagen) bestaat niet: de controle in de werkthread kan niet verbinden.
    o = ZetOpOpzet()
    o.laad()
    zet_op(o)
    assert o.meldingen == [projects_tab.ONBEREIKBAAR]
    assert QgsProject.instance().mapLayers() == {}


@pytest.mark.echte_lagen
def test_lagen_die_qgis_niet_kan_laden_worden_overgeslagen_met_een_melding(monkeypatch):
    # De controle kon niets zeggen (None: geen PostgreSQL-laag gevonden); de lagen zijn na het laden ongeldig.
    monkeypatch.setattr(layers, "check_database", lambda qgz, authcfg: None)
    o = ZetOpOpzet()
    o.laad()
    zet_op(o)
    assert o.meldingen == [
        "Geen lagen toegevoegd; 9 overgeslagen omdat QGIS ze niet kon laden: Meetpunt, Perceelnummer, Perceel en "
        "6 andere (zie het logboek)."
    ]
    assert QgsProject.instance().mapLayers() == {}


def test_een_fout_in_de_controle_laadt_niets_en_meldt_het(monkeypatch):
    def kapot(qgz, authcfg):
        raise RuntimeError("onverwacht")

    monkeypatch.setattr(layers, "check_database", kapot)
    monkeypatch.setattr(layers, "import_layers", lambda *a, **kw: pytest.fail("geladen zonder controle"))
    o = ZetOpOpzet()
    o.laad()
    zet_op(o)
    assert o.meldingen == [projects_tab.ZET_OP_MISLUKT] and o.succes == []
    assert not o.tab.zet_op_bezig


def test_een_afgebroken_controle_laadt_niets(monkeypatch):
    begonnen, verder = threading.Event(), threading.Event()

    def traag(qgz, authcfg):
        begonnen.set()
        verder.wait(10)
        return met_tabellen(ALLE_TABELLEN)

    monkeypatch.setattr(layers, "check_database", traag)
    monkeypatch.setattr(layers, "import_layers", lambda *a, **kw: pytest.fail("geladen na afbreken"))
    o = ZetOpOpzet()
    o.laad()
    o.kies(0)
    o.tab.zet_op.click()
    pomp(begonnen.is_set)
    [taak] = [t for t in o.tab._beheer.taken if t.description() == "motomo: database controleren"]
    taak.cancel()  # zoals in de taakbeheerder van QGIS
    verder.set()
    pomp(lambda: o.meldingen and not o.tab.zet_op_bezig)
    assert o.meldingen == [projects_tab.AFGEBROKEN]
    assert QgsProject.instance().mapLayers() == {}


def ongeldig_maken(monkeypatch):
    """De motomo-lagen die er nu staan gelden vanaf hier als ongeldig (zoals na openen zonder netwerk)."""
    kapot = {la.id() for la in motomo_lagen()}
    monkeypatch.setattr(layers, "is_valid", lambda laag: laag.id() not in kapot)
    return kapot


def test_ongeldige_lagen_zijn_niet_nieuw_maar_niet_geladen():
    o = ZetOpOpzet()
    o.laad()
    zet_op(o)
    with pytest.MonkeyPatch.context() as m:
        ongeldig_maken(m)
        o.tab.project_geopend()
        pomp(lambda: not o.tab.controle_bezig)
        regel = o.projecten()[0].text(1)
        assert "9 lagen niet geladen" in regel and "nieuwe" not in regel


def test_zet_op_herstelt_ongeldige_lagen_ter_plekke_en_meldt_wat_niet_laadt(monkeypatch):
    o = ZetOpOpzet()
    o.laad()
    zet_op(o)
    kapot = ongeldig_maken(monkeypatch)
    controle(monkeypatch, met_tabellen(ALLE_TABELLEN))
    zet_op(o, aantal_meldingen=2)  # db.example bestaat niet: het herstel lukt niet
    assert o.meldingen[-1] == (
        "Geen lagen toegevoegd; 9 staan er nog maar laden niet: Meetpunt, Perceelnummer, Perceel en 6 andere."
    )
    assert {la.id() for la in motomo_lagen()} == kapot  # niets vervangen, niets weggehaald, niets erbij


def test_de_melding_noemt_herstelde_lagen(monkeypatch):
    o = ZetOpOpzet()
    o.laad()
    zet_op(o)
    ongeldig_maken(monkeypatch)
    controle(monkeypatch, met_tabellen(ALLE_TABELLEN))
    monkeypatch.setattr(layers, "_herstel", lambda kapot, *a: (("meetpunt|geometrie|", "perceel|geometry|"), (), ()))
    zet_op(o, aantal_meldingen=2)
    assert o.succes[-1] == "2 lagen hersteld"


# -- de eigen standaardstijl (motomoio/core#4780) -------------------------------------------------------------

PAND = "pand_actueel|geometrie|"
MISLUKT_EEN = "De eigen stijl van 1 laag kon niet worden gelezen; die laag heeft de stijl van motomo."


def eigen_stijlen(monkeypatch, standaarden, bereikbaar=True):
    """De database is te bereiken en `read_own_defaults` geeft deze standaarden (of gooit deze fout); onthoudt in
    welke thread hij liep."""
    threads = []

    def read_own_defaults(qgz, authcfg):
        threads.append(threading.current_thread())
        if isinstance(standaarden, BaseException):
            raise standaarden
        return standaarden

    uitkomst = met_tabellen(ALLE_TABELLEN) if bereikbaar else layers.DatabaseCheck(False, connection=VERBINDING)
    monkeypatch.setattr(layers, "check_database", lambda qgz, authcfg: uitkomst)
    monkeypatch.setattr(layers, "read_own_defaults", read_own_defaults)
    return threads


def rood(qml=None):
    return {("pand_actueel", "geometrie"): layers.OwnStyle("rood", qml or qml_met_kleur("#ff0000"))}


def pand():
    return next(la for la in motomo_lagen() if la.customProperty(layers.KEY_PROPERTY) == PAND)


def test_zonder_database_leest_een_test_geen_eigen_standaarden(monkeypatch):
    def verbinden(qgz, authcfg):
        raise AssertionError("een test zonder database mag niet verbinden")

    monkeypatch.setattr(layers, "_database", verbinden)
    assert layers.read_own_defaults(ZONDER_WHEN, "bestaat-niet") == {}  # conftest vervangt hem


def test_zet_op_geeft_de_laag_de_eigen_standaard_en_noemt_hem_in_de_melding(monkeypatch):
    threads = eigen_stijlen(monkeypatch, rood())
    o = ZetOpOpzet()
    o.laad()
    zet_op(o)
    tekst = "9 lagen toegevoegd; 1 laag met je eigen stijl."
    assert o.succes == [tekst] and o.meldingen == []
    assert o.tab.regel.text() == tekst
    assert pand().styleManager().currentStyle() == "rood"
    assert threads and all(t is not threading.main_thread() for t in threads)


def test_zonder_eigen_standaard_is_de_melding_als_voorheen(monkeypatch):
    eigen_stijlen(monkeypatch, {})
    o = ZetOpOpzet()
    o.laad()
    zet_op(o)
    assert o.succes == ["9 lagen toegevoegd"] and o.meldingen == []


def test_een_eigen_stijl_die_niet_te_lezen_is_laat_zet_op_slagen_met_een_waarschuwing(monkeypatch):
    eigen_stijlen(monkeypatch, rood("<geen qml"))
    o = ZetOpOpzet()
    o.laad()
    zet_op(o)
    assert o.meldingen == [f"9 lagen toegevoegd. {MISLUKT_EEN}"] and o.succes == []
    assert len(motomo_lagen()) == 9
    assert pand().styleManager().currentStyle() == "Pand standaard"


def test_een_fout_bij_het_lezen_van_de_standaarden_laat_zet_op_slagen(monkeypatch):
    eigen_stijlen(monkeypatch, RuntimeError("geheim"))
    logboek = []
    QgsApplication.messageLog().messageReceived[str, str, "Qgis::MessageLevel"].connect(
        lambda tekst, tag, niveau: logboek.append(tekst)
    )
    o = ZetOpOpzet()
    o.laad()
    zet_op(o)
    assert o.succes == ["9 lagen toegevoegd"] and o.meldingen == []
    assert len(motomo_lagen()) == 9
    assert "Eigen stijlen lezen: RuntimeError" in logboek
    assert not any("geheim" in tekst for tekst in logboek + [o.tab.regel.text()])


def test_bij_een_onbereikbare_database_worden_de_standaarden_niet_gelezen(monkeypatch):
    threads = eigen_stijlen(monkeypatch, rood(), bereikbaar=False)
    o = ZetOpOpzet()
    o.laad()
    zet_op(o)
    assert o.meldingen == [projects_tab.ONBEREIKBAAR]
    assert threads == []


def uitkomst_met(**kw):
    return layers.ImportResult(("a", "b", "c"), (), (), **kw)


def test_de_tekst_telt_de_lagen_met_een_eigen_stijl():
    assert (
        projects_tab.zet_op_tekst(uitkomst_met(own_style=("a", "b")), {})
        == "3 lagen toegevoegd; 2 lagen met je eigen stijl."
    )
    assert projects_tab.zet_op_tekst(uitkomst_met(), {}) == "3 lagen toegevoegd"


def test_de_tekst_noemt_eigen_stijlen_die_niet_te_lezen_waren_na_de_rest():
    twee = "De eigen stijl van 2 lagen kon niet worden gelezen; die lagen hebben de stijl van motomo."
    assert projects_tab.zet_op_tekst(uitkomst_met(own_style_failed=("a", "b")), {}) == f"3 lagen toegevoegd. {twee}"
    beide = uitkomst_met(own_style=("c",), own_style_failed=("a",), missing_table=("d",))
    assert projects_tab.zet_op_tekst(beide, {"d": "Drones"}) == (
        "3 lagen toegevoegd; 1 overgeslagen omdat de data nog niet in je database staat: Drones; "
        f"1 laag met je eigen stijl. {MISLUKT_EEN}"
    )
    assert projects_tab.mislukt(uitkomst_met(own_style_failed=("a",)))
    assert not projects_tab.mislukt(uitkomst_met(own_style=("a",)))
