# SPDX-License-Identifier: GPL-2.0-or-later
"""De knop "Zet op in QGIS" en het bijhouden van nieuwe lagen in het tabblad Mijn projecten."""

import threading
from pathlib import Path

import pytest
from fakes import json_response
from qgis.core import QgsApplication, QgsProject
from qgis.PyQt.QtCore import QCoreApplication
from test_layers import met_extra_laag
from test_projects_tab import BASIS, ENTITEITEN, PID, Opzet, Routes, pomp

from motomo import config
from motomo.api.transport import Response
from motomo.core import layers
from motomo.ui import projects_tab

ZONDER_WHEN = (Path(__file__).parent / "fixtures" / "zonder-when.qgz").read_bytes()
WACHTWOORD = "db-wachtwoord-dat-nergens-mag-staan"
LOGIN = {
    "username": "mila_r",
    "password": WACHTWOORD,
    "host": "data-utrecht.db.motomo.nl",
    "port": 5432,
    "database": "data",
    "sslMode": "verify-full",
}
DB_URL = f"{config.API_URL}/databases/db1/credentials?role=mijn"


def qgz_antwoord(qgz=ZONDER_WHEN):
    return Response(200, {"content-type": "application/zip"}, qgz)


class ZetOpRoutes(Routes):
    """De catalogusroutes plus het QGIS-project en de databaselogin."""

    def __init__(self, qgz=None, login=None, **antwoorden):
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
    entiteiten = [{**e, "table": "pand_actueel"} if e["entity"] == "pand" else e for e in ENTITEITEN]
    o = ZetOpOpzet(ZetOpRoutes(entities=json_response(200, entiteiten)))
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
    assert o.succes[-1] == "Geen lagen toegevoegd; ze staan er al."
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


def test_een_fout_bij_het_bijhouden_is_een_melding():
    routes = ZetOpRoutes()
    o = ZetOpOpzet(routes)
    o.laad()
    zet_op(o)
    routes.antwoorden[f"/projects/{PID}/qgis"] = weigering("DB_UNAVAILABLE", 503)
    o.tab.vernieuwen()
    pomp(lambda: o.meldingen)
    assert o.meldingen == ["De database is nu niet bereikbaar. Probeer het straks opnieuw."]
