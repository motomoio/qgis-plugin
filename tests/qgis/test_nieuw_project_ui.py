# SPDX-License-Identifier: GPL-2.0-or-later
"""Mijn projecten: "Nieuw project…" (#4426), met als gebied het kaartbeeld of de geselecteerde vlakken van een laag,
tegen een nagebootste dienst die zich gedraagt zoals de code van motomo (tests/unit/nepdienst.py): de echte
OAuthSession, het echte Schrijfrecht en de echte SchrijfActie.

Bij Aanmaken legt het venster naam, omschrijving en gebied vast, rekent de vorm om naar WGS84 en toetst hem; dan pas
de POST, buiten de hoofdthread. Daarna ververst Mijn projecten en staat het nieuwe project gekozen."""

from __future__ import annotations

import json
import threading
import time
from urllib.parse import unquote

import pytest
from nepdienst import LEESSCOPES, NepDienst
from qgis.core import QgsCoordinateReferenceSystem as Crs
from qgis.core import QgsFeature, QgsGeometry, QgsMapSettings, QgsProject, QgsRectangle, QgsVectorLayer
from qgis.PyQt import sip
from qgis.PyQt.QtCore import QCoreApplication, QEvent, QObject, QSize, Qt, pyqtSignal
from qgis.PyQt.QtWidgets import QWidget

from motomo import config
from motomo.api.client import ApiClient
from motomo.api.errors import ApiError
from motomo.api.transport import Response
from motomo.auth.oauth import OAuthSession
from motomo.auth.schrijfrecht import Schrijfrecht
from motomo.core import nieuw_project as np
from motomo.core import vorm_uit_qgis
from motomo.ui import nieuw_project_venster as venster_mod
from motomo.ui import projects_tab
from motomo.ui.projects_tab import ProjectsTab
from motomo.ui.schrijven import GEANNULEERD

A = "6f1c1d6a-0000-4000-8000-00000000000a"
SCHRIJFSCOPES = LEESSCOPES + " catalog:write"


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


class DraadDienst(NepDienst):
    """Onthoudt op welke thread elke aanroep binnenkwam; `stil_na_verzenden`: de POST komt aan (het project wordt
    gemaakt), maar er komt geen antwoord terug."""

    def __init__(self):
        super().__init__()
        self.draden: list[tuple[str, threading.Thread]] = []
        self.stil_na_verzenden = False

    def request(self, method, url, headers, body, timeout_s=30):
        self.draden.append((method, threading.current_thread()))
        antwoord = super().request(method, url, headers, body, timeout_s)
        if method == "POST" and url.endswith("/org-catalog/projects") and self.stil_na_verzenden:
            raise ApiError(0, None, "Geen verbinding met motomo.")
        return antwoord


class Kaart(QObject):
    """Net genoeg van QgsMapCanvas: de instellingen van het kaartbeeld, de actieve laag en de signalen bij zoomen en
    draaien."""

    extentsChanged = pyqtSignal()
    rotationChanged = pyqtSignal(float)

    def __init__(self, extent=None, rotatie=0.0):
        super().__init__()
        extent = extent if extent is not None else QgsRectangle(150000, 460000, 160000, 467500)
        self.instellingen = QgsMapSettings()
        self.instellingen.setDestinationCrs(Crs("EPSG:28992"))
        self.instellingen.setOutputSize(QSize(400, 300))
        self.instellingen.setExtent(extent)
        self.instellingen.setRotation(rotatie)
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


def laag(soort="Polygon", wkts=(), naam="Gemeenten", selecteer=True):
    lg = QgsVectorLayer(f"{soort}?crs=EPSG:28992", naam, "memory")
    features = []
    for wkt in wkts:
        f = QgsFeature(lg.fields())
        f.setGeometry(QgsGeometry.fromWkt(wkt))
        features.append(f)
    lg.dataProvider().addFeatures(features)
    QgsProject.instance().addMapLayer(lg)
    LAGEN.append(lg.id())
    if selecteer:
        lg.selectAll()
    return lg


def vierkant(x, y, zijde=1000):
    return f"POLYGON(({x} {y},{x + zijde} {y},{x + zijde} {y + zijde},{x} {y + zijde},{x} {y}))"


class Opzet:
    def __init__(self, scopes=SCHRIJFSCOPES, schrijfrecht=True, kaart=None, projecten=True):
        OPZETTEN.append(self)
        self.dienst = DraadDienst()
        cid = self.dienst.registreer_bestaand(scopes=SCHRIJFSCOPES)
        rt = self.dienst.geef_refresh_token(cid, scopes)
        self.store = MemoryStore({"client_id": cid, "port": self.dienst.poorten[cid], "refresh_token": rt})
        self.sessie = OAuthSession(self.dienst, self.store, self.dienst)
        self.ingelogd = True
        assert self.sessie.access_token()
        if projecten:
            self.dienst.projecten = [
                {
                    "id": A,
                    "name": "Alpha",
                    "area": {"kind": "areas"},
                    "shape": None,
                    "entities": [],
                    "level": "wijzigen",
                    "workArea": False,
                    "description": None,
                }
            ]
        self.meldingen: list[str] = []
        self.successen: list[str] = []
        self.urls: list[str] = []
        self.kaart = kaart if kaart is not None else Kaart()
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

    def open(self):
        self.tab.nieuw_project.click()
        assert self.tab.nieuw_venster is not None
        return self.tab.nieuw_venster

    def vul_in(self, naam="Nieuw", omschrijving="", bron=0):
        v = self.open()
        v.naam.setText(naam)
        v.omschrijving.setPlainText(omschrijving)
        v.kies_bron(bron)
        return v

    def posts(self):
        return [m for m, u in self.dienst.aanroepen if m == "POST" and u.endswith("/org-catalog/projects")]

    def laden(self):
        return len([u for m, u in self.dienst.aanroepen if m == "GET" and u.endswith("/org-catalog/projects")])

    def namen(self):
        return [self.tab.boom.topLevelItem(i).text(0) for i in range(self.tab.boom.topLevelItemCount())]

    def gekozen(self):
        item = self.tab.boom.currentItem()
        return item.text(0) if item is not None else None


def zichtbaar(widget):
    return not widget.isHidden()


def dicht(venster):
    return sip.isdeleted(venster) or not venster.isVisible()


def klaar(o):
    pomp(lambda: o.tab.nieuw_stand != "schrijven" and not o.tab.bezig)


# -- de knop ------------------------------------------------------------------------------------------------------


def test_de_knop_staat_er_ingelogd_met_schrijfrecht_ook_zonder_projecten():
    o = Opzet(projecten=False)
    assert zichtbaar(o.tab.nieuw_project) and o.tab.nieuw_project.isEnabled()
    assert o.tab.nieuw_project.text() == projects_tab.NIEUW_PROJECT


def test_zonder_schrijfrecht_of_uitgelogd_geen_knop():
    assert not zichtbaar(Opzet(schrijfrecht=False).tab.nieuw_project)
    o = Opzet()
    o.ingelogd = False
    o.tab.sessie_bijgewerkt()
    assert not zichtbaar(o.tab.nieuw_project)


def test_het_venster_heeft_naam_omschrijving_en_de_twee_bronnen():
    o = Opzet()
    v = o.open()
    assert [b.titel for b in v.bronnen] == [venster_mod.KaartbeeldBron.titel, venster_mod.SelectieBron.titel]
    assert v.naam.maxLength() == np.NAAM_MAX
    assert v.isVisible() and not o.tab.nieuw_project.isEnabled()  # één venster tegelijk
    v.reject()
    pomp(lambda: o.tab.nieuw_stand == "rust")
    assert o.tab.nieuw_project.isEnabled() and o.posts() == []


# -- aanmaken -----------------------------------------------------------------------------------------------------


def test_met_het_kaartbeeld_maakt_het_project_buiten_de_hoofdthread_en_toont_het_daarna():
    o = Opzet()
    o.dienst.draden.clear()
    v = o.vul_in("  Wijk Noord  ", "Voor de wijkagent")
    v.aanmaken.click()
    klaar(o)
    assert o.posts() == ["POST"]
    [lichaam] = o.dienst.aangemaakt
    assert lichaam["name"] == "Wijk Noord" and lichaam["description"] == "Voor de wijkagent"
    assert set(lichaam) == {"name", "description", "area"}
    assert lichaam["area"]["kind"] == "shape" and lichaam["area"]["geometry"]["type"] == "Polygon"
    for lon, lat in lichaam["area"]["geometry"]["coordinates"][0]:
        assert 5 < lon < 6 and 52 < lat < 53  # omgerekend van RD naar WGS84
    assert o.meldingen == []
    [tekst] = o.successen
    assert "Wijk Noord" in tekst and vorm_uit_qgis.KAARTBEELD in tekst and "km²" in tekst
    assert o.tab.nieuw_venster is None and dicht(v)
    pomp(lambda: "Wijk Noord" in o.namen())
    assert o.gekozen() == "Wijk Noord"  # het nieuwe project staat gekozen
    assert o.tab.nieuw_project.isEnabled()
    hoofd = threading.main_thread()
    assert [m for m, d in o.dienst.draden if d is hoofd] == []


def test_een_gedraaid_kaartbeeld_gaat_als_het_gedraaide_vlak():
    o = Opzet(kaart=Kaart(rotatie=45))
    o.vul_in().aanmaken.click()
    klaar(o)
    [lichaam] = o.dienst.aangemaakt
    ring = lichaam["area"]["geometry"]["coordinates"][0]
    # Een rechthoek van 45° gedraaid: de meest westelijke hoek ligt niet op de zuidrand.
    west = min(ring)
    zuid = min(ring, key=lambda p: p[1])
    assert west != zuid
    assert vorm_uit_qgis.KAARTBEELD_GEDRAAID in o.successen[0]


def test_met_de_geselecteerde_vlakken_van_een_laag():
    lg = laag(wkts=[vierkant(150000, 460000), vierkant(160000, 470000)])
    o = Opzet()
    v = o.vul_in(bron=1)
    assert v.bronnen[1].laag() is lg  # de laag met een selectie staat al gekozen
    v.aanmaken.click()
    klaar(o)
    [lichaam] = o.dienst.aangemaakt
    assert lichaam["area"]["geometry"]["type"] == "MultiPolygon"
    assert "description" not in lichaam
    assert "2 vlakken uit Gemeenten" in o.successen[0]


def test_het_venster_is_niet_modaal_en_een_selectie_na_het_openen_telt():
    lg = laag(wkts=[vierkant(150000, 460000), vierkant(160000, 470000)], selecteer=False)
    o = Opzet()
    v = o.vul_in(bron=1)
    assert not v.isModal()
    v.bronnen[1].kies_laag(lg)
    lg.selectByIds([2])  # de gebruiker selecteert met het venster open
    v.aanmaken.click()
    klaar(o)
    [lichaam] = o.dienst.aangemaakt
    assert lichaam["area"]["geometry"]["type"] == "Polygon"
    assert "1 vlak uit Gemeenten" in o.successen[0]


def test_de_toestand_bij_de_klik_telt():
    lg = laag(wkts=[vierkant(150000, 460000), vierkant(160000, 470000)])
    o = Opzet()
    o.dienst.maak_vertraging_s = 0.5
    v = o.vul_in("Eerste", bron=1)
    v.aanmaken.click()
    wacht(0.1)
    assert not v.naam.isEnabled() and not v.aanmaken.isEnabled()
    lg.selectByIds([1])
    v.naam.setText("Anders")
    v.aanmaken.click()  # doet niets: het venster is bezig
    o.tab.nieuw_project.click()  # doet niets: er loopt al iets
    klaar(o)
    [lichaam] = o.dienst.aangemaakt
    assert lichaam["name"] == "Eerste" and lichaam["area"]["geometry"]["type"] == "MultiPolygon"
    assert o.posts() == ["POST"]


def test_escape_of_sluiten_terwijl_het_loopt_doet_niets():
    o = Opzet()
    o.dienst.maak_vertraging_s = 0.4
    v = o.vul_in()
    v.aanmaken.click()
    wacht(0.05)
    v.reject()
    v.close()
    assert v.isVisible() and o.tab.nieuw_stand == "schrijven"
    klaar(o)
    assert len(o.successen) == 1


# -- controle vóór het verzoek ------------------------------------------------------------------------------------


def test_zonder_naam_een_melding_in_het_venster_en_geen_verzoek():
    o = Opzet()
    v = o.vul_in("   ")
    v.aanmaken.click()
    wacht(0.1)
    assert v.melding.text() == np.NAAM_ONTBREEKT and zichtbaar(v.melding)
    assert v.isVisible() and v.aanmaken.isEnabled() and o.posts() == []


def test_een_te_lange_omschrijving_een_melding():
    o = Opzet()
    v = o.vul_in("Nieuw", "x" * 501)
    v.aanmaken.click()
    assert v.melding.text() == np.OMSCHRIJVING_TE_LANG and o.posts() == []


def test_een_laag_zonder_selectie_of_met_lijnen_een_melding():
    laag(wkts=[vierkant(150000, 460000)], selecteer=False)
    o = Opzet()
    v = o.vul_in(bron=1)
    v.aanmaken.click()
    assert v.melding.text() == vorm_uit_qgis.GEEN_SELECTIE.format(laag="Gemeenten")
    wegen = laag(soort="LineString", wkts=["LINESTRING(150000 460000,151000 461000)"], naam="Wegen")
    v.bronnen[1].kies_laag(wegen)
    v.aanmaken.click()
    assert v.melding.text() == vorm_uit_qgis.GEEN_VLAKKEN.format(laag="Wegen", soort="lijnen")
    assert o.posts() == []


def test_zonder_kaart_een_melding():
    o = Opzet()
    o.kaart = None
    o.tab._kaart = lambda: None
    v = o.vul_in()
    v.aanmaken.click()
    assert v.melding.text() == vorm_uit_qgis.GEEN_KAARTBEELD and o.posts() == []


# -- weigeringen --------------------------------------------------------------------------------------------------


def test_een_weigering_met_code_blijft_in_het_venster_met_de_tekst_van_de_dienst():
    o = Opzet()
    o.dienst.maak_antwoord = Response(
        400,
        {},
        b'{"statusCode":400,"error":"Bad Request","code":"AREA_INVALID","message":"Kies een geldig gebied."}',
    )
    v = o.vul_in()
    v.aanmaken.click()
    klaar(o)
    assert v.isVisible() and o.tab.nieuw_venster is v
    assert v.melding.text() == "Kies een geldig gebied. " + np.NIETS_AANGEMAAKT
    assert v.aanmaken.isEnabled() and v.naam.isEnabled()
    assert not zichtbaar(v.abonnement)
    assert o.successen == [] and o.posts() == ["POST"]
    assert not o.tab.nieuw_project.isEnabled()  # het venster is nog open


def test_zonder_code_een_eigen_zin():
    o = Opzet()
    o.dienst.maak_antwoord = Response(403, {}, b'{"statusCode":403,"message":"Forbidden resource","error":"Forbidden"}')
    v = o.vul_in()
    v.aanmaken.click()
    klaar(o)
    assert v.melding.text() == np.EIGEN_ZIN[403] + " " + np.NIETS_AANGEMAAKT


def test_402_toont_de_knop_naar_het_abonnement():
    o = Opzet()
    o.dienst.maak_antwoord = Response(
        402, {}, b'{"statusCode":402,"code":"DATABASE_FULL","message":"Je database is vol."}'
    )
    v = o.vul_in()
    v.aanmaken.click()
    klaar(o)
    assert zichtbaar(v.abonnement)
    v.abonnement.click()
    assert o.urls == ["https://motomo.example/abonnement"]


@pytest.mark.parametrize(
    "antwoord",
    [
        Response(302, {"location": "https://elders.example/x"}, b""),
        Response(201, {}, b""),
        Response(201, {}, b'{"id":"project-1"}'),
        Response(500, {}, b'{"statusCode":500,"message":"Internal server error"}'),
    ],
)
def test_een_onzeker_antwoord_sluit_het_venster_ververst_en_probeert_niet_opnieuw(antwoord):
    o = Opzet()
    o.dienst.maak_antwoord = antwoord
    v = o.vul_in()
    v.aanmaken.click()
    klaar(o)
    assert o.meldingen == [np.ONZEKER] and o.successen == []
    assert o.tab.nieuw_venster is None and dicht(v)
    assert o.posts() == ["POST"]
    assert o.laden() == 2  # het laden bij het begin en het verversen na de onzekere uitkomst


def test_geen_antwoord_na_verzenden_is_onzeker_en_toont_het_project_dat_de_dienst_wel_maakte():
    o = Opzet()
    o.dienst.stil_na_verzenden = True
    o.vul_in("Misschien").aanmaken.click()
    klaar(o)
    assert o.meldingen == [np.ONZEKER]
    pomp(lambda: "Misschien" in o.namen() and not o.tab.bezig)
    assert o.posts() == ["POST"]


def test_zonder_schrijfscope_vraagt_het_toestemming_en_maakt_een_keer():
    o = Opzet(scopes=LEESSCOPES)
    o.vul_in().aanmaken.click()
    pomp(lambda: o.tab._schrijven._vraag.venster is not None)
    [doorgaan] = [k for k in o.tab._schrijven._vraag.venster.buttons() if k.text() == "Doorgaan"]
    doorgaan.click()
    pomp(lambda: o.tab.nieuw_stand == "rust" and o.successen, seconden=20)
    assert len(o.dienst.aangemaakt) == 1
    assert len(o.dienst.browser_urls) == 1 and "catalog:write" in unquote(o.dienst.browser_urls[0])


def test_annuleren_in_het_toestemmingsvenster_maakt_niets_en_laat_het_venster_open():
    o = Opzet(scopes=LEESSCOPES)
    v = o.vul_in()
    v.aanmaken.click()
    pomp(lambda: o.tab._schrijven._vraag.venster is not None)
    [annuleren] = [k for k in o.tab._schrijven._vraag.venster.buttons() if k.text() == "Annuleren"]
    annuleren.click()
    pomp(lambda: o.tab.nieuw_stand == "invullen")
    assert v.melding.text() == GEANNULEERD
    assert o.dienst.aangemaakt == [] and o.dienst.browser_urls == []
    assert v.aanmaken.isEnabled()


# -- afbreken -----------------------------------------------------------------------------------------------------


def test_het_dock_sluiten_sluit_het_venster_en_verstuurt_niets():
    o = Opzet()
    v = o.vul_in()
    o.tab.annuleer()
    assert o.tab.nieuw_venster is None and o.tab.nieuw_stand == "rust"
    assert dicht(v)
    wacht(0.2)
    assert o.posts() == [] and o.tab.nieuw_project.isEnabled()


def test_uitloggen_met_het_venster_open_verstuurt_niets():
    o = Opzet()
    v = o.vul_in()
    o.ingelogd = False
    o.tab.sessie_bijgewerkt()
    wacht(0.2)
    assert o.tab.nieuw_venster is None and dicht(v) and o.posts() == []


def test_het_dock_sluiten_terwijl_het_loopt_meldt_niets_en_ververst_bij_het_volgende_tonen():
    o = Opzet()
    o.dienst.maak_vertraging_s = 0.5
    o.vul_in("Later").aanmaken.click()
    wacht(0.1)
    o.tab.annuleer()
    wacht(1.0)
    assert o.successen == [] and o.meldingen == []
    assert o.tab._ververs_bij_tonen is True and o.tab.nieuw_project.isEnabled()
    o.ouder.show()
    pomp(lambda: "Later" in o.namen() and not o.tab.bezig)


def test_sluiten_tijdens_het_aanmaken_geeft_geen_crash_en_geen_terugroep():
    o = Opzet()
    o.dienst.maak_vertraging_s = 0.5
    o.vul_in().aanmaken.click()
    wacht(0.1)
    o.tab.sluit()
    o.ouder.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    wacht(1.0)
    assert o.successen == [] and o.meldingen == []


def test_een_fout_in_de_terugroep_laat_de_knop_niet_hangen():
    o = Opzet()

    def kapot(_tekst):
        raise RuntimeError("kapot")

    o.tab._succes = kapot
    o.vul_in().aanmaken.click()
    pomp(lambda: o.tab.nieuw_stand == "rust")
    assert o.tab.nieuw_venster is None and o.tab.nieuw_project.isEnabled()


def test_een_fout_bij_het_starten_laat_het_venster_niet_hangen():
    o = Opzet()
    v = o.vul_in()

    def kapot(*_):
        raise RuntimeError("kapot")

    o.tab._schrijven.start = kapot
    v.aanmaken.click()
    pomp(lambda: o.tab.nieuw_stand == "invullen")
    assert v.melding.text() == np.MISLUKT_IN_PLUGIN and v.aanmaken.isEnabled() and o.posts() == []


def test_een_fout_bij_het_lezen_van_het_gebied_laat_het_venster_niet_hangen(monkeypatch):
    def kapot(*_):
        raise RuntimeError("Bearer geheim")

    monkeypatch.setattr(venster_mod, "uit_kaartbeeld", kapot)
    o = Opzet()
    v = o.vul_in()
    v.aanmaken.click()
    assert v.melding.text() == np.MISLUKT_IN_PLUGIN and v.aanmaken.isEnabled() and o.posts() == []


def test_geen_token_in_een_tekst():
    o = Opzet()
    o.dienst.maak_antwoord = Response(403, {}, b'{"statusCode":403,"message":"Forbidden resource"}')
    v = o.vul_in()
    v.aanmaken.click()
    klaar(o)
    token = o.sessie.access_token()
    assert token and token not in v.melding.text()
    assert not any(token in t for t in [*o.meldingen, *o.successen])
    assert v.melding.textFormat() == Qt.TextFormat.PlainText


def test_in_het_dock_heeft_mijn_projecten_de_knop(iface):
    from motomo.ui.dock import MotomoDock

    o = Opzet()
    dock = MotomoDock(
        o.sessie, ApiClient(o.dienst, o.sessie), lambda tekst: None, parent=iface.mainWindow(), kaart=lambda: Kaart()
    )
    try:
        pomp(lambda: dock.projecten.boom.topLevelItemCount() == 1 and not dock.projecten.bezig)
        assert zichtbaar(dock.projecten.nieuw_project) and dock.projecten.nieuw_project.isEnabled()
        dock.projecten.nieuw_project.click()
        assert dock.projecten.nieuw_venster is not None
    finally:
        dock.shutdown()
    assert dock.projecten.nieuw_venster is None


def test_lichaam_is_compacte_json():
    o = Opzet()
    gezien = []
    echt = o.dienst.request

    def kijk(method, url, headers, body, timeout_s=30):
        if method == "POST" and url.endswith("/org-catalog/projects"):
            gezien.append(body)
        return echt(method, url, headers, body, timeout_s)

    o.dienst.request = kijk
    o.vul_in("Nieuw").aanmaken.click()
    klaar(o)
    [body] = gezien
    assert b", " not in body and b": " not in body
    assert json.loads(body)["name"] == "Nieuw"


# -- reviewronde: wat het venster verstuurt ------------------------------------------------------------------------


def test_met_een_selectie_staan_de_geselecteerde_vlakken_standaard_gekozen_en_enter_verstuurt_die():
    laag(wkts=[vierkant(150000, 460000), vierkant(160000, 470000)])
    o = Opzet()
    v = o.open()
    assert v.gekozen_bron() is v.bronnen[1]
    assert v.samenvatting.text() == "Gebied: 2 geselecteerde vlakken uit Gemeenten"
    v.naam.setText("Selectie")
    v.aanmaken.click()  # zoals Enter: Aanmaken is de standaardknop
    klaar(o)
    [lichaam] = o.dienst.aangemaakt
    assert lichaam["area"]["geometry"]["type"] == "MultiPolygon"


def test_zonder_selectie_staat_het_kaartbeeld_gekozen_met_de_regel_erbij():
    laag(wkts=[vierkant(150000, 460000)], selecteer=False)
    o = Opzet()
    v = o.open()
    assert v.gekozen_bron() is v.bronnen[0]
    assert v.samenvatting.text().startswith("Gebied: het kaartbeeld (ongeveer 75")


def test_de_actieve_laag_gaat_voor():
    laag(wkts=[vierkant(150000, 460000)], naam="Eerste")
    tweede = laag(wkts=[vierkant(160000, 470000)], naam="Tweede")
    o = Opzet()
    o.kaart.actief = tweede
    v = o.open()
    assert v.bronnen[1].laag() is tweede
    assert v.samenvatting.text() == "Gebied: 1 geselecteerd vlak uit Tweede"


def test_de_regel_loopt_mee_met_selectie_kaartbeeld_en_bronkeuze():
    lg = laag(wkts=[vierkant(150000, 460000), vierkant(160000, 470000)])
    o = Opzet()
    v = o.open()
    lg.selectByIds([1])
    assert v.samenvatting.text() == "Gebied: 1 geselecteerd vlak uit Gemeenten"
    lg.removeSelection()
    assert v.samenvatting.text() == "Gebied: nog geen vlakken geselecteerd in Gemeenten"
    v.kies_bron(0)
    voor = v.samenvatting.text()
    assert voor.startswith("Gebied: het kaartbeeld")
    o.kaart.zoom(QgsRectangle(150000, 460000, 152000, 461500))
    assert v.samenvatting.text().startswith("Gebied: het kaartbeeld (ongeveer 3,0 km²")
    o.kaart.instellingen.setRotation(20)
    o.kaart.rotationChanged.emit(20.0)
    assert v.samenvatting.text().startswith("Gebied: het (gedraaide) kaartbeeld")


def test_de_keuzelijst_volgt_de_selectie_tot_de_gebruiker_zelf_kiest():
    wegen = laag(soort="LineString", wkts=["LINESTRING(150000 460000,151000 461000)"], naam="Wegen", selecteer=False)
    gemeenten = laag(wkts=[vierkant(150000, 460000)], selecteer=False)
    buurten = laag(wkts=[vierkant(160000, 470000)], naam="Buurten", selecteer=False)
    o = Opzet()
    v = o.vul_in(bron=1)
    v.bronnen[1]._lijst.setLayer(wegen)  # zoals de lijst zelf de eerste laag kiest
    gemeenten.selectAll()
    assert v.bronnen[1].laag() is gemeenten
    assert v.samenvatting.text() == "Gebied: 1 geselecteerd vlak uit Gemeenten"
    v.bronnen[1].kies_laag(gemeenten)  # de gebruiker kiest zelf
    buurten.selectAll()
    assert v.bronnen[1].laag() is gemeenten  # nu niet meer volgen


def test_verdwijnt_de_gekozen_laag_dan_zegt_de_regel_dat_en_staat_aanmaken_uit():
    gemeenten = laag(wkts=[vierkant(150000, 460000)])
    andere = laag(wkts=[vierkant(160000, 470000)], naam="Andere")
    o = Opzet()
    v = o.vul_in(bron=1)
    v.bronnen[1].kies_laag(gemeenten)
    QgsProject.instance().removeMapLayer(gemeenten.id())
    QCoreApplication.processEvents()
    assert v.samenvatting.text() == "Gebied: " + venster_mod.LAAG_WEG.format(laag="Gemeenten")
    assert not v.aanmaken.isEnabled()
    v._aanmaken()
    assert o.posts() == []
    v.bronnen[1].kies_laag(andere)
    assert v.aanmaken.isEnabled()
    assert v.samenvatting.text() == "Gebied: 1 geselecteerd vlak uit Andere"


# -- reviewronde: niets blijft hangen -----------------------------------------------------------------------------


def test_een_fout_voor_het_starten_laat_het_venster_niet_op_bezig_hangen(monkeypatch):
    class Kapot:
        def __getattr__(self, naam):
            return getattr(np, naam)

        @staticmethod
        def lichaam(_invoer):
            raise RuntimeError("Bearer geheim")

    monkeypatch.setattr(projects_tab, "np", Kapot())
    o = Opzet()
    v = o.vul_in()
    v.aanmaken.click()
    assert o.tab.nieuw_stand == "invullen" and v.stand == "invullen"
    assert v.melding.text() == np.MISLUKT_IN_PLUGIN and v.aanmaken.isEnabled()
    wacht(0.2)
    assert o.posts() == []
    v.reject()  # het venster is gewoon te sluiten
    pomp(lambda: o.tab.nieuw_stand == "rust")
    assert o.tab.nieuw_project.isEnabled()


def test_een_fout_bij_het_bijwerken_van_de_knoppen_laat_niets_hangen():
    o = Opzet()
    v = o.vul_in()
    echt = o.tab._knoppen_bijwerken

    def kapot():
        if o.tab.nieuw_stand == "schrijven":
            raise RuntimeError("kapot")
        echt()

    o.tab._knoppen_bijwerken = kapot
    v.aanmaken.click()
    pomp(lambda: o.tab.nieuw_stand != "schrijven")
    pomp(lambda: o.tab.nieuw_stand == "rust" and not o.tab.bezig)
    assert o.tab.nieuw_venster is None and dicht(v)
    assert o.posts() == ["POST"]
    o.tab._knoppen_bijwerken = echt
    echt()
    assert o.tab.nieuw_project.isEnabled()


# -- reviewronde: weigeringen door het tabblad heen ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "lichaam", "verwacht"),
    [
        (409, b'{"statusCode":409,"message":"Conflict","error":"Conflict"}', np.EIGEN_ZIN[409]),
        (413, b"<html><body>request entity too large</body></html>", np.EIGEN_ZIN[413]),
        (422, b'{"statusCode":422,"message":"Unprocessable Entity"}', np.EIGEN_ZIN[422]),
        (
            503,
            b'{"statusCode":503,"error":"Service Unavailable","code":"AREA_UNAVAILABLE",'
            b'"message":"De gebiedstabel is nu niet te lezen. Probeer het later opnieuw."}',
            "De gebiedstabel is nu niet te lezen. Probeer het later opnieuw.",
        ),
        (
            503,
            b'{"code":"shape_unavailable","message":"De vorm kon nu niet worden verwerkt. Probeer het later opnieuw."}',
            "De vorm kon nu niet worden verwerkt. Probeer het later opnieuw.",
        ),
    ],
)
def test_een_weigering_door_het_tabblad_heen_blijft_in_het_venster(status, lichaam, verwacht):
    o = Opzet()
    o.dienst.maak_antwoord = Response(status, {}, lichaam)
    v = o.vul_in("Bewaard", "Mijn omschrijving")
    v.aanmaken.click()
    klaar(o)
    assert v.isVisible() and o.tab.nieuw_venster is v
    assert v.melding.text() == verwacht + " " + np.NIETS_AANGEMAAKT
    assert v.naam.text() == "Bewaard" and v.omschrijving.toPlainText() == "Mijn omschrijving"
    assert v.aanmaken.isEnabled() and o.meldingen == [] and o.successen == []
    assert o.laden() == 1  # er is niets gemaakt: geen verversing nodig


def test_een_5xx_zonder_code_is_onzeker():
    o = Opzet()
    o.dienst.maak_antwoord = Response(503, {}, b'{"statusCode":503,"message":"Service Unavailable"}')
    v = o.vul_in()
    v.aanmaken.click()
    klaar(o)
    assert o.meldingen == [np.ONZEKER] and dicht(v)
