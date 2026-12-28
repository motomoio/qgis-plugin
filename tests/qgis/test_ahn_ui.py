# SPDX-License-Identifier: GPL-2.0-or-later
"""De knop "AHN" in het tabblad Mijn projecten en het venster ervan."""

import threading
from pathlib import Path

import pytest
from fakes import json_response
from qgis.core import QgsProject
from qgis.PyQt import sip
from test_ahn_task import ACCEPTEERD, LINK, geotiff
from test_projects_tab import Opzet, Routes, pomp

from motomo import config
from motomo.api.transport import Response
from motomo.ui.ahn_dialog import AhnDialog

BBOX = (5.0, 52.0, 5.2, 52.2)
TE_GROOT = json_response(
    413,
    {"error": {"code": "TE_GROOT", "message": "Te groot (dienst).", "geschat_gb": 2.5, "max_gb": 0.5, "uitwegen": []}},
)
BUITEN = json_response(
    422, {"error": {"code": "BUITEN_NEDERLAND", "message": "Het gebied ligt (deels) buiten Nederland."}}
)


class RasterRoutes(Routes):
    """De catalogusroutes plus de raster-dienst: de antwoorden komen uit een wachtrij."""

    def __init__(self, *raster, **antwoorden):
        super().__init__(**antwoorden)
        self.raster = list(raster)
        self.raster_calls = []
        self.raster_threads = []

    def request(self, method, url, headers, body, timeout_s=30):
        if url.startswith(config.RASTER_URL):
            self.raster_calls.append((method, url, dict(headers), body))
            self.raster_threads.append(threading.current_thread())
            antwoord = self.raster.pop(0)
            if callable(antwoord):
                antwoord = antwoord()
            return antwoord
        return super().request(method, url, headers, body, timeout_s)

    def download(self, method, url, headers, path, *, stil_s=30, geannuleerd=None):
        antwoord = self.request(method, url, headers, None)
        if antwoord.status == 200:
            Path(path).write_bytes(antwoord.body)
            return Response(200, antwoord.headers, b"")
        return antwoord


class AhnOpzet(Opzet):
    def __init__(self, routes, map):
        self.succes = []
        super().__init__(routes)
        self.map = map
        self.tab._succes = self.succes.append
        self.tab._kaartbeeld = lambda: BBOX
        self.laad()

    def open(self, nummer=0):
        self.kies(nummer)
        assert self.tab.ahn.isEnabled()
        self.tab.ahn.click()
        dialoog = self.tab.findChild(AhnDialog)
        dialoog.map.setText(str(self.map))
        return dialoog

    def aanvragen(self, dialoog):
        dialoog.aanvragen.click()
        pomp(lambda: not self.tab.ahn_bezig, 10)


@pytest.fixture(autouse=True)
def schoon_project():
    QgsProject.instance().clear()
    yield
    QgsProject.instance().clear()


def test_knop_werkt_op_het_gekozen_project(tmp_path):
    o = AhnOpzet(RasterRoutes(), tmp_path)
    assert o.tab.ahn.text() == "AHN" and o.tab.ahn.isEnabled()
    o.tab.boom.setCurrentItem(None)
    o.tab.boom.clearSelection()
    o.tab._knoppen_bijwerken()
    assert not o.tab.ahn.isEnabled()


def test_venster_standaardwaarden(tmp_path):
    o = AhnOpzet(RasterRoutes(), tmp_path)
    d = o.open()
    assert d.variant.currentData() == "dtm"
    assert d.stap.currentData() == 0.5
    assert [d.stap.itemData(i) for i in range(d.stap.count())] == [0.5, 1.0, 2.0, 5.0]
    assert d.gebied_project.isChecked() and d.gebied_project.isEnabled()
    d.map.setText("")
    d.reject()


def test_project_zonder_gebied_biedt_alleen_het_kaartbeeld(tmp_path):
    o = AhnOpzet(RasterRoutes(), tmp_path)
    d = o.open(1)  # "Heel NL", area kind none
    assert not d.gebied_project.isEnabled()
    assert d.gebied_kaartbeeld.isChecked()
    d.reject()


def test_standaardmap_is_de_projectmap_of_de_thuismap(tmp_path, monkeypatch):
    from motomo.ui import ahn_dialog

    monkeypatch.setattr(QgsProject.instance(), "homePath", lambda: str(tmp_path))
    assert ahn_dialog.standaard_map() == str(tmp_path)
    monkeypatch.setattr(QgsProject.instance(), "homePath", lambda: "")
    assert ahn_dialog.standaard_map() == str(__import__("pathlib").Path.home())


def test_gelukt_met_project_gebied_netwerk_buiten_de_hoofdthread(tmp_path):
    tiff = geotiff()
    routes = RasterRoutes(ACCEPTEERD, Response(200, {}, tiff))
    o = AhnOpzet(routes, tmp_path)
    d = o.open()
    d.variant.setCurrentIndex(d.variant.findData("dsm"))
    d.stap.setCurrentIndex(d.stap.findData(2.0))
    d.aanvragen.click()
    pomp(lambda: not o.tab.ahn_bezig, 10)

    # De dienst nam de aanvraag aan: het venster sluit en ruimt zich op (deleteLater). Of dat opruimen al liep,
    # hangt af van hoeveel rondes `pomp` nodig had tot de download klaar was (#4456).
    assert sip.isdeleted(d) or not d.isVisible()
    assert [m for m, *_ in routes.raster_calls] == ["POST", "GET"]
    assert all(t is not threading.main_thread() for t in routes.raster_threads)
    assert routes.raster_calls[0][2]["Authorization"] == "Bearer t"
    assert "Authorization" not in routes.raster_calls[1][2]
    assert routes.raster_calls[1][1] == LINK
    assert b'"geometry"' in routes.raster_calls[0][3] and b'"stap_m": 2.0' in routes.raster_calls[0][3]
    bestanden = list(tmp_path.glob("ahn-dsm-2m-*.tif"))
    assert len(bestanden) == 1 and bestanden[0].read_bytes() == tiff
    assert QgsProject.instance().mapLayersByName("AHN dsm 2 m")
    assert o.meldingen == []
    assert o.succes[0].startswith("AHN dsm 2 m aangevraagd (naar schatting 0,1 GB)")
    assert o.succes[-1] == f"AHN dsm 2 m toegevoegd: {bestanden[0].name}"
    assert o.tab.regel.text() == o.succes[-1] and o.tab.ahn.isEnabled()


def test_kaartbeeld_gaat_als_bbox_mee(tmp_path):
    routes = RasterRoutes(ACCEPTEERD, Response(200, {}, geotiff()))
    o = AhnOpzet(routes, tmp_path)
    d = o.open()
    d.gebied_kaartbeeld.setChecked(True)
    o.aanvragen(d)
    assert b'"bbox": [5.0, 52.0, 5.2, 52.2]' in routes.raster_calls[0][3]
    assert [c[1] for c in routes.calls if "/shape" in c] == []  # het gebied van het project is niet opgehaald


def test_kaartbeeld_onbekend_vraagt_niets_aan(tmp_path):
    routes = RasterRoutes()
    o = AhnOpzet(routes, tmp_path)
    o.tab._kaartbeeld = lambda: None
    d = o.open()
    d.gebied_kaartbeeld.setChecked(True)
    d.aanvragen.click()
    assert d.isVisible() and "kaartbeeld" in d.fout.text().lower()
    assert routes.raster_calls == [] and not o.tab.ahn_bezig
    d.reject()


def test_zonder_map_vraagt_niets_aan(tmp_path):
    routes = RasterRoutes()
    o = AhnOpzet(routes, tmp_path)
    d = o.open()
    d.map.setText("  ")
    d.aanvragen.click()
    assert d.isVisible() and "map" in d.fout.text().lower() and routes.raster_calls == []
    d.reject()


def test_te_groot_houdt_het_venster_open_met_de_cijfers(tmp_path):
    o = AhnOpzet(RasterRoutes(TE_GROOT), tmp_path)
    d = o.open()
    o.aanvragen(d)
    verwacht = "De uitsnede is naar schatting 2,5 GB; het maximum is 0,5 GB. Kies een grotere stap of het kaartbeeld."
    assert d.isVisible()
    assert d.fout.text() == verwacht and d.fout.isVisible()
    assert d.aanvragen.isEnabled() and d.stap.isEnabled()  # opnieuw proberen met een andere stap kan
    assert o.meldingen == [verwacht] and o.tab.regel.text() == verwacht
    assert list(tmp_path.iterdir()) == []
    d.reject()


@pytest.mark.parametrize(
    "antwoord, tekst",
    [
        (BUITEN, "Het gebied ligt (deels) buiten Nederland."),
        (
            json_response(422, {"error": {"code": "ONGELDIG", "message": "Ongeldige uitsnede-aanvraag."}}),
            "Ongeldige uitsnede-aanvraag.",
        ),
    ],
)
def test_weigering_toont_de_tekst_van_de_dienst(tmp_path, antwoord, tekst):
    o = AhnOpzet(RasterRoutes(antwoord), tmp_path)
    d = o.open()
    o.aanvragen(d)
    assert d.isVisible() and d.fout.text() == tekst
    assert o.meldingen == [tekst]
    d.reject()


def test_geen_verbinding_is_een_melding(tmp_path):
    from motomo.api.errors import ApiError

    def stuk():
        raise ApiError(0, None, "Geen verbinding met motomo.")

    o = AhnOpzet(RasterRoutes(stuk), tmp_path)
    d = o.open()
    o.aanvragen(d)
    assert o.meldingen == ["Geen verbinding met motomo."] and d.fout.text() == "Geen verbinding met motomo."
    d.reject()


def test_bezet_na_drie_herhalingen_is_een_melding(tmp_path, monkeypatch):
    from motomo.tasks import ahn

    bezet = json_response(503, {"error": {"code": "BEZET", "message": "Bezet."}}, **{"Retry-After": "10"})
    monkeypatch.setattr(ahn, "SLAAP_STAP_S", 0.0001)
    monkeypatch.setattr(ahn.raster, "MAX_WACHT_S", 0.001)
    o = AhnOpzet(RasterRoutes(bezet, bezet, bezet, bezet), tmp_path)
    d = o.open()
    # Zonder de aanpassing hierboven zou dit drie keer tien seconden wachten.
    d.aanvragen.click()
    pomp(lambda: not o.tab.ahn_bezig, 15)
    assert o.meldingen and "druk bezet" in o.meldingen[0]
    assert d.isVisible()
    d.reject()


def test_annuleren_tijdens_het_aanvragen(tmp_path):
    vrij = threading.Event()
    binnen = threading.Event()

    def blokkeer():
        binnen.set()
        vrij.wait(5)
        return ACCEPTEERD

    routes = RasterRoutes(blokkeer)
    o = AhnOpzet(routes, tmp_path)
    d = o.open()
    d.aanvragen.click()
    pomp(binnen.is_set)
    assert o.tab.ahn_bezig and not d.aanvragen.isEnabled()
    d.annuleren.click()
    vrij.set()
    pomp(lambda: not o.tab.ahn_bezig, 10)
    assert o.meldingen == [] and o.succes == []
    assert len(routes.raster_calls) == 1  # geen poll na het annuleren
    assert list(tmp_path.iterdir()) == [] and QgsProject.instance().mapLayers() == {}


def test_dock_sluiten_breekt_een_lopende_uitsnede_niet_af(tmp_path):
    vrij = threading.Event()
    binnen = threading.Event()

    def blokkeer():
        binnen.set()
        vrij.wait(5)
        return ACCEPTEERD

    routes = RasterRoutes(blokkeer, Response(200, {}, geotiff()))
    o = AhnOpzet(routes, tmp_path)
    d = o.open()
    d.aanvragen.click()
    pomp(binnen.is_set)
    o.tab.annuleer()  # wat de dock doet bij sluiten
    vrij.set()
    pomp(lambda: not o.tab.ahn_bezig, 10)
    assert len(list(tmp_path.glob("ahn-dtm-0.5m-*.tif"))) == 1
    assert QgsProject.instance().mapLayersByName("AHN dtm 0,5 m")


def test_unload_breekt_een_lopende_uitsnede_af(tmp_path):
    vrij = threading.Event()
    binnen = threading.Event()

    def blokkeer():
        binnen.set()
        vrij.wait(5)
        return ACCEPTEERD

    routes = RasterRoutes(blokkeer)
    o = AhnOpzet(routes, tmp_path)
    d = o.open()
    d.aanvragen.click()
    pomp(binnen.is_set)
    o.tab.sluit()
    vrij.set()
    pomp(lambda: not o.tab._beheer.taken, 10)
    assert len(routes.raster_calls) == 1
    assert list(tmp_path.iterdir()) == [] and QgsProject.instance().mapLayers() == {}


@pytest.mark.parametrize(
    "gebied, stap, advies",
    [
        ("project", 0.5, "Kies een grotere stap of het kaartbeeld."),
        ("kaartbeeld", 0.5, "Kies een grotere stap of zoom verder in."),
        ("kaartbeeld", 1.0, "Kies een grotere stap of zoom verder in."),
        ("project", 5.0, "Kies het kaartbeeld."),  # de grootste stap staat al: geen "grotere stap" meer
        ("kaartbeeld", 5.0, "Zoom verder in."),
    ],
)
def test_te_groot_advies_hangt_af_van_gebied_en_stap(tmp_path, gebied, stap, advies):
    o = AhnOpzet(RasterRoutes(TE_GROOT), tmp_path)
    d = o.open()
    d.gebied_kaartbeeld.setChecked(gebied == "kaartbeeld")
    d.gebied_project.setChecked(gebied == "project")
    d.stap.setCurrentIndex(d.stap.findData(stap))
    o.aanvragen(d)
    verwacht = f"De uitsnede is naar schatting 2,5 GB; het maximum is 0,5 GB. {advies}"
    assert d.fout.text() == verwacht  # het venster en de berichtenbalk geven dezelfde tekst
    assert o.meldingen == [verwacht] and o.tab.regel.text() == verwacht
    d.reject()


def test_niet_kunnen_opslaan_zegt_dat_in_balk_en_regel(tmp_path):
    """Schrijven gebeurt pas na het aannemen van de aanvraag; het venster is dan al dicht."""
    from motomo.api.transport import SchrijfFout

    class SchijfVol(RasterRoutes):
        def download(self, method, url, headers, path, *, stil_s=30, geannuleerd=None):
            raise SchrijfFout()

    o = AhnOpzet(SchijfVol(ACCEPTEERD), tmp_path)
    d = o.open()
    o.aanvragen(d)
    verwacht = (
        f"De uitsnede kon niet worden opgeslagen in {tmp_path}. Is er genoeg schijfruimte en mag je daar schrijven?"
    )
    assert o.meldingen == [verwacht]
    assert o.tab.regel.text() == verwacht
