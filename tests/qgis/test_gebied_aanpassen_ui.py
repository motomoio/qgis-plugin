# SPDX-License-Identifier: GPL-2.0-or-later
"""Mijn projecten: "Gebied aanpassen…" (#4427), tegen een nagebootste dienst die zich gedraagt zoals de code van
motomo (tests/unit/nepdienst.py): de echte OAuthSession, het echte Schrijfrecht en de echte SchrijfActie.

Het venster toont het huidige gebied, biedt de gebiedskeuze van "Nieuw project…", vraagt de proefstand (data:read)
en slaat pas op na een geslaagde proefstand van precies dat gebied, met precies die bytes; verdwijnt er data, dan
eerst een bevestiging waarop Enter nooit bevestigt."""

from __future__ import annotations

import json
import threading
import time

import pytest
from nepdienst import LEESSCOPES, NepDienst, _json
from qgis.core import QgsCoordinateReferenceSystem as Crs
from qgis.core import QgsFeature, QgsGeometry, QgsMapSettings, QgsProject, QgsRectangle, QgsVectorLayer
from qgis.PyQt import sip
from qgis.PyQt.QtCore import QCoreApplication, QEvent, QObject, QSize, Qt, pyqtSignal
from qgis.PyQt.QtWidgets import QApplication, QMessageBox, QPushButton, QRadioButton, QWidget

from motomo import config
from motomo.api.client import ApiClient
from motomo.api.errors import ApiError
from motomo.auth.oauth import OAuthSession
from motomo.auth.schrijfrecht import Schrijfrecht
from motomo.core import gebied_aanpassen as ga
from motomo.ui import gebied_aanpassen_venster as venster_mod
from motomo.ui import projects_tab
from motomo.ui.projects_tab import ProjectsTab
from motomo.ui.schrijven import GEANNULEERD

A = "6f1c1d6a-0000-4000-8000-00000000000a"
B = "6f1c1d6a-0000-4000-8000-00000000000b"
SCHRIJFSCOPES = LEESSCOPES + " catalog:write"
UTRECHT = {"type": "gemeente", "ref": "GM0344", "label": "Utrecht", "context": "Utrecht"}
ZEIST = {"type": "gemeente", "ref": "GM0355", "label": "Zeist", "context": "Utrecht"}
VERSIE = "2026-12-01T09:00:00.000Z"  # de `updatedAt` die de nagebootste dienst geeft tot er iets wordt opgeslagen
AMSTERDAM = {"type": "gemeente", "ref": "GM0363", "label": "Amsterdam", "context": "Noord-Holland"}
KAART, SELECTIE, LIJST = 0, 1, 2


@pytest.fixture(autouse=True)
def nep_hosts(monkeypatch):
    import nepdienst

    monkeypatch.setattr(config, "API_URL", nepdienst.API)
    monkeypatch.setattr(config, "PRM_URL", nepdienst.PRM_URL)
    monkeypatch.setattr(config, "WEB_URL", "https://motomo.example")


def pomp(voorwaarde, seconden=10):
    einde = time.monotonic() + seconden
    while time.monotonic() < einde:
        QCoreApplication.processEvents()
        if voorwaarde():
            return
        time.sleep(0.01)
    raise AssertionError("voorwaarde niet bereikt")


def wacht(seconden):
    einde = time.monotonic() + seconden
    while time.monotonic() < einde:
        QCoreApplication.processEvents()
        time.sleep(0.01)


class MemoryStore:
    def __init__(self, data):
        self.data = data

    def load(self):
        return dict(self.data) if self.data is not None else None

    def save(self, data):
        self.data = dict(data)

    def clear(self):
        self.data = None


class TraagDienst(NepDienst):
    """`proef_vertraging_s`: de proefstand komt pas na zoveel seconden terug (buiten de hoofdthread)."""

    def __init__(self):
        super().__init__()
        self.proef_vertraging_s = 0.0
        self.project_vertraging_s = 0.0
        self.project_antwoord = None  # vervangt het antwoord op GET /projects/:id
        self.draden: list[tuple[str, threading.Thread]] = []

    def request(self, method, url, headers, body, timeout_s=30):
        self.draden.append((method, threading.current_thread()))
        if method == "POST" and url.endswith("/area-preview") and self.proef_vertraging_s:
            time.sleep(self.proef_vertraging_s)
        if method == "GET" and url.rsplit("/", 1)[-1] in (A, B) and self.project_vertraging_s:
            time.sleep(self.project_vertraging_s)
        if method == "GET" and url.rsplit("/", 1)[-1] in (A, B) and self.project_antwoord is not None:
            self.aanroepen.append((method, url))
            return self.project_antwoord
        return super().request(method, url, headers, body, timeout_s)


class Kaart(QObject):
    extentsChanged = pyqtSignal()
    rotationChanged = pyqtSignal(float)

    def __init__(self):
        super().__init__()
        self.instellingen = QgsMapSettings()
        self.instellingen.setDestinationCrs(Crs("EPSG:28992"))
        self.instellingen.setOutputSize(QSize(400, 300))
        self.instellingen.setExtent(QgsRectangle(150000, 460000, 160000, 467500))
        self.actief = None

    def mapSettings(self):
        return self.instellingen

    def currentLayer(self):
        return self.actief

    def zoom(self, extent):
        self.instellingen.setExtent(extent)
        self.extentsChanged.emit()


OPZETTEN: list = []
LAGEN: list = []


@pytest.fixture(autouse=True)
def ruim_op():
    yield
    while OPZETTEN:
        o = OPZETTEN.pop()
        if not sip.isdeleted(o.tab):
            o.tab.sluit()
        if not sip.isdeleted(o.ouder):
            o.ouder.hide()
            o.ouder.deleteLater()
    for laag_id in LAGEN:
        if QgsProject.instance().mapLayer(laag_id) is not None:
            QgsProject.instance().removeMapLayer(laag_id)
    LAGEN.clear()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QCoreApplication.processEvents()


def laag(wkts, naam="Gemeenten"):
    lg = QgsVectorLayer("Polygon?crs=EPSG:28992", naam, "memory")
    features = []
    for wkt in wkts:
        f = QgsFeature(lg.fields())
        f.setGeometry(QgsGeometry.fromWkt(wkt))
        features.append(f)
    lg.dataProvider().addFeatures(features)
    QgsProject.instance().addMapLayer(lg)
    LAGEN.append(lg.id())
    lg.selectAll()
    return lg


def vierkant(x, y, zijde=1000):
    return f"POLYGON(({x} {y},{x + zijde} {y},{x + zijde} {y + zijde},{x} {y + zijde},{x} {y}))"


def project(pid=A, naam="Alpha", area=None, entities=("pand",), level="wijzigen", work_area=False, shape=None):
    return {
        "id": pid,
        "name": naam,
        "area": area if area is not None else {"kind": "areas", "areas": [UTRECHT, ZEIST]},
        "shape": shape,
        "entities": list(entities),
        "level": level,
        "workArea": work_area,
        "description": None,
    }


class Opzet:
    def __init__(self, projecten=None, scopes=SCHRIJFSCOPES, schrijfrecht=True):
        OPZETTEN.append(self)
        self.dienst = TraagDienst()
        cid = self.dienst.registreer_bestaand(scopes=SCHRIJFSCOPES)
        rt = self.dienst.geef_refresh_token(cid, scopes)
        self.store = MemoryStore({"client_id": cid, "port": self.dienst.poorten[cid], "refresh_token": rt})
        self.sessie = OAuthSession(self.dienst, self.store, self.dienst)
        self.ingelogd = True
        assert self.sessie.access_token()
        self.dienst.gebieden = [UTRECHT, ZEIST, AMSTERDAM]
        self.dienst.projecten = projecten if projecten is not None else [project()]
        self.dienst.entiteiten = [{"entity": "pand", "title": "Pand", "projectIds": [A], "aspects": []}]
        self.meldingen: list[str] = []
        self.successen: list[str] = []
        self.urls: list[str] = []
        self.kaart = Kaart()
        self.ouder = QWidget()
        self.tab = ProjectsTab(
            ApiClient(self.dienst, self.sessie),
            self.meldingen.append,
            ingelogd=lambda: self.ingelogd,
            succes=self.successen.append,
            open_url=self.urls.append,
            parent=self.ouder,
            schrijfrecht=Schrijfrecht(self.sessie) if schrijfrecht else None,
            kaart=lambda: self.kaart,
        )
        self.tab.sessie_bijgewerkt()
        pomp(lambda: not self.tab.bezig and self.tab.boom.topLevelItemCount() == len(self.dienst.projecten))

    def kies(self, index):
        self.tab.boom.setCurrentItem(self.tab.boom.topLevelItem(index))

    def open(self, index=0):
        self.kies(index)
        self.tab.gebied_aanpassen.click()
        pomp(lambda: self.tab.gebied_venster is not None)
        v = self.tab.gebied_venster
        assert v.isVisible()
        return v

    def project_gets(self):
        return [u for m, u in self.dienst.aanroepen if m == "GET" and u.rsplit("/", 1)[-1] in (A, B)]

    def volgorde(self):
        """De aanroepen op het project zelf, in volgorde: GET (vers ophalen), POST (proefstand), PATCH."""
        return [m for m, u in self.dienst.aanroepen if u.rsplit("/", 1)[-1] in (A, B, "area-preview")]

    def proeven(self):
        return [u for m, u in self.dienst.aanroepen if m == "POST" and u.endswith("/area-preview")]

    def patches(self):
        return [u for m, u in self.dienst.aanroepen if m == "PATCH"]

    def laden(self):
        return len([u for m, u in self.dienst.aanroepen if m == "GET" and u.endswith("/org-catalog/projects")])


def zoeker(v):
    return v.bronnen[LIJST].zoeker


def gekozen_teksten(z):
    return [z.gekozen_lijst.item(i).text() for i in range(z.gekozen_lijst.count())]


def verwijder(v, index=0):
    z = zoeker(v)
    z.gekozen_lijst.clearSelection()
    z.gekozen_lijst.item(index).setSelected(True)
    z.verwijderen.click()


def bekeken(o, v):
    """Klik op Bekijk gevolgen en wacht op het antwoord."""
    voor = len(o.proeven())
    v.bekijk.click()
    pomp(lambda: len(o.proeven()) > voor and v.stand != "bekijken")


def doos(v):
    pomp(lambda: v.bevestig_box is not None and v.bevestig_box.isVisible())
    return v.bevestig_box


def knop(box, tekst):
    return next(b for b in box.buttons() if b.text() == tekst)


def druk(widget, toets=Qt.Key.Key_Return, herhaling=False):
    from qgis.PyQt.QtGui import QKeyEvent

    for soort in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
        QCoreApplication.sendEvent(widget, QKeyEvent(soort, toets, Qt.KeyboardModifier.NoModifier, "", herhaling))


def klaar_met_opslaan(o):
    pomp(lambda: o.tab.gebied_stand != "schrijven" and not o.tab.bezig)


# -- de knop ------------------------------------------------------------------------------------------------------


def test_de_knop_opent_het_venster_bij_een_project_dat_je_mag_wijzigen():
    o = Opzet()
    o.kies(0)
    assert o.tab.gebied_aanpassen.text() == projects_tab.GEBIED_AANPASSEN
    assert o.tab.gebied_aanpassen.isEnabled() and o.tab.gebied_aanpassen.toolTip() == projects_tab.GEBIED_TIP
    v = o.open()
    assert v.windowTitle() == "Gebied aanpassen: Alpha"
    assert o.urls == []  # niet meer naar motomo.nl
    assert not o.tab.gebied_aanpassen.isEnabled()  # hoogstens één venster
    v.reject()
    pomp(lambda: o.tab.gebied_venster is None)
    assert o.tab.gebied_aanpassen.isEnabled() and o.tab.gebied_stand == "rust"


def test_zonder_wijzigen_staat_de_knop_uit_met_de_reden():
    o = Opzet([project(level="zien")])
    o.kies(0)
    assert not o.tab.gebied_aanpassen.isEnabled()
    assert o.tab.gebied_aanpassen.toolTip() == projects_tab.NIET_WIJZIGEN_TIP


def test_het_werkgebied_en_een_plugin_zonder_schrijfrecht_houden_de_link():
    o = Opzet([project(work_area=True)])
    o.kies(0)
    assert o.tab.gebied_aanpassen.text() == projects_tab.GEBIED_OP_WEB
    assert o.tab.gebied_aanpassen.toolTip() == projects_tab.WERKGEBIED_TIP
    o.tab.gebied_aanpassen.click()
    assert o.urls == [f"https://motomo.example/mijn-data/projecten/{A}"] and o.tab.gebied_venster is None
    o2 = Opzet(schrijfrecht=False)
    o2.kies(0)
    assert o2.tab.gebied_aanpassen.text() == projects_tab.GEBIED_OP_WEB
    o2.tab.gebied_aanpassen.click()
    assert o2.tab.gebied_venster is None and len(o2.urls) == 1


# -- het huidige gebied -------------------------------------------------------------------------------------------


def test_een_gebied_uit_de_lijst_staat_in_woorden_en_in_de_lijst():
    o = Opzet()
    v = o.open()
    assert v.nu.text() == "Nu: 2 gebieden: Utrecht (gemeente, Utrecht) en Zeist (gemeente, Utrecht)"
    assert v.nu.textFormat() == Qt.TextFormat.PlainText
    assert v.nu_uitleg.text() == ga.LIJST_INGEVULD
    assert v.keuze.gekozen_index() == LIJST
    assert gekozen_teksten(zoeker(v)) == ["Utrecht (gemeente, Utrecht)", "Zeist (gemeente, Utrecht)"]
    assert not v.opslaan.isEnabled() and v.gevolgen.text() == ga.BEKIJK_EERST
    assert o.proeven() == []  # niets uit zichzelf


def test_ongewijzigd_terugsturen_verandert_niets_en_opslaan_blijft_uit():
    o = Opzet()
    v = o.open()
    v.bekijk.click()
    QCoreApplication.processEvents()
    assert v.gevolgen.text() == ga.GEEN_VERANDERING
    assert not v.opslaan.isEnabled() and v.vastgelegd is None
    v.opslaan.click()
    wacht(0.2)
    assert o.proeven() == [] and o.patches() == []  # zonder nieuwe keuze gaat er niets weg


def test_een_eigen_vorm_staat_in_woorden_zonder_keuze_en_zonder_verzoek():
    vorm = {"key": "k", "areaKm2": 12.34, "fixedAt": "2026-12-01T10:00:00Z"}
    o = Opzet([project(area={"kind": "shape"}, shape=vorm)])
    v = o.open()
    assert v.nu.text() == "Nu: een eigen vorm (ongeveer 12,3 km²)"
    assert v.nu_uitleg.text() == ga.KIES_NIEUW
    assert v.keuze.gekozen_index() is None
    assert v.keuze.samenvatting.text().startswith("Gebied: nog niet gekozen")
    v.bekijk.click()
    wacht(0.2)
    assert v.melding.text() == venster_mod.KIES_EERST and o.proeven() == [] and not v.opslaan.isEnabled()


def test_een_gebied_dat_de_plugin_niet_precies_kan_overnemen_vult_niets_in():
    raar = {**UTRECHT, "geometrie": "x"}
    o = Opzet([project(area={"kind": "areas", "areas": [raar, ZEIST]})])
    v = o.open()
    assert v.nu.text() == "Nu: 2 gebieden, die de plugin niet allemaal kan lezen"
    assert v.nu_uitleg.text() == ga.NIET_GETROUW
    assert v.keuze.gekozen_index() is None and gekozen_teksten(zoeker(v)) == []


def test_meer_dan_500_gebieden_staan_er_allemaal_en_kleiner_maken_kan():
    refs = [{"type": "buurt", "ref": f"BU{i:08d}", "label": f"Buurt {i}"} for i in range(612)]
    o = Opzet([project(area={"kind": "areas", "areas": refs})])
    o.dienst.gebieden = list(refs)
    v = o.open()
    assert zoeker(v).gekozen_lijst.count() == 612 and v.bronnen[LIJST].bruikbaar()
    verwijder(v, 0)
    bekeken(o, v)
    assert v.stand == "klaar"
    lichaam = json.loads(o.dienst.proef_lichamen[-1])
    assert len(lichaam["area"]["areas"]) == 611
    assert lichaam["area"]["areas"][0] == refs[1]


# -- de proefstand ------------------------------------------------------------------------------------------------


def test_de_proefstand_leest_buiten_de_hoofdthread_en_vraagt_nooit_om_schrijven():
    o = Opzet(scopes=LEESSCOPES)  # zonder catalog:write
    v = o.open()
    verwijder(v, 1)
    bekeken(o, v)
    assert v.stand == "klaar"
    assert o.dienst.browser_urls == []  # geen toestemmingsflow
    assert [d for m, d in o.dienst.draden if m == "POST"][-1] is not threading.main_thread()


def test_verkleinen_toont_de_entiteit_en_een_duidelijke_waarschuwing():
    o = Opzet()
    v = o.open()
    verwijder(v, 1)  # Zeist eruit
    bekeken(o, v)
    assert v.stand == "klaar" and v.opslaan.isEnabled()
    assert "• Pand (pand): er kan data verdwijnen" in v.gevolgen.text()
    assert ga.PAST in v.gevolgen.text()
    assert not v.waarschuwing.isHidden()
    assert v.waarschuwing.text().startswith(
        "Je haalt deze gebieden weg: Zeist (gemeente, Utrecht).\n\n"
        "Let op: van Pand (pand) kan data uit de database van je organisatie"
    )
    assert ga.JAARGANG not in v.waarschuwing.text()
    assert v.gevolgen.textFormat() == v.waarschuwing.textFormat() == Qt.TextFormat.PlainText


def voeg_toe(v, naam="Amsterdam"):
    z = zoeker(v)
    z.veld.setText(naam)
    pomp(lambda: z.treffers.count() == 1 and not z.bezig)
    z.treffers.item(0).setCheckState(Qt.CheckState.Checked)


def test_verdwijnt_er_niets_dan_geen_waarschuwing():
    o = Opzet()
    v = o.open()
    voeg_toe(v)
    bekeken(o, v)
    assert v.waarschuwing.isHidden() and "Let op" not in v.gevolgen.text()
    assert ga.NIETS_WEG in v.gevolgen.text()


def test_weghalen_zonder_verlies_volgens_motomo_staat_er_toch_en_vraagt_bevestiging():
    # Project B houdt Utrecht en Zeist voor pand: volgens motomo verdwijnt er niets, maar Zeist gaat uit het project.
    o = Opzet([project(), project(B, "Beta", level="zien")])
    o.dienst.projecten[1]["entities"] = ["pand"]
    v = o.open()
    verwijder(v, 1)
    bekeken(o, v)
    assert v.waarschuwing.text() == "Je haalt deze gebieden weg: Zeist (gemeente, Utrecht)."
    assert ga.NIETS_WEG in v.gevolgen.text()
    v.opslaan.click()
    box = doos(v)
    assert "Je haalt deze gebieden weg: Zeist (gemeente, Utrecht)." in box.text() and ga.NIETS_WEG in box.text()
    knop(box, "Annuleren").click()
    pomp(lambda: v.bevestig_box is None)
    assert o.patches() == []


def test_een_niet_getrouw_overgenomen_gebied_vervangen_staat_er_onontkoombaar():
    raar = {**UTRECHT, "geometrie": "x"}
    o = Opzet([project(area={"kind": "areas", "areas": [raar, ZEIST]})])
    v = o.open()
    v.keuze.kies_bron(LIJST)
    voeg_toe(v)
    bekeken(o, v)
    assert v.waarschuwing.text().startswith(
        "Je vervangt het hele huidige gebied (2 gebieden, die de plugin niet allemaal kan lezen) door "
    )
    v.opslaan.click()
    assert "Je vervangt het hele huidige gebied" in doos(v).text()


def test_een_nieuwe_jaargang_toont_de_proefstand_als_verlies_ook_bij_alleen_toevoegen():
    """motomoio/core#4443: wie een vlak toevoegt, krijgt elk vlak op de nieuwste jaargang; de proefstand zegt dan
    "kan verdwijnen", en het venster legt uit waarom."""
    buurt = {"type": "buurt", "ref": "BU03440000", "label": "Binnenstad", "context": "Utrecht", "vintage": "2023"}
    o = Opzet([project(area={"kind": "areas", "areas": [buurt]})])
    o.dienst.gebieden = [{k: v for k, v in buurt.items() if k != "vintage"}, AMSTERDAM]
    o.dienst.jaargangen = {("buurt", "BU03440000"): "2025"}
    v = o.open()
    z = zoeker(v)
    z.veld.setText("Amsterdam")
    pomp(lambda: z.treffers.count() == 1)
    z.treffers.item(0).setCheckState(Qt.CheckState.Checked)
    bekeken(o, v)
    lichaam = json.loads(o.dienst.proef_lichamen[-1])
    assert lichaam["area"]["areas"][0] == buurt  # de jaargang gaat mee terug zoals de dienst hem gaf
    assert "er kan data verdwijnen" in v.gevolgen.text()
    assert v.waarschuwing.text().endswith(ga.JAARGANG)


def test_past_het_niet_dan_geen_opslaan_en_de_knop_naar_het_abonnement():
    o = Opzet()
    o.dienst.vol = True
    v = o.open()
    verwijder(v, 1)
    bekeken(o, v)
    assert not v.opslaan.isEnabled() and not v.abonnement.isHidden()
    assert "Dit past niet in de database van je abonnement." in v.gevolgen.text()
    v.abonnement.click()
    assert o.urls == ["https://motomo.example/abonnement"]


@pytest.mark.parametrize(
    ("antwoord", "deel"),
    [
        (_json(500, {"statusCode": 500, "message": "Internal server error"}), ga.PROEF_STORING),
        (_json(429, {"statusCode": 429, "message": "Too Many Requests"}), ga.PROEF_TE_VEEL),
        (_json(200, {"changed": True, "fits": True, "refusal": None, "loses": False}), ga.PROEF_ONBRUIKBAAR),
        (
            _json(200, {"changed": True, "fits": True, "refusal": None, "loses": False, "entities": [], "rows": 1}),
            ga.PROEF_ONBRUIKBAAR,
        ),
        (ApiError(0, None, "Geen verbinding met motomo."), ga.PROEF_GEEN_VERBINDING),
    ],
)
def test_een_mislukte_proefstand_laat_opslaan_uit(antwoord, deel):
    o = Opzet()
    v = o.open()
    verwijder(v, 1)
    o.dienst.proef_antwoord = antwoord
    bekeken(o, v)
    assert v.stand == "kiezen" and not v.opslaan.isEnabled() and v.vastgelegd is None
    assert v.gevolgen.text() == f"{deel} {ga.ZONDER_PROEFSTAND}"
    v.opslaan.click()
    wacht(0.2)
    assert o.patches() == []


def test_een_late_proefstand_van_een_oude_keuze_telt_niet():
    o = Opzet()
    v = o.open()
    verwijder(v, 1)
    o.dienst.proef_vertraging_s = 0.5
    v.bekijk.click()
    pomp(lambda: v.stand == "bekijken")
    verwijder(v, 0)  # de keuze verandert terwijl de proefstand loopt
    assert v.stand == "kiezen"
    pomp(lambda: len(o.proeven()) == 1)
    wacht(0.3)
    assert v.stand == "kiezen" and not v.opslaan.isEnabled() and v.gevolgen.text() == ga.BEKIJK_EERST


# -- vervallen na een verandering -----------------------------------------------------------------------------------


def test_een_ander_kaartbeeld_na_de_proefstand_zet_opslaan_uit():
    o = Opzet()
    v = o.open()
    v.keuze.kies_bron(KAART)
    bekeken(o, v)
    assert v.stand == "klaar" and v.opslaan.isEnabled()
    o.kaart.zoom(QgsRectangle(150000, 460000, 152000, 461500))
    assert not v.opslaan.isEnabled() and v.vastgelegd is None and v.gevolgen.text() == ga.BEKIJK_EERST
    v.opslaan.click()
    wacht(0.2)
    assert o.patches() == []


def test_een_andere_selectie_of_bron_na_de_proefstand_zet_opslaan_uit():
    o = Opzet()
    lg = laag([vierkant(150000, 460000), vierkant(152000, 460000)])
    v = o.open()
    v.keuze.kies_bron(SELECTIE)
    v.bronnen[SELECTIE].kies_laag(lg)
    bekeken(o, v)
    assert v.stand == "klaar"
    lg.selectByIds([lg.allFeatureIds()[0]])
    assert not v.opslaan.isEnabled() and v.vastgelegd is None
    bekeken(o, v)
    assert v.stand == "klaar"
    v.keuze.kies_bron(LIJST)
    assert not v.opslaan.isEnabled() and v.vastgelegd is None


def test_verandert_het_gebied_zonder_signaal_dan_slaat_opslaan_niet_op():
    o = Opzet()
    v = o.open()
    v.keuze.kies_bron(KAART)
    bekeken(o, v)
    o.kaart.instellingen.setExtent(QgsRectangle(150000, 460000, 151000, 461000))  # zonder extentsChanged
    v.opslaan.click()
    wacht(0.2)
    assert o.patches() == [] and v.melding.text() == venster_mod.VERANDERD_NA_PROEF and not v.opslaan.isEnabled()


# -- opslaan ------------------------------------------------------------------------------------------------------


def test_verkleinen_vraagt_bevestiging_annuleren_verstuurt_niets():
    o = Opzet()
    v = o.open()
    verwijder(v, 1)
    bekeken(o, v)
    v.opslaan.click()
    box = doos(v)
    assert box.textFormat() == Qt.TextFormat.PlainText
    assert "• Pand (pand)" in box.text() and "ook voor je collega's" in box.text()
    assert "uit de database van je organisatie" in box.text()
    assert box.defaultButton() is knop(box, "Annuleren") and box.escapeButton() is knop(box, "Annuleren")
    knop(box, "Annuleren").click()
    pomp(lambda: v.bevestig_box is None)
    wacht(0.2)
    assert o.patches() == [] and v.stand == "klaar" and v.opslaan.isEnabled()


def test_bevestigen_slaat_precies_het_voorvertoonde_lichaam_op_en_ververst():
    o = Opzet()
    v = o.open()
    verwijder(v, 1)
    bekeken(o, v)
    voorvertoond = o.dienst.proef_lichamen[-1]
    v.opslaan.click()
    box = doos(v)
    voor = o.laden()
    knop(box, venster_mod.TOCH_OPSLAAN).click()
    klaar_met_opslaan(o)
    pomp(lambda: o.laden() > voor and not o.tab.bezig)
    # De controle vlak voor het opslaan krijgt precies de bytes van de proefstand; het opslaan die bytes voor het
    # gebied, met de stand die de gebruiker zag en het verlies dat hij bevestigde (motomoio/core#4698).
    assert o.dienst.proef_lichamen[-1] == voorvertoond
    assert o.dienst.patch_lichamen == [ga.opslaan_lichaam(voorvertoond, VERSIE, ("pand",))]
    assert json.loads(voorvertoond) == {"area": {"kind": "areas", "areas": [UTRECHT]}}
    assert o.successen == [
        "Het gebied van Alpha is nu Utrecht (gemeente, Utrecht). Hoe ver de levering is, zie je in Mijn projecten."
    ]
    assert o.tab.gebied_venster is None and (sip.isdeleted(v) or not v.isVisible())
    assert o.dienst.projecten[0]["area"]["areas"] == [UTRECHT]


def test_verdwijnt_er_niets_dan_slaat_opslaan_op_zonder_bevestiging():
    o = Opzet()
    v = o.open()
    voeg_toe(v)
    bekeken(o, v)
    v.opslaan.click()
    assert v.bevestig_box is None
    klaar_met_opslaan(o)
    assert len(o.dienst.patch_lichamen) == 1 and o.successen
    assert o.volgorde()[-3:] == ["GET", "POST", "PATCH"]  # vers ophalen, proefstand, dan pas opslaan


def test_verandert_de_stand_tussen_proefstand_en_opslaan_dan_slaat_de_plugin_niet_op():
    """Een collega haalt pand uit project B: nu zou er wel data verdwijnen. De dienst toetst dat bij het opslaan niet;
    de controle vlak ervoor wel, en de proefstand vervalt."""
    o = Opzet([project(), project(B, "Beta", level="zien")])
    o.dienst.projecten[1]["entities"] = ["pand"]
    v = o.open()
    verwijder(v, 1)
    bekeken(o, v)
    assert "Let op" not in v.waarschuwing.text()  # er verdwijnt niets volgens de getoonde proefstand
    o.dienst.projecten[1]["entities"] = []
    v.opslaan.click()
    knop(doos(v), venster_mod.TOCH_OPSLAAN).click()
    klaar_met_opslaan(o)
    assert o.dienst.patch_lichamen == []
    assert v.isVisible() and v.stand == "kiezen" and not v.opslaan.isEnabled()
    assert v.melding.text() == ga.VERANDERD and o.successen == []


def test_zonder_verlies_gaat_een_lege_lijst_mee_als_bevestiging():
    o = Opzet()
    v = o.open()
    voeg_toe(v)
    bekeken(o, v)
    v.opslaan.click()
    klaar_met_opslaan(o)
    [verstuurd] = o.dienst.patch_lichamen
    assert json.loads(verstuurd)["confirmedLoss"] == [] and json.loads(verstuurd)["expectedUpdatedAt"] == VERSIE


def test_wijzigt_een_collega_het_project_vlak_voor_het_schrijven_dan_bouwt_het_venster_opnieuw_op():
    """motomoio/core#4698: de controle van de plugin slaagde; de wijziging van de collega valt erna. De dienst weigert
    met 409 `PROJECT_CHANGED` en de plugin schrijft er niet overheen."""
    o = Opzet()
    v = o.open()
    verwijder(v, 1)
    bekeken(o, v)
    nu = {"kind": "areas", "areas": [UTRECHT, ZEIST]}
    o.dienst.bij_patch = lambda: o.dienst.wijzig_gebied(A, nu)
    v.opslaan.click()
    knop(doos(v), venster_mod.TOCH_OPSLAAN).click()
    klaar_met_opslaan(o)
    pomp(lambda: o.tab.gebied_venster is not None and o.tab.gebied_venster is not v)
    nieuw = o.tab.gebied_venster
    assert nieuw.melding.text() == ga.ANDER_GEWIJZIGD and not nieuw.opslaan.isEnabled()
    assert "Zeist" in nieuw.nu.text()  # het gebied van de collega, niet dat van de gebruiker
    assert o.successen == [] and o.dienst.patch_lichamen == [] and o.dienst.projecten[0]["area"] == nu


def test_verliest_er_vlak_voor_het_schrijven_meer_dan_bevestigd_dan_eerst_opnieuw_bekijken_en_bevestigen():
    """motomoio/core#4698: de gebruiker zag dat er niets verdwijnt (project B houdt het gebied voor pand). Na de
    controle haalt een collega pand uit B: de dienst weigert met 409 `AREA_LOSES_DATA`. De plugin herhaalt niet met de
    lijst van de dienst; de gebruiker bekijkt de gevolgen opnieuw en bevestigt het verlies zelf."""
    o = Opzet([project(), project(B, "Beta", level="zien")])
    o.dienst.projecten[1]["entities"] = ["pand"]
    v = o.open()
    verwijder(v, 1)
    bekeken(o, v)
    assert "Let op" not in v.waarschuwing.text()
    o.dienst.bij_patch = lambda: o.dienst.projecten[1].update(entities=[])
    v.opslaan.click()
    knop(doos(v), venster_mod.TOCH_OPSLAAN).click()
    klaar_met_opslaan(o)
    assert o.dienst.patch_lichamen == [] and o.successen == []
    assert v.isVisible() and v.stand == "kiezen" and not v.opslaan.isEnabled()
    assert v.melding.text() == ga.VERANDERD
    bekeken(o, v)
    assert "Let op" in v.waarschuwing.text() and "Pand (pand)" in v.waarschuwing.text()
    v.opslaan.click()
    box = doos(v)
    assert "• Pand (pand)" in box.text()
    knop(box, venster_mod.TOCH_OPSLAAN).click()
    klaar_met_opslaan(o)
    pomp(lambda: bool(o.successen))
    [verstuurd] = o.dienst.patch_lichamen
    assert json.loads(verstuurd)["confirmedLoss"] == ["pand"]


def test_area_changed_bouwt_het_venster_opnieuw_op():
    o = Opzet()
    o.dienst.gebied_veranderd = True
    v = o.open()
    verwijder(v, 1)
    bekeken(o, v)
    v.opslaan.click()
    knop(doos(v), venster_mod.TOCH_OPSLAAN).click()
    klaar_met_opslaan(o)
    pomp(lambda: o.tab.gebied_venster is not None and o.tab.gebied_venster is not v)
    nieuw = o.tab.gebied_venster
    assert nieuw.melding.text() == ga.ANDER_GEWIJZIGD and not nieuw.opslaan.isEnabled()
    assert o.successen == [] and o.dienst.patch_lichamen == []


# -- K1: het huidige gebied is vers -----------------------------------------------------------------------------------


def test_het_venster_toont_het_gebied_van_nu_niet_dat_van_de_oude_lijst():
    o = Opzet()
    o.dienst.wijzig_gebied(A, {"kind": "areas", "areas": [UTRECHT, ZEIST, AMSTERDAM]})  # na het laden van de lijst
    v = o.open()
    assert gekozen_teksten(zoeker(v)) == [
        "Utrecht (gemeente, Utrecht)",
        "Zeist (gemeente, Utrecht)",
        "Amsterdam (gemeente, Noord-Holland)",
    ]
    assert v.nu.text().startswith("Nu: 3 gebieden")
    # Alleen Bekijk gevolgen en Opslaan, zonder keuze: niets gaat weg, ook niet de wijziging van de collega.
    v.bekijk.click()
    QCoreApplication.processEvents()
    assert not v.opslaan.isEnabled() and o.proeven() == []


def test_wijzigt_een_collega_het_gebied_na_het_openen_dan_geen_patch_en_een_nieuw_venster():
    o = Opzet()
    v = o.open()
    voeg_toe(v)
    bekeken(o, v)
    o.dienst.wijzig_gebied(A, {"kind": "areas", "areas": [UTRECHT, ZEIST, {**AMSTERDAM, "label": "Mokum"}]})
    gets = len(o.project_gets())
    v.opslaan.click()
    klaar_met_opslaan(o)
    pomp(lambda: o.tab.gebied_venster is not None and o.tab.gebied_venster is not v)
    wacht(0.2)
    # Alleen de GET van de controle: het nieuwe venster komt uit dat verse project, zonder nog een GET.
    assert len(o.project_gets()) == gets + 1
    assert o.dienst.patch_lichamen == [] and o.successen == []
    nieuw = o.tab.gebied_venster
    assert nieuw.melding.text() == ga.ANDER_GEWIJZIGD
    assert "Mokum (gemeente, Noord-Holland)" in gekozen_teksten(zoeker(nieuw))
    assert not nieuw.opslaan.isEnabled() and nieuw.vastgelegd is None


def test_mislukt_het_ophalen_dan_geen_venster_en_een_melding():
    o = Opzet()
    o.kies(0)
    voor = len(o.meldingen)
    o.dienst.projecten.clear()  # de dienst kent het project niet meer: 404
    o.tab.gebied_aanpassen.click()
    pomp(lambda: len(o.meldingen) > voor)
    assert o.tab.gebied_venster is None and o.tab.gebied_stand == "rust"
    assert o.meldingen[-1].startswith("Het huidige gebied van dit project ophalen lukt nu niet:")


def test_dock_dicht_tijdens_het_ophalen_opent_geen_venster():
    o = Opzet()
    o.dienst.project_vertraging_s = 0.4
    o.kies(0)
    o.tab.gebied_aanpassen.click()
    assert o.tab.gebied_stand == "openen" and not o.tab.gebied_aanpassen.isEnabled()
    o.tab.annuleer()
    wacht(0.7)
    assert o.tab.gebied_venster is None and o.tab.gebied_stand == "rust"


def test_dock_dicht_tijdens_het_opslaan_stuurt_geen_patch():
    o = Opzet()
    v = o.open()
    voeg_toe(v)
    bekeken(o, v)
    o.dienst.proef_vertraging_s = 0.5  # de controle vlak voor het opslaan loopt nog
    voor = len([m for m, _d in o.dienst.draden if m == "POST"])
    v.opslaan.click()
    # De tweede proefstand is vertrokken (de nepdienst wacht nog met antwoorden): nu gaat het dock dicht.
    pomp(lambda: len([m for m, _d in o.dienst.draden if m == "POST"]) > voor)
    o.tab.annuleer()
    wacht(1.0)
    assert o.patches() == [] and o.tab.gebied_venster is None


# -- B4: de toestemming -----------------------------------------------------------------------------------------------


def test_na_toestemming_eerst_de_verse_controle_en_de_proefstand_dan_pas_het_opslaan():
    o = Opzet(scopes=LEESSCOPES)
    v = o.open()
    verwijder(v, 1)
    bekeken(o, v)
    voorvertoond = o.dienst.proef_lichamen[-1]
    voor = len(o.volgorde())
    v.opslaan.click()
    knop(doos(v), venster_mod.TOCH_OPSLAAN).click()
    vraag = o.tab._schrijven._vraag
    pomp(lambda: vraag.venster is not None)
    knop(vraag.venster, "Doorgaan").click()
    pomp(lambda: o.tab.gebied_stand == "rust" and o.successen, seconden=20)
    na = o.volgorde()[voor:]
    assert na[-3:] == ["GET", "POST", "PATCH"] and na.count("PATCH") == 1
    assert o.dienst.proef_lichamen[-1] == voorvertoond
    assert o.dienst.patch_lichamen == [ga.opslaan_lichaam(voorvertoond, VERSIE, ("pand",))]


def test_een_wijziging_tijdens_de_toestemming_houdt_het_opslaan_tegen():
    o = Opzet(scopes=LEESSCOPES)
    v = o.open()
    verwijder(v, 1)
    bekeken(o, v)
    o.dienst.tijdens_browser = lambda _url: o.dienst.wijzig_gebied(A, {"kind": "areas", "areas": [UTRECHT, AMSTERDAM]})
    v.opslaan.click()
    knop(doos(v), venster_mod.TOCH_OPSLAAN).click()
    vraag = o.tab._schrijven._vraag
    pomp(lambda: vraag.venster is not None)
    knop(vraag.venster, "Doorgaan").click()
    pomp(lambda: o.tab.gebied_venster is not None and o.tab.gebied_venster is not v, seconden=20)
    assert o.dienst.patch_lichamen == [] and o.successen == []
    assert o.tab.gebied_venster.melding.text() == ga.ANDER_GEWIJZIGD


def test_een_weigering_met_code_toont_de_tekst_van_de_dienst_en_het_venster_blijft():
    o = Opzet()
    v = o.open()
    verwijder(v, 1)
    bekeken(o, v)
    body = {"statusCode": 402, "error": "Payment Required", "code": "DATABASE_FULL", "message": "Je database is vol."}
    o.dienst.patch_antwoord = _json(402, body)
    v.opslaan.click()
    knop(doos(v), venster_mod.TOCH_OPSLAAN).click()
    klaar_met_opslaan(o)
    assert v.isVisible() and v.melding.text() == "Je database is vol. Er is niets gewijzigd."
    assert not v.abonnement.isHidden() and not v.opslaan.isEnabled() and o.successen == []


def test_een_weigering_zonder_code_krijgt_een_eigen_zin():
    o = Opzet()
    v = o.open()
    verwijder(v, 1)
    bekeken(o, v)
    o.dienst.patch_antwoord = _json(403, {"statusCode": 403, "message": "Forbidden", "error": "Forbidden"})
    v.opslaan.click()
    knop(doos(v), venster_mod.TOCH_OPSLAAN).click()
    klaar_met_opslaan(o)
    assert v.melding.text() == ga.EIGEN_ZIN[403] + " Er is niets gewijzigd."


@pytest.mark.parametrize(
    "antwoord",
    [
        _json(500, {"statusCode": 500, "message": "Internal server error"}),
        _json(200, {"ok": True}),
        ApiError(0, None, "Geen verbinding met motomo."),
    ],
)
def test_een_onzeker_antwoord_is_geen_succes_sluit_het_venster_en_ververst(antwoord):
    o = Opzet()
    v = o.open()
    verwijder(v, 1)
    bekeken(o, v)
    o.dienst.patch_antwoord = antwoord
    voor = o.laden()
    v.opslaan.click()
    knop(doos(v), venster_mod.TOCH_OPSLAAN).click()
    klaar_met_opslaan(o)
    pomp(lambda: o.laden() > voor)
    assert o.successen == [] and o.meldingen == [ga.ONZEKER]
    assert o.tab.gebied_venster is None
    assert len([u for u in o.patches()]) == 1  # niet stil opnieuw


def test_toestemming_annuleren_verstuurt_niets():
    o = Opzet(scopes=LEESSCOPES)
    v = o.open()
    verwijder(v, 1)
    bekeken(o, v)
    v.opslaan.click()
    knop(doos(v), venster_mod.TOCH_OPSLAAN).click()
    vraag = o.tab._schrijven._vraag
    pomp(lambda: vraag.venster is not None)
    knop(vraag.venster, "Annuleren").click()
    klaar_met_opslaan(o)
    assert o.patches() == [] and v.isVisible() and v.melding.text() == GEANNULEERD


def test_uitloggen_sluit_het_venster_en_de_bevestiging_en_verstuurt_niets():
    o = Opzet()
    v = o.open()
    verwijder(v, 1)
    bekeken(o, v)
    v.opslaan.click()
    box = doos(v)
    o.ingelogd = False
    o.tab.sessie_bijgewerkt()
    QCoreApplication.processEvents()
    assert o.tab.gebied_venster is None and (sip.isdeleted(v) or not v.isVisible())
    assert sip.isdeleted(box) or not box.isVisible()
    wacht(0.3)
    assert o.patches() == []


def test_dock_dicht_tijdens_de_proefstand_sluit_het_venster_en_het_antwoord_telt_niet():
    o = Opzet()
    v = o.open()
    verwijder(v, 1)
    o.dienst.proef_vertraging_s = 0.4
    v.bekijk.click()
    o.tab.annuleer()
    assert o.tab.gebied_venster is None
    wacht(0.7)
    assert o.patches() == [] and o.tab.gebied_stand == "rust"


def test_een_fout_in_een_terugroep_laat_niets_hangen(monkeypatch):
    o = Opzet()
    v = o.open()
    verwijder(v, 1)
    monkeypatch.setattr(ga, "gevolgen", lambda *a: 1 / 0)
    bekeken(o, v)
    assert v.stand == "kiezen" and not v.opslaan.isEnabled() and v.bekijk.isEnabled()
    assert v.melding.text() == ga.MISLUKT_IN_PLUGIN


def test_een_fout_vlak_voor_start_laat_het_venster_niet_op_bezig_hangen(monkeypatch):
    o = Opzet()
    v = o.open()
    verwijder(v, 1)
    bekeken(o, v)

    def kapot(*_a, **_k):
        raise RuntimeError("stuk")

    monkeypatch.setattr(o.tab._schrijven, "start", kapot)
    v.opslaan.click()
    knop(doos(v), venster_mod.TOCH_OPSLAAN).click()
    pomp(lambda: v.stand != "bezig")
    assert v.isVisible() and v.melding.text() == ga.MISLUKT_IN_PLUGIN and o.tab.gebied_stand == "invullen"
    assert o.patches() == []


# -- de zoeker in dit venster -----------------------------------------------------------------------------------------


def test_de_zoeker_zoekt_in_dit_venster_en_niet_meer_na_sluiten():
    o = Opzet()
    v = o.open()
    z = zoeker(v)
    z.veld.setText("Amster")
    pomp(lambda: "Amster" in o.dienst.zoekopdrachten and not z.bezig)
    assert z.treffers.count() == 1
    z.veld.setText("Zeis")
    v.reject()
    wacht(0.6)
    assert "Zeis" not in o.dienst.zoekopdrachten


# -- toetsenbord en focus ---------------------------------------------------------------------------------------------


def test_geen_knop_is_standaard_of_autodefault():
    o = Opzet()
    v = o.open()
    for b in v.findChildren(QPushButton):
        assert not b.isDefault() and not b.autoDefault(), b.text()


def klaar_venster(o, met_verlies=True):
    v = o.open()
    verwijder(v, 1)
    bekeken(o, v)
    assert v.stand == "klaar" and v.vastgelegd.proefstand.loses is met_verlies
    v.activateWindow()
    return v


def focus_op(v, widget):
    v.activateWindow()
    widget.setFocus()
    pomp(lambda: QApplication.focusWidget() is widget)


@pytest.mark.parametrize("toets", [Qt.Key.Key_Return, Qt.Key.Key_Enter])
def test_enter_op_opslaan_doet_niets(toets):
    o = Opzet()
    v = klaar_venster(o)
    focus_op(v, v.opslaan)
    druk(v.opslaan, toets)
    druk(v.opslaan, toets, herhaling=True)
    wacht(0.2)
    assert v.bevestig_box is None and o.patches() == []


@pytest.mark.parametrize("toets", [Qt.Key.Key_Return, Qt.Key.Key_Enter])
def test_enter_in_de_zoeker_en_op_nevenknoppen_komt_nooit_bij_opslaan(toets):
    o = Opzet()
    v = klaar_venster(o)
    z = zoeker(v)
    rondjes = [b for b in v.keuze.findChildren(QRadioButton)]
    for widget in (z.veld, z.treffers, z.gekozen_lijst, z.soort, z.verwijderen, *rondjes):
        focus_op(v, widget)
        druk(widget, toets)
        druk(widget, toets, herhaling=True)
        druk(QApplication.focusWidget(), toets)  # waar de focus daarna ook is
    wacht(0.2)
    assert v.bevestig_box is None and o.patches() == []
    # Na Bekijk gevolgen met Enter: een nieuwe proefstand, niet opslaan.
    focus_op(v, v.bekijk)
    druk(v.bekijk, toets)
    pomp(lambda: v.stand != "bekijken")
    assert v.bevestig_box is None and o.patches() == []


def test_na_elke_actie_in_de_zoeker_ligt_de_focus_niet_op_opslaan():
    o = Opzet()
    v = klaar_venster(o)
    z = zoeker(v)

    def bewaak(actie, focus=None):
        v.activateWindow()
        (focus or z.verwijderen).setFocus()
        pomp(lambda: QApplication.focusWidget() is not None)
        actie()
        QCoreApplication.processEvents()
        doel = QApplication.focusWidget()
        assert doel is not v.opslaan, "de focus sprong naar Opslaan"
        assert not (isinstance(doel, QPushButton) and doel in (v.annuleren, v.abonnement)), doel

    bewaak(lambda: verwijder(v, 0))
    z.veld.setText("Amster")
    pomp(lambda: "Amster" in o.dienst.zoekopdrachten and not z.bezig)
    bewaak(lambda: z.treffers.item(0).setCheckState(Qt.CheckState.Checked))
    bewaak(lambda: z.soort.setCurrentIndex(z.soort.findData("wijk")))
    bewaak(lambda: v.keuze.kies_bron(KAART), focus=z.veld)


def test_een_veranderde_keuze_terwijl_opslaan_de_focus_heeft_zet_de_focus_niet_op_opslaan():
    o = Opzet()
    v = o.open()
    v.keuze.kies_bron(KAART)
    bekeken(o, v)
    focus_op(v, v.opslaan)
    o.kaart.zoom(QgsRectangle(150000, 460000, 152000, 461500))
    QCoreApplication.processEvents()
    assert not v.opslaan.isEnabled() and QApplication.focusWidget() is not v.opslaan
    druk(QApplication.focusWidget() or v, Qt.Key.Key_Space)
    druk(QApplication.focusWidget() or v)
    wacht(0.2)
    assert o.patches() == [] and v.bevestig_box is None


@pytest.mark.parametrize("toets", [Qt.Key.Key_Return, Qt.Key.Key_Enter])
def test_enter_in_de_bevestiging_bevestigt_nooit(toets):
    o = Opzet()
    v = klaar_venster(o)
    v.opslaan.click()
    box = doos(v)
    box.activateWindow()
    toch = knop(box, venster_mod.TOCH_OPSLAAN)
    assert not toch.autoDefault() and not toch.isDefault()
    annuleren = knop(box, "Annuleren")
    assert box.defaultButton() is annuleren and box.escapeButton() is annuleren
    gekozen = []
    box.buttonClicked.connect(gekozen.append)
    toch.setFocus()
    druk(toch, toets, herhaling=True)  # een vastgehouden Enter
    druk(toch, toets)
    pomp(lambda: v.bevestig_box is None)
    wacht(0.2)
    assert gekozen == [annuleren]  # Return en Enter komen op Annuleren uit
    assert o.patches() == [] and v.stand == "klaar"


def test_de_bevestiging_is_geen_native_venster_waar_qt_dat_kent():
    o = Opzet()
    v = klaar_venster(o)
    v.opslaan.click()
    box = doos(v)
    optie = getattr(getattr(QMessageBox, "Option", None), "DontUseNativeDialog", None)
    if optie is not None:
        assert box.testOption(optie)


def test_spatie_die_opslaan_vasthoudt_komt_in_de_bevestiging_op_annuleren():
    o = Opzet()
    v = klaar_venster(o)
    focus_op(v, v.opslaan)
    druk(v.opslaan, Qt.Key.Key_Space)  # spatie klikt op Opslaan zelf: de bevestiging gaat open
    box = doos(v)
    box.activateWindow()
    pomp(lambda: QApplication.focusWidget() is not None and box.isAncestorOf(QApplication.focusWidget()))
    doel = QApplication.focusWidget()
    assert doel is knop(box, "Annuleren")
    druk(doel, Qt.Key.Key_Space, herhaling=True)  # een vastgehouden spatie doet niets
    wacht(0.2)
    assert v.bevestig_box is box and o.patches() == []
    druk(doel, Qt.Key.Key_Space)  # een nieuwe spatie: Annuleren
    pomp(lambda: v.bevestig_box is None)
    wacht(0.2)
    assert o.patches() == []


def test_mislukt_het_ophalen_na_area_changed_dan_hoort_de_gebruiker_dat_er_niets_is_opgeslagen():
    o = Opzet()
    o.dienst.gebied_veranderd = True
    v = o.open()
    verwijder(v, 1)
    bekeken(o, v)
    # Na de geweigerde PATCH lukt het ophalen van het project niet meer.
    o.dienst.bij_patch = lambda: setattr(o.dienst, "project_antwoord", _json(500, {"statusCode": 500}))
    voor = len(o.meldingen)
    v.opslaan.click()
    knop(doos(v), venster_mod.TOCH_OPSLAAN).click()
    klaar_met_opslaan(o)
    pomp(lambda: len(o.meldingen) > voor and o.tab.gebied_stand == "rust")
    assert o.tab.gebied_venster is None
    assert o.meldingen[-1].startswith(
        "Er is niets opgeslagen. Het huidige gebied van dit project ophalen lukt nu niet: motomo heeft nu een storing."
    )
    assert "gevolgen" not in o.meldingen[-1]
