# SPDX-License-Identifier: GPL-2.0-or-later
"""De knop "Maak offline map…" in Mijn projecten (motomoio/core#4838): het overzicht, de voortgang en de afloop. Zonder
database: de echte taak draait, maar `_kopieer` schrijft hier een leeg bestand in plaats van tabellen te lezen."""

import threading
import time
from pathlib import Path

import pytest
from fakes import json_response
from qgis.core import QgsApplication, QgsProject
from qgis.gui import QgsMessageBar
from qgis.PyQt.QtWidgets import QFileDialog, QTextBrowser
from test_offline_inventaris import postgis, wms
from test_projects_tab import (
    ENTITEITEN,
    PID,
    Opzet,
    Routes,
    pomp,
    stand,
    tabs_sluiten,  # noqa: F401 - autouse: de tabs na elke test sluiten
)
from test_zet_op import LOGIN as ZET_OP_LOGIN
from test_zet_op import ZetOpRoutes

from motomo.core import stijlopslag
from motomo.core.offline_inventaris import (
    REDEN_ANDERE_DATABASE,
    REDEN_FILTER,
    REDEN_GEEN_LEESRECHT,
    REDEN_GEEN_TABEL,
    NietMee,
)
from motomo.plugin import MotomoPlugin
from motomo.tasks.offline_kopie import Gekopieerd, KopieFout, OfflineKopieTask
from motomo.ui import offline_venster as ov
from motomo.ui import projects_tab

NAAM = "Veldwerk"
GEHEIM = "geheim-in-een-foutmelding"
TIJD = "2026-12-10T08:00:00Z"


# De database van de lagen uit `postgis`.
LOGIN = {**ZET_OP_LOGIN, "host": "db.invalid", "database": "klant"}


class Kopie(OfflineKopieTask):
    """De echte taak met een nagemaakte kopie. `poort` houdt hem vast bij de tweede tabel; `fout` komt daarna."""

    poort: "threading.Event | None" = None
    fout_bij_kopie: "Exception | None" = None
    gemaakt: "list[Kopie]" = []

    def __init__(self, *args):
        super().__init__(*args)
        self.cancels = 0
        self.tijden = {}
        self.uit_run = False
        Kopie.gemaakt.append(self)

    def cancel(self):
        self.cancels += 1
        super().cancel()

    def run(self):
        try:
            return super().run()
        finally:
            self.uit_run = True

    def _kopieer(self):
        kopieen = []
        for index, bron in enumerate(self._tabellen):
            self.tabel_begonnen.emit(index + 1, len(self._tabellen), bron.tabel)
            self.tijden = self._bijgewerkt()
            if index == 1 and Kopie.poort is not None:
                assert Kopie.poort.wait(10)
            self._stop_bij_annuleren()
            kolommen = ("details",) if bron.tabel == "pand" else ()
            kopieen.append(
                Gekopieerd(bron.tabel, bron.geometriekolom, bron.gpkg_tabel, 1, self.tijden.get(bron.tabel), kolommen)
            )
        if Kopie.fout_bij_kopie is not None:
            raise Kopie.fout_bij_kopie
        Path(self._paden.gpkg).touch()
        return tuple(kopieen)


class OfflineOpzet(Opzet):
    def __init__(self, map_, monkeypatch, routes=None, ingelogd=True):
        self.succes = []
        self.geopend_project = []
        self.map = map_
        super().__init__(routes or routes_met_login(), ingelogd)
        self.tab._succes = self.succes.append
        self.redenen = {}
        self.geschreven = []
        self.erbij = ()
        monkeypatch.setattr(projects_tab.layers, "ensure_db_authcfg", lambda login, database_id: "cfg0001")
        monkeypatch.setattr(projects_tab.tls, "service_for", lambda authcfg: "motomo-cfg0001")
        monkeypatch.setattr(projects_tab, "leesbaar", self._leesbaar)
        monkeypatch.setattr(projects_tab, "OfflineKopieTask", Kopie)
        monkeypatch.setattr(projects_tab, "schrijf_offline_project", self._schrijf)
        if ingelogd:
            self.laad()

    def _leesbaar(self, tabellen, authcfg, service, login):
        assert threading.current_thread() is not threading.main_thread()
        assert (authcfg, service) == ("cfg0001", "motomo-cfg0001")
        if isinstance(self.redenen, Exception):
            raise self.redenen
        return self.redenen

    def _schrijf(self, qgis_project, paden, gekopieerd, inventaris):
        assert threading.current_thread() is threading.main_thread()
        assert qgis_project is QgsProject.instance()
        if isinstance(self.erbij, Exception):
            raise self.erbij
        self.geschreven.append((paden, gekopieerd, inventaris))
        return self.erbij

    def knop(self):
        pomp(lambda: not self.tab._lagen_timer.isActive())
        return self.tab.offline

    def open(self):
        assert self.knop().isEnabled()
        self.tab.offline.click()
        pomp(lambda: self.tab.offline_stand != "voorbereiden")
        return self.tab.offline_venster

    def start(self):
        venster = self.open()
        venster.map.setText(str(self.map))
        venster.maken.click()

    def klaar(self):
        pomp(lambda: self.tab.offline_stand == "rust" and not self.tab._beheer.taken, 10)


def routes_met_login():
    aspect = {**ENTITEITEN[0]["aspects"][0], "table": "gebruiksdoel", "state": stand(rows=7)}
    pand = {**ENTITEITEN[0], "aspects": [aspect]}
    return ZetOpRoutes(login=json_response(200, LOGIN), entities=json_response(200, [pand, ENTITEITEN[1]]))


def lagen():
    """Drie tabellen van motomo, waarvan één onbekend in de catalogus, en een laag van een andere dienst."""
    qgis_project = QgsProject.instance()
    postgis(qgis_project, "Panden", "pand", motomo=PID)
    postgis(qgis_project, "Gebruiksdoelen", "gebruiksdoel", "", motomo=PID)
    postgis(qgis_project, "Percelen", "perceel", motomo=PID)
    wms(qgis_project, "Luchtfoto")


def groepen(venster):
    uit = {}
    for i in range(venster.lijst.topLevelItemCount()):
        groep = venster.lijst.topLevelItem(i)
        uit[groep.text(0)] = [(groep.child(j).text(0), groep.child(j).text(1)) for j in range(groep.childCount())]
    return uit


@pytest.fixture(autouse=True)
def schoon():
    Kopie.poort = Kopie.fout_bij_kopie = None
    Kopie.gemaakt = []
    QgsProject.instance().clear()
    yield
    if Kopie.poort is not None:
        Kopie.poort.set()
    QgsProject.instance().clear()


@pytest.fixture
def logboek():
    regels = []

    def ontvang(tekst, _tag, _niveau):
        regels.append(tekst)

    QgsApplication.messageLog().messageReceived.connect(ontvang)
    yield regels
    QgsApplication.messageLog().messageReceived.disconnect(ontvang)


@pytest.fixture
def o(tmp_path, monkeypatch):
    QgsProject.instance().setTitle(NAAM)
    lagen()
    return OfflineOpzet(tmp_path, monkeypatch)


def in_de_balk(tekst):
    """Wat de gebruiker leest als de plugin `tekst` in de echte berichtenbalk zet: die leest hem als HTML."""

    class Iface:
        balk = QgsMessageBar()

        def messageBar(self):  # noqa: N802 - de naam van QGIS
            return self.balk

    iface = Iface()
    MotomoPlugin(iface)._succes(tekst)
    (regel,) = iface.balk.findChildren(QTextBrowser)
    return regel.toPlainText()


def doelmap(o):
    return o.map / f"{NAAM} offline"


# -- de knop ---------------------------------------------------------------------------------------------


def test_zonder_sessie_is_de_knop_uit(tmp_path, monkeypatch):
    lagen()
    o = OfflineOpzet(tmp_path, monkeypatch, ingelogd=False)
    assert o.tab.offline.text() == "Maak offline map…"
    assert not o.tab.offline.isEnabled() and o.tab.offline.toolTip() == ov.TIP_GEEN_SESSIE


def test_de_knop_volgt_het_open_project_en_niet_de_boom(tmp_path, monkeypatch):
    o = OfflineOpzet(tmp_path, monkeypatch)
    wms(QgsProject.instance(), "Luchtfoto")
    assert not o.knop().isEnabled() and o.tab.offline.toolTip() == ov.TIP_GEEN_LAGEN
    laag = postgis(QgsProject.instance(), "Panden", "pand", motomo="een-ander-project")
    assert o.knop().isEnabled() and o.tab.offline.toolTip() == ov.TIP_OFFLINE
    o.kies(1)
    assert o.tab.offline.isEnabled()
    o.tab.boom.setCurrentItem(None)
    o.tab.boom.clearSelection()
    o.tab._knoppen_bijwerken()
    assert o.tab.offline.isEnabled()
    QgsProject.instance().removeMapLayer(laag.id())
    assert not o.knop().isEnabled()


def test_de_knop_volgt_de_lagen_ook_zonder_motomo_projecten(tmp_path, monkeypatch):
    monkeypatch.setattr(OfflineOpzet, "laad", lambda self: None)  # er komt geen project om op te wachten
    o = OfflineOpzet(tmp_path, monkeypatch, Routes(projects=json_response(200, [])))
    pomp(lambda: not o.tab.bezig)
    postgis(QgsProject.instance(), "Panden", "pand", motomo=PID)
    assert o.knop().isEnabled()


# -- het overzicht ---------------------------------------------------------------------------------------


def test_het_venster_noemt_wat_mee_gaat_wat_niet_en_wat_een_verbinding_nodig_heeft(o):
    o.redenen = {("perceel", "geometrie"): REDEN_GEEN_LEESRECHT}
    postgis(QgsProject.instance(), "Bomen", "boom", motomo=PID)
    venster = o.open()
    assert groepen(venster) == {
        ov.GROEP_MEE: [("Panden", "1.200"), ("Gebruiksdoelen", "7"), ("Bomen", ov.RIJEN_ONBEKEND)],
        ov.GROEP_NIET_MEE: [("Percelen", REDEN_GEEN_LEESRECHT)],
        ov.GROEP_VERBINDING: [("Luchtfoto", "")],
    }
    assert venster.maken.isEnabled() and not o.tab.offline.isEnabled()
    venster.annuleren.click()
    assert o.tab.offline_venster is None and o.tab.offline.isEnabled()
    assert Kopie.gemaakt == [] and list(o.map.iterdir()) == []


def test_kan_er_niets_mee_dan_is_maken_uit(o):
    o.redenen = {(t, k): REDEN_GEEN_TABEL for t, k in (("pand", "geometrie"), ("gebruiksdoel", ""))}
    o.redenen["perceel", "geometrie"] = REDEN_GEEN_TABEL
    venster = o.open()
    assert not venster.maken.isEnabled() and venster.fout.text() == ov.NIETS_MEE
    assert [naam for naam, _ in groepen(venster)[ov.GROEP_NIET_MEE]] == ["Panden", "Gebruiksdoelen", "Percelen"]


def test_zonder_laag_die_laadt_vraagt_hij_de_database_niets(o, monkeypatch):
    monkeypatch.setattr(projects_tab.layers, "is_valid", lambda laag: False)
    o.redenen = AssertionError("vraagt de database")
    venster = o.open()
    assert not venster.maken.isEnabled() and len(groepen(venster)[ov.GROEP_NIET_MEE]) == 3


def test_het_voorstel_is_de_projectmap_en_anders_de_thuismap(o, monkeypatch, tmp_path):
    assert o.open().gekozen_map() == str(Path.home())
    o.tab.offline_venster.annuleren.click()
    monkeypatch.setattr(QgsProject.instance(), "homePath", lambda: str(tmp_path))
    venster = o.open()
    assert venster.gekozen_map() == str(tmp_path)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_args: "/een/andere")
    venster.kies_map.click()
    assert venster.gekozen_map() == "/een/andere"
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_args: "")  # geannuleerd
    venster.kies_map.click()
    assert venster.gekozen_map() == "/een/andere"


def test_een_bestaande_doelmap_houdt_het_venster_open(o):
    doelmap(o).mkdir()
    o.start()
    venster = o.tab.offline_venster
    assert venster.isVisible() and venster.fout.text() == ov.MAP_BESTAAT
    assert Kopie.gemaakt == [] and list(doelmap(o).iterdir()) == []


@pytest.mark.parametrize("tekst", ["", "  ", "/bestaat/niet"])
def test_zonder_bestaande_map_start_er_niets(o, tekst):
    venster = o.open()
    venster.map.setText(tekst)
    venster.maken.click()
    assert venster.isVisible() and venster.fout.text() == ov.MAP_WEG and Kopie.gemaakt == []


def test_lagen_van_een_andere_organisatie_gaan_niet_mee(o):
    postgis(QgsProject.instance(), "Panden elders", "pand", motomo="elders", host="ander.invalid")
    o.start()
    o.klaar()
    ((_paden, _gekopieerd, inv),) = o.geschreven
    assert "Panden elders" not in [naam for bron in inv.mee for naam in bron.laag_namen]
    assert [(laag.naam, laag.reden) for laag in inv.niet_mee] == [("Panden elders", REDEN_ANDERE_DATABASE)]
    assert "Panden elders" in in_de_balk(*o.succes)


def test_met_alleen_lagen_van_een_andere_organisatie_start_er_niets(tmp_path, monkeypatch):
    postgis(QgsProject.instance(), "Panden elders", "pand", motomo="elders", host="ander.invalid")
    o = OfflineOpzet(tmp_path, monkeypatch)
    o.redenen = AssertionError("vraagt de database")
    venster = o.open()
    assert not venster.maken.isEnabled() and venster.fout.text() == ov.ANDERE_ORGANISATIE
    assert groepen(venster) == {ov.GROEP_NIET_MEE: [("Panden elders", REDEN_ANDERE_DATABASE)]}
    assert Kopie.gemaakt == [] and list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("eerste", ["mislukt", "hangt"])
def test_zonder_geladen_tabblad_kloppen_de_namen_en_aantallen_toch(tmp_path, monkeypatch, eerste):
    lagen()
    poort, routes = threading.Event(), routes_met_login()
    projecten, aanroepen = routes.antwoorden["/projects"], []

    def antwoord():
        aanroepen.append(1)
        if len(aanroepen) > 1:
            return projecten
        if eerste == "hangt":
            poort.wait(10)
        return json_response(503, {"statusCode": 503, "message": "Even geduld."})

    routes.antwoorden["/projects"] = antwoord
    monkeypatch.setattr(OfflineOpzet, "laad", lambda self: pomp(lambda: aanroepen))
    o = OfflineOpzet(tmp_path, monkeypatch, routes)
    if eerste == "mislukt":
        pomp(lambda: not o.tab.bezig)
    try:
        venster = o.open()
        assert o.tab._projecten == {}
        assert ("Panden", "1.200") in groepen(venster)[ov.GROEP_MEE]
        venster.map.setText(str(tmp_path))
        venster.maken.click()
        pomp(lambda: o.geschreven, 10)
        assert o.geschreven[0][2].projecten == ((PID, "Utrecht"),)
    finally:
        poort.set()


# -- de voorbereiding mislukt ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "fout, tekst",
    [
        (stijlopslag.Onbereikbaar(GEHEIM), ov.ONBEREIKBAAR),
        (stijlopslag.AndereLogin(GEHEIM), ov.ANDERE_LOGIN),
        (RuntimeError(GEHEIM), ov.MISLUKT),
    ],
)
def test_een_fout_bij_de_leesrechten_geeft_een_vaste_tekst(o, logboek, fout, tekst):
    o.redenen = fout
    assert o.open() is None
    assert o.meldingen == [tekst] and o.tab.offline.isEnabled()
    assert not any(GEHEIM in regel for regel in logboek)


def test_zonder_databaselogin_volgt_de_uitleg_van_zet_op(tmp_path, monkeypatch):
    lagen()
    weigering = json_response(404, {"statusCode": 404, "code": "NO_DB_LOGIN", "message": "x"})
    o = OfflineOpzet(tmp_path, monkeypatch, ZetOpRoutes(login=weigering))
    assert o.open() is None
    assert o.meldingen == [projects_tab.ZET_OP_UITLEG["NO_DB_LOGIN"]]


def test_zonder_levering_volgt_de_reden(tmp_path, monkeypatch):
    lagen()
    levering = json_response(200, {"state": "not-delivering", "reason": "no-right"})
    o = OfflineOpzet(tmp_path, monkeypatch, ZetOpRoutes(delivery=levering))
    assert o.open() is None
    assert o.meldingen == [projects_tab.LEVERING["no-right"]]


def test_zonder_service_volgt_een_vaste_tekst(o, monkeypatch):
    monkeypatch.setattr(projects_tab.tls, "service_for", lambda authcfg: None)
    assert o.open() is None
    assert o.meldingen == [ov.GEEN_SERVICE]


# -- voortgang en annuleren ------------------------------------------------------------------------------


def test_voortgang_per_tabel_en_annuleren_laat_geen_map_achter(o):
    Kopie.poort = threading.Event()
    o.start()
    pomp(lambda: o.tab.offline_regel.text() == "Tabel 2 van 3: gebruiksdoel")
    assert o.tab.offline_venster is None
    assert o.tab.offline_regel.isVisible() and o.tab.offline_annuleren.isVisible()
    assert not o.tab.offline.isEnabled() and o.tab.offline.toolTip() == ov.TIP_BEZIG
    assert doelmap(o).is_dir()
    o.tab.offline_annuleren.click()
    (taak,) = Kopie.gemaakt
    assert taak.cancels == 1
    assert o.tab.offline_regel.text() == ov.WORDT_GEANNULEERD and not o.tab.offline_annuleren.isEnabled()
    Kopie.poort.set()
    o.klaar()
    assert list(o.map.iterdir()) == []
    assert o.meldingen == o.succes == o.geschreven == []
    assert o.tab.offline.isEnabled() and not o.tab.offline_regel.isVisible()


@pytest.mark.parametrize("einde", ["knop", "annuleer", "sluit"])
def test_annuleren_als_de_taak_net_klaar_is_laat_geen_map_achter(o, einde):
    """`run` is klaar en QGIS meldt dat pas in de volgende ronde van de event loop: dan ruimt `finished` op."""
    o.start()
    (taak,) = Kopie.gemaakt
    tot = time.monotonic() + 10
    while not taak.uit_run and time.monotonic() < tot:
        time.sleep(0.01)  # zonder event loop: `finished` komt zo nog niet
    assert taak.uit_run and o.tab._offline is not None
    assert (doelmap(o) / f"{NAAM}.gpkg").exists()
    {"knop": o.tab.offline_annuleren.click, "annuleer": o.tab.annuleer, "sluit": o.tab.sluit}[einde]()
    pomp(lambda: not o.tab._beheer.taken, 10)
    assert list(o.map.iterdir()) == [] and o.meldingen == o.succes == o.geschreven == []


@pytest.mark.parametrize("einde", ["annuleer", "sluit"])
def test_dock_dicht_of_unload_breekt_de_kopie_af(o, einde):
    Kopie.poort = threading.Event()
    o.start()
    pomp(lambda: "Tabel 2" in o.tab.offline_regel.text())
    getattr(o.tab, einde)()
    Kopie.poort.set()
    pomp(lambda: not o.tab._beheer.taken, 10)
    assert list(o.map.iterdir()) == [] and o.meldingen == o.succes == o.geschreven == []


def test_annuleren_in_de_taakbeheerder_van_qgis(o):
    Kopie.poort = threading.Event()
    o.start()
    pomp(lambda: "Tabel 2" in o.tab.offline_regel.text())
    QgsApplication.taskManager().cancelAll()
    Kopie.poort.set()
    o.klaar()
    assert list(o.map.iterdir()) == [] and o.meldingen == [] and o.tab.offline.isEnabled()


def test_dock_dicht_sluit_het_overzicht(o):
    o.open()
    o.tab.annuleer()
    assert o.tab.offline_venster is None and o.tab.offline_stand == "rust" and o.tab.offline.isEnabled()


def test_een_ander_qgis_project_openen_stopt_de_kopie(o):
    Kopie.poort = threading.Event()
    o.start()
    pomp(lambda: "Tabel 2" in o.tab.offline_regel.text())
    QgsProject.instance().clear()
    Kopie.poort.set()
    o.klaar()
    assert list(o.map.iterdir()) == [] and o.geschreven == []
    assert o.meldingen == [ov.PROJECT_GEWISSELD]


def test_een_ander_qgis_project_openen_sluit_het_overzicht(o):
    o.open()
    QgsProject.instance().clear()
    assert o.tab.offline_venster is None and o.tab.offline_stand == "rust"
    assert o.meldingen == [ov.PROJECT_GEWISSELD]


# -- de afloop -------------------------------------------------------------------------------------------


def test_na_afloop_het_pad_de_tekstkolommen_en_wat_niet_mee_kon(o, monkeypatch):
    gelezen = []
    monkeypatch.setattr(QgsProject.instance(), "read", lambda pad: gelezen.append(pad) or True, raising=False)
    o.redenen = {("perceel", "geometrie"): REDEN_GEEN_LEESRECHT}
    o.erbij = (NietMee("x", "<b>A<c & d &amp; e", REDEN_FILTER),)
    o.start()
    o.klaar()
    (paden, gekopieerd, inv), = o.geschreven
    assert paden.map == str(doelmap(o)) and doelmap(o).is_dir()
    assert [k.brontabel for k in gekopieerd] == ["pand", "gebruiksdoel"]
    assert inv.projecten == ((PID, "Utrecht"),)
    tekst = in_de_balk(*o.succes)
    assert str(doelmap(o)) in tekst and "pand.details" in tekst and "Percelen, <b>A<c & d &amp; e." in tekst
    assert o.meldingen == []
    vraag = o.tab.offline_vraag
    assert vraag.text().startswith(ov.OPENEN_VRAAG) and f"<b>A<c & d &amp; e: {REDEN_FILTER}" in vraag.text()
    assert gelezen == []
    vraag.openen.click()
    # Niet binnen de klik: een project openen verwerkt events, en dan ruimt Qt de vraag op terwijl zij haar eigen
    # klik nog afhandelt (QGIS 3.44.8 op macOS liep daarop vast).
    assert gelezen == [] and o.tab.offline_vraag is None
    pomp(lambda: gelezen == [paden.qgz])


def test_niet_openen_laat_het_open_project_staan(o):
    geopend = []
    o.tab._open_project = geopend.append
    o.start()
    o.klaar()
    assert o.succes == [ov.klaar_tekst(o.geschreven[0][0], o.geschreven[0][1], ())]
    assert "Niet meegegaan" not in o.succes[0]
    o.tab.offline_vraag.niet_nu.click()
    assert geopend == [] and o.tab.offline_vraag is None and doelmap(o).is_dir()


def test_de_tijden_komen_uit_de_catalogus_buiten_de_hoofdthread(o):
    eerder = len(o.routes.calls)
    o.start()
    o.klaar()
    (taak,) = Kopie.gemaakt
    assert taak.tijden == {"pand": TIJD, "gebruiksdoel": TIJD}
    assert any(url.endswith("/entities") for url in o.routes.calls[eerder:])
    assert all(t is not threading.main_thread() for t in o.routes.threads)


def test_een_dienst_die_even_niet_antwoordt_breekt_de_kopie_niet_af(o):
    venster = o.open()
    o.routes.antwoorden["/entities"] = json_response(503, {"statusCode": 503, "message": "Even geduld."})
    venster.map.setText(str(o.map))
    venster.maken.click()
    o.klaar()
    assert Kopie.gemaakt[0].tijden == {} and len(o.geschreven) == 1 and o.meldingen == []


def test_een_fout_van_de_kopie_toont_haar_tekst_en_biedt_niets_aan(o):
    Kopie.fout_bij_kopie = KopieFout("Vaste tekst.")
    o.start()
    o.klaar()
    assert o.meldingen == ["Vaste tekst."] and o.succes == [] and o.tab.offline_vraag is None
    assert list(o.map.iterdir()) == [] and o.tab.offline.isEnabled()


@pytest.mark.parametrize("fout, tekst", [(KopieFout("Vaste tekst."), "Vaste tekst."), (OSError(GEHEIM), ov.MISLUKT)])
def test_kan_het_project_niet_geschreven_worden_dan_gaat_de_map_weg(o, logboek, fout, tekst):
    o.erbij = fout
    o.start()
    o.klaar()
    assert o.meldingen == [tekst] and o.succes == [] and o.tab.offline_vraag is None
    assert list(o.map.iterdir()) == []
    assert not any(GEHEIM in regel for regel in logboek)


# -- openen in QGIS --------------------------------------------------------------------------------------


@pytest.mark.parametrize("bewaard, geopend", [(True, ["a.qgz"]), (False, [])])
def test_openen_vraagt_qgis_eerst_om_het_open_project_op_te_slaan(bewaard, geopend):
    class Iface:
        def __init__(self):
            self.vragen, self.geopend = [], []

        def newProject(self, vraag=False):  # noqa: N802 - de naam van QGIS
            self.vragen.append(vraag)
            return bewaard

        def addProject(self, pad):  # noqa: N802
            self.geopend.append(pad)

    iface = Iface()
    MotomoPlugin(iface)._open_project("a.qgz")
    assert iface.vragen == [True] and iface.geopend == geopend


def test_de_knop_maakt_het_tabblad_niet_breder(o):
    """In een smal dock is er geen ruimte voor een knop naast "Zet op in QGIS" en "Loskoppelen…"."""
    andere = o.tab.zet_op.minimumSizeHint().width()
    assert o.tab._opzetten.minimumSizeHint().width() < andere + o.tab.offline.minimumSizeHint().width()
