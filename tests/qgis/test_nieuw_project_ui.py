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
from nepdienst import API, LEESSCOPES, NepDienst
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
from motomo.core import gebied_zoeken as gz
from motomo.core import nieuw_project as np
from motomo.core import vorm_uit_qgis
from motomo.ui import gebied_zoeker, projects_tab
from motomo.ui import nieuw_project_venster as venster_mod
from motomo.ui.gebied_zoeker import ZoekBron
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


def test_het_venster_heeft_naam_omschrijving_en_de_drie_bronnen():
    o = Opzet()
    v = o.open()
    assert [b.titel for b in v.bronnen] == [
        venster_mod.KaartbeeldBron.titel,
        venster_mod.SelectieBron.titel,
        ZoekBron.titel,
    ]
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


# -- een gebied uit de lijst (#4429) ------------------------------------------------------------------------------

UTRECHT = {"type": "gemeente", "ref": "GM0344", "label": "Utrecht", "context": "Utrecht"}
PROVINCIE = {"type": "provincie", "ref": "PV26", "label": "Utrecht", "context": None}
CENTRUM = {"type": "wijk", "ref": "WK034400", "label": "Centrum", "context": "Utrecht"}
CENTRUM_ZWOLLE = {"type": "wijk", "ref": "WK019300", "label": "Centrum", "context": "Zwolle"}
LIJST = 2  # de zoekbron is de derde


def zoek_opzet(**kwargs):
    o = Opzet(**kwargs)
    o.dienst.gebieden = [UTRECHT, PROVINCIE, CENTRUM, CENTRUM_ZWOLLE]
    return o


def zoeker(v):
    return v.bronnen[LIJST].zoeker


def zoeken(o):
    return list(o.dienst.zoekopdrachten)


def getoond(z):
    return [z.treffers.item(i).text() for i in range(z.treffers.count())]


def vink(z, tekst, aan=True):
    for i in range(z.treffers.count()):
        item = z.treffers.item(i)
        if item.text() == tekst:
            item.setCheckState(Qt.CheckState.Checked if aan else Qt.CheckState.Unchecked)
            return
    raise AssertionError(f"{tekst} staat niet in de lijst: {getoond(z)}")


def gekozen_teksten(z):
    return [z.gekozen_lijst.item(i).text() for i in range(z.gekozen_lijst.count())]


def typ(o, z, tekst):
    o.voor_typen = len(o.dienst.zoekopdrachten)
    z.veld.setText(tekst)


def gezocht(o, z, term, aantal=None):
    """Wacht tot `term` na het laatste typen gezocht is en het antwoord er is."""
    voor = getattr(o, "voor_typen", 0)
    pomp(lambda: term in o.dienst.zoekopdrachten[voor:] and not z.bezig)
    if aantal is not None:
        assert len(o.dienst.zoekopdrachten) == aantal


def test_zoeken_op_naam_toont_naam_soort_en_context_buiten_de_hoofdthread():
    o = zoek_opzet()
    v = o.vul_in("Stad", bron=LIJST)
    z = zoeker(v)
    assert v.gekozen_bron() is v.bronnen[LIJST] and z.isEnabled()
    o.dienst.draden.clear()
    typ(o, z, "Centrum")
    gezocht(o, z, "Centrum", 1)
    assert getoond(z) == ["Centrum (wijk, Utrecht)", "Centrum (wijk, Zwolle)"]
    assert z.status.text() == "2 gevonden"
    hoofd = threading.main_thread()
    assert [m for m, d in o.dienst.draden if d is hoofd] == []
    [url] = [u for m, u in o.dienst.aanroepen if "/area-features" in u]
    assert url == f"{API}/area-features?q=Centrum"


def test_pas_vanaf_twee_tekens_en_na_een_pauze_in_het_typen():
    o = zoek_opzet()
    z = zoeker(o.vul_in(bron=LIJST))
    typ(o, z, "U")
    wacht(gebied_zoeker.PAUZE_MS / 1000 * 2)
    assert zoeken(o) == [] and z.status.text() == gz.TYP_VERDER
    for tekst in ("Ut", "Utr", "Utre", "Utrec"):
        typ(o, z, tekst)
    gezocht(o, z, "Utrec", 1)  # één zoekopdracht, voor wat er na de pauze staat
    assert getoond(z) == ["Utrecht (provincie)", "Utrecht (gemeente, Utrecht)"]


def test_de_zoekterm_gaat_gecodeerd_en_met_de_soort():
    o = zoek_opzet()
    z = zoeker(o.vul_in(bron=LIJST))
    z.soort.setCurrentIndex(z.soort.findData("wijk"))
    typ(o, z, "Centrum & co")
    gezocht(o, z, "Centrum & co")
    [url] = [u for m, u in o.dienst.aanroepen if "/area-features" in u]
    assert url == f"{API}/area-features?q=Centrum%20%26%20co&type=wijk"


def test_een_laat_antwoord_op_een_oude_term_wordt_genegeerd():
    o = zoek_opzet()
    o.dienst.zoek_vertraging_s = {"Centrum": 1.0}
    z = zoeker(o.vul_in(bron=LIJST))
    typ(o, z, "Centrum")
    pomp(lambda: z.bezig)  # de zoekopdracht voor Centrum loopt
    typ(o, z, "Utrecht")
    gezocht(o, z, "Utrecht")
    assert getoond(z) == ["Utrecht (provincie)", "Utrecht (gemeente, Utrecht)"]
    wacht(1.5)  # het antwoord op Centrum komt nu binnen
    assert getoond(z) == ["Utrecht (provincie)", "Utrecht (gemeente, Utrecht)"]
    assert z.status.text() == "2 gevonden"


def test_kiezen_blijft_bij_een_nieuwe_term_en_is_weer_te_verwijderen_en_gaat_ongewijzigd_mee():
    o = zoek_opzet()
    v = o.vul_in("Stad", bron=LIJST)
    z = zoeker(v)
    assert v.aanmaken.isEnabled()  # zonder keuze geeft de klik de melding (core#4742)
    assert v.samenvatting.text() == "Gebied: " + gz.NIETS_GEKOZEN
    typ(o, z, "Centrum")
    gezocht(o, z, "Centrum")
    vink(z, "Centrum (wijk, Zwolle)")
    assert v.samenvatting.text() == "Gebied: Centrum (wijk, Zwolle)" and v.aanmaken.isEnabled()
    typ(o, z, "Utrecht")
    gezocht(o, z, "Utrecht")
    vink(z, "Utrecht (provincie)")
    vink(z, "Utrecht (gemeente, Utrecht)")
    assert gekozen_teksten(z) == ["Centrum (wijk, Zwolle)", "Utrecht (provincie)", "Utrecht (gemeente, Utrecht)"]
    typ(o, z, "Centrum")
    gezocht(o, z, "Centrum")
    assert [z.treffers.item(i).checkState() == Qt.CheckState.Checked for i in range(2)] == [False, True]
    # Verwijderen uit de gekozen lijst
    z.gekozen_lijst.item(2).setSelected(True)
    assert z.verwijderen.isEnabled()
    z.verwijderen.click()
    assert gekozen_teksten(z) == ["Centrum (wijk, Zwolle)", "Utrecht (provincie)"]
    # en uitvinken in de treffers
    vink(z, "Centrum (wijk, Zwolle)", aan=False)
    assert gekozen_teksten(z) == ["Utrecht (provincie)"]
    vink(z, "Centrum (wijk, Utrecht)")
    assert v.samenvatting.text() == "Gebied: 2 gebieden: Utrecht (provincie) en Centrum (wijk, Utrecht)"
    v.aanmaken.click()
    klaar(o)
    assert o.posts() == ["POST"]
    [lichaam] = o.dienst.aangemaakt
    assert lichaam["area"] == {
        "kind": "areas",
        "areas": [
            {"type": "provincie", "ref": "PV26", "label": "Utrecht"},
            {"type": "wijk", "ref": "WK034400", "label": "Centrum", "context": "Utrecht"},
        ],
    }
    [tekst] = o.successen
    assert "2 gebieden: Utrecht (provincie) en Centrum (wijk, Utrecht)" in tekst
    pomp(lambda: o.gekozen() == "Stad")


def test_niets_gevonden_is_een_gewoon_antwoord():
    o = zoek_opzet()
    z = zoeker(o.vul_in(bron=LIJST))
    typ(o, z, "Xyzzy")
    gezocht(o, z, "Xyzzy")
    assert getoond(z) == [] and z.status.text() == gz.NIETS_GEVONDEN


@pytest.mark.parametrize(
    ("antwoord", "verwacht"),
    [
        (Response(503, {}, b'{"statusCode":503,"message":"Gebied zoeken is tijdelijk niet beschikbaar"}'),
         gz.NIET_BESCHIKBAAR),
        (Response(500, {}, b'{"statusCode":500,"message":"Internal server error"}'), gz.NIET_BESCHIKBAAR),
        (OSError("verbinding weg"), gz.GEEN_VERBINDING),
        (Response(200, {}, b'{"items":[]}'), gz.ONVERWACHT),
        (Response(200, {}, b"<html>"), gz.ONVERWACHT),
        (Response(302, {"location": "https://elders.example/"}, b""), gz.ONVERWACHT),
    ],
)
def test_een_fout_bij_zoeken_geeft_een_zin_en_het_venster_blijft_bruikbaar(antwoord, verwacht):
    o = zoek_opzet()
    v = o.vul_in("Toch", bron=LIJST)
    z = zoeker(v)
    typ(o, z, "Centrum")
    gezocht(o, z, "Centrum")
    o.dienst.zoek_antwoord = antwoord
    typ(o, z, "Utrecht")
    gezocht(o, z, "Utrecht")
    assert z.status.text() == verwacht and getoond(z) == []
    assert z.status.textFormat() == Qt.TextFormat.PlainText
    assert o.meldingen == []
    v.kies_bron(0)  # de andere bronnen blijven bruikbaar
    v.aanmaken.click()
    klaar(o)
    assert o.dienst.aangemaakt[0]["area"]["kind"] == "shape"


TE_VEEL_ANTWOORD = Response(
    429, {}, b'{"statusCode":429,"message":"Te veel zoekopdrachten, probeer het over een paar seconden opnieuw"}'
)


def test_429_een_rustige_melding_en_na_de_rust_niet_vanzelf_opnieuw(monkeypatch):
    monkeypatch.setattr(gz, "RUST_S", 1)
    o = zoek_opzet()
    o.dienst.zoek_antwoord = TE_VEEL_ANTWOORD
    z = zoeker(o.vul_in(bron=LIJST))
    typ(o, z, "Centrum")
    gezocht(o, z, "Centrum", 1)
    assert z.status.text() == gz.EVEN_WACHTEN
    wacht(2.0)  # ruim voorbij de rust
    assert zoeken(o) == ["Centrum"]  # niets vanzelf herhaald


def test_429_typen_tijdens_de_rust_gaat_na_de_rust_een_keer_weg(monkeypatch):
    monkeypatch.setattr(gz, "RUST_S", 2)
    o = zoek_opzet()
    o.dienst.zoek_antwoord = TE_VEEL_ANTWOORD
    z = zoeker(o.vul_in(bron=LIJST))
    typ(o, z, "Centrum")
    gezocht(o, z, "Centrum", 1)
    begin = time.monotonic()
    o.dienst.zoek_antwoord = None
    for tekst in ("Utr", "Utre", "Utrecht"):
        typ(o, z, tekst)
        wacht(0.1)
    o.voor_typen = 1
    wacht(1.0)
    assert zoeken(o) == ["Centrum"]  # tijdens de rust gaat niets weg
    gezocht(o, z, "Utrecht", 2)
    assert time.monotonic() - begin >= 1.9
    assert getoond(z) == ["Utrecht (provincie)", "Utrecht (gemeente, Utrecht)"]
    wacht(1.5)
    assert zoeken(o) == ["Centrum", "Utrecht"]  # één keer, geen herhaling


def test_een_429_op_een_oude_zoekopdracht_zet_ook_rust():
    from motomo.api.errors import ApiError as Fout

    o = zoek_opzet()
    z = zoeker(o.vul_in(bron=LIJST))
    z._klaar(z._volgnummer - 1, Fout(429, None, "te veel"), None)  # een verouderd antwoord
    assert z._rust_tot > time.monotonic()
    assert z.status.text() == ""  # maar het toont niets van een oude term


def test_429_van_de_nagebootste_dienst_na_30_zoekopdrachten():
    o = zoek_opzet()
    z = zoeker(o.vul_in(bron=LIJST))
    o.dienst._zoek_venster = {"user-1": (time.monotonic(), 30)}
    typ(o, z, "Centrum")
    gezocht(o, z, "Centrum")
    assert z.status.text() == gz.EVEN_WACHTEN


def test_lezen_vraagt_geen_schrijftoestemming():
    o = zoek_opzet(scopes=LEESSCOPES)  # het token heeft geen catalog:write
    z = zoeker(o.vul_in(bron=LIJST))
    typ(o, z, "Centrum")
    gezocht(o, z, "Centrum")
    assert getoond(z) == ["Centrum (wijk, Utrecht)", "Centrum (wijk, Zwolle)"]
    assert o.dienst.browser_urls == [] and o.dienst.registraties == 0


def test_een_401_wordt_een_keer_stil_ververst():
    o = zoek_opzet()
    z = zoeker(o.vul_in(bron=LIJST))
    def verversingen():
        return len([u for m, u in o.dienst.aanroepen if u.endswith("/oauth2/token")])

    voor = verversingen()
    o.dienst.access_tokens.clear()  # het token is verlopen; het refresh token werkt nog
    typ(o, z, "Centrum")
    gezocht(o, z, "Centrum")
    assert getoond(z) == ["Centrum (wijk, Utrecht)", "Centrum (wijk, Zwolle)"]
    assert verversingen() == voor + 1 and o.dienst.browser_urls == []


def test_enter_in_het_zoekveld_zoekt_en_maakt_geen_project():
    o = zoek_opzet()
    v = o.vul_in("Stad", bron=LIJST)
    z = zoeker(v)
    typ(o, z, "Centrum")
    gezocht(o, z, "Centrum")
    vink(z, "Centrum (wijk, Utrecht)")
    typ(o, z, "Utrecht")
    z.veld.setFocus()
    from qgis.PyQt.QtGui import QKeyEvent

    for soort in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
        QCoreApplication.sendEvent(z.veld, QKeyEvent(soort, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier))
    gezocht(o, z, "Utrecht")
    wacht(0.3)
    assert o.posts() == [] and v.stand == "invullen"


def test_namen_van_de_dienst_zijn_platte_tekst():
    o = zoek_opzet()
    o.dienst.gebieden = [{"type": "wijk", "ref": "WK1", "label": "<b>Vet</b> &amp;", "context": "<i>Stad</i>"}]
    v = o.vul_in(bron=LIJST)
    z = zoeker(v)
    typ(o, z, "Vet")
    gezocht(o, z, "Vet")
    assert getoond(z) == ["<b>Vet</b> &amp; (wijk, <i>Stad</i>)"]
    vink(z, "<b>Vet</b> &amp; (wijk, <i>Stad</i>)")
    assert v.samenvatting.textFormat() == Qt.TextFormat.PlainText
    assert z.treffers.item(0).toolTip() == ""


def test_hoogstens_500_gebieden():
    from motomo.api.gebieden import Treffer

    o = zoek_opzet()
    z = zoeker(o.vul_in(bron=LIJST))
    for i in range(gz.MAX_GEBIEDEN):
        assert z.kies(Treffer("buurt", f"BU{i:08d}", f"B{i}", None))
    typ(o, z, "Centrum")
    gezocht(o, z, "Centrum")
    vink(z, "Centrum (wijk, Utrecht)")
    assert len(z.gekozen()) == gz.MAX_GEBIEDEN
    assert z.treffers.item(0).checkState() == Qt.CheckState.Unchecked
    assert z.status.text() == gz.TE_VEEL_GEKOZEN


def test_een_onbekend_gebied_bij_aanmaken_blijft_in_het_venster():
    o = zoek_opzet()
    v = o.vul_in("Stad", bron=LIJST)
    z = zoeker(v)
    typ(o, z, "Centrum")
    gezocht(o, z, "Centrum")
    vink(z, "Centrum (wijk, Utrecht)")
    o.dienst.gebieden = []  # intussen niet meer in de gebiedstabel
    v.aanmaken.click()
    klaar(o)
    assert v.isVisible() and v.melding.text().startswith("Onbekend gebied: wijk WK034400.")
    assert gekozen_teksten(z) == ["Centrum (wijk, Utrecht)"]


def test_het_dock_sluiten_tijdens_het_zoeken_sluit_het_venster_zonder_crash():
    o = zoek_opzet()
    o.dienst.zoek_vertraging_s = {"Centrum": 0.5}
    v = o.vul_in(bron=LIJST)
    z = zoeker(v)
    typ(o, z, "Centrum")
    pomp(lambda: z.bezig)
    o.tab.annuleer()
    assert o.tab.nieuw_venster is None and dicht(v)
    wacht(1.0)
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    wacht(0.2)
    assert o.posts() == []


def test_na_het_sluiten_van_het_venster_geen_zoekopdracht_meer():
    o = zoek_opzet()
    v = o.vul_in(bron=LIJST)
    z = zoeker(v)
    typ(o, z, "Centrum")
    v.reject()  # dicht vóór de pauze om is
    wacht(gebied_zoeker.PAUZE_MS / 1000 * 3)
    assert zoeken(o) == []


def test_een_fout_in_de_zoekfunctie_laat_het_venster_niet_hangen(monkeypatch):
    o = zoek_opzet()
    v = o.vul_in(bron=LIJST)
    z = zoeker(v)
    monkeypatch.setattr(gebied_zoeker.gz, "treffer_tekst", lambda t: 1 / 0)
    typ(o, z, "Centrum")
    pomp(lambda: "Centrum" in o.dienst.zoekopdrachten and not z.bezig)
    assert z.status.text() == gz.MISLUKT_IN_PLUGIN
    assert v.stand == "invullen" and z.isEnabled()


# -- reviewronde #4429 ---------------------------------------------------------------------------------------------


def druk(widget, toets=Qt.Key.Key_Return):
    from qgis.PyQt.QtGui import QKeyEvent

    for soort in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
        QCoreApplication.sendEvent(widget, QKeyEvent(soort, toets, Qt.KeyboardModifier.NoModifier))


@pytest.mark.parametrize("toets", [Qt.Key.Key_Return, Qt.Key.Key_Enter])
def test_enter_in_de_lijsten_en_de_soort_maakt_geen_project(toets):
    o = zoek_opzet()
    v = o.vul_in("Stad", bron=LIJST)
    z = zoeker(v)
    typ(o, z, "Centrum")
    gezocht(o, z, "Centrum")
    vink(z, "Centrum (wijk, Utrecht)")
    # Enter op een treffer draait hem om
    z.treffers.setCurrentRow(1)
    z.treffers.setFocus()
    druk(z.treffers, toets)
    assert gekozen_teksten(z) == ["Centrum (wijk, Utrecht)", "Centrum (wijk, Zwolle)"]
    druk(z.treffers, toets)
    assert gekozen_teksten(z) == ["Centrum (wijk, Utrecht)"]
    z.gekozen_lijst.setCurrentRow(0)
    z.gekozen_lijst.setFocus()
    druk(z.gekozen_lijst, toets)
    z.soort.setFocus()
    druk(z.soort, toets)
    z.gekozen_lijst.item(0).setSelected(True)
    z.verwijderen.setFocus()
    druk(z.verwijderen, toets)  # Enter op Verwijderen verwijdert, en gaat niet naar Aanmaken
    assert gekozen_teksten(z) == []
    wacht(0.3)
    assert o.posts() == [] and v.stand == "invullen" and v.isVisible()


def test_geen_knop_in_de_zoeker_is_autodefault():
    from qgis.PyQt.QtWidgets import QPushButton

    o = zoek_opzet()
    z = zoeker(o.vul_in(bron=LIJST))
    knoppen = z.findChildren(QPushButton)
    assert knoppen and not any(k.autoDefault() or k.isDefault() for k in knoppen)


def test_activeren_met_een_klik_draait_niet_om():
    o = zoek_opzet()
    z = zoeker(o.vul_in(bron=LIJST))
    typ(o, z, "Centrum")
    gezocht(o, z, "Centrum")
    item = z.treffers.item(0)
    z.treffers.itemActivated.emit(item)  # zoals een platform dat met één klik activeert
    assert gekozen_teksten(z) == []
    z.treffers.itemDoubleClicked.emit(item)
    assert gekozen_teksten(z) == ["Centrum (wijk, Utrecht)"]


def test_enter_herhaalt_geen_zoekopdracht_die_loopt_of_al_beantwoord_is():
    o = zoek_opzet()
    o.dienst.zoek_vertraging_s = {"Centrum": 0.5}
    z = zoeker(o.vul_in(bron=LIJST))
    typ(o, z, "Centrum")
    pomp(lambda: z.bezig)
    druk(z.veld)  # loopt nog
    gezocht(o, z, "Centrum", 1)
    druk(z.veld)  # al beantwoord
    druk(z.veld)
    wacht(0.8)
    assert zoeken(o) == ["Centrum"]
    assert getoond(z) == ["Centrum (wijk, Utrecht)", "Centrum (wijk, Zwolle)"]
    z.soort.setCurrentIndex(z.soort.findData("wijk"))
    druk(z.veld)  # een andere soort is een nieuwe zoekopdracht
    gezocht(o, z, "Centrum", 2)


def test_gelijknamige_woonplaatsen_zijn_te_onderscheiden():
    o = zoek_opzet()
    o.dienst.gebieden = [
        {"type": "woonplaats", "ref": "1735", "label": "Hengelo", "context": None},
        {"type": "woonplaats", "ref": "1093", "label": "Hengelo", "context": None},
    ]
    v = o.vul_in("Stad", bron=LIJST)
    z = zoeker(v)
    typ(o, z, "Hengelo")
    gezocht(o, z, "Hengelo")
    assert getoond(z) == ["Hengelo (woonplaats, 1735)", "Hengelo (woonplaats, 1093)"]
    vink(z, "Hengelo (woonplaats, 1735)")
    assert gekozen_teksten(z) == ["Hengelo (woonplaats, 1735)"]
    assert v.samenvatting.text() == "Gebied: Hengelo (woonplaats, 1735)"
    typ(o, z, "Xyzzy")  # de andere Hengelo staat niet meer in de lijst: de keuze blijft te herkennen
    gezocht(o, z, "Xyzzy")
    assert v.samenvatting.text() == "Gebied: Hengelo (woonplaats, 1735)"
    v.aanmaken.click()
    klaar(o)
    assert o.dienst.aangemaakt[0]["area"]["areas"] == [{"type": "woonplaats", "ref": "1735", "label": "Hengelo"}]
    assert "Hengelo (woonplaats, 1735)" in o.successen[0]


def test_een_lange_gemengde_lijst_zonder_soort():
    o = zoek_opzet()
    o.dienst.gebieden = [
        {"type": soort, "ref": f"{soort}{i:02d}", "label": f"Aa {i:02d}", "context": ctx}
        for soort, ctx in (("gemeente", "P"), ("wijk", "G"))
        for i in range(10)
    ]
    z = zoeker(o.vul_in(bron=LIJST))
    typ(o, z, "Aa")
    gezocht(o, z, "Aa")
    assert z.treffers.count() == 16 and z.status.text() == "16 gevonden"
    assert getoond(z)[0] == "Aa 00 (gemeente, P)" and getoond(z)[8] == "Aa 00 (wijk, G)"


def test_bron_wisselen_met_gekozen_gebieden_verstuurt_wat_de_regel_toont():
    o = zoek_opzet()
    v = o.vul_in("Stad", bron=LIJST)
    z = zoeker(v)
    typ(o, z, "Centrum")
    gezocht(o, z, "Centrum")
    vink(z, "Centrum (wijk, Zwolle)")
    v.kies_bron(0)
    assert v.samenvatting.text().startswith("Gebied: het kaartbeeld")
    v.kies_bron(LIJST)
    assert v.samenvatting.text() == "Gebied: Centrum (wijk, Zwolle)"
    v.aanmaken.click()
    klaar(o)
    assert o.dienst.aangemaakt[-1]["area"] == {
        "kind": "areas",
        "areas": [{"type": "wijk", "ref": "WK019300", "label": "Centrum", "context": "Zwolle"}],
    }
    o2 = zoek_opzet()
    v2 = o2.vul_in("Kaart", bron=LIJST)
    z2 = zoeker(v2)
    typ(o2, z2, "Centrum")
    gezocht(o2, z2, "Centrum")
    vink(z2, "Centrum (wijk, Zwolle)")
    v2.kies_bron(0)
    v2.aanmaken.click()
    klaar(o2)
    assert o2.dienst.aangemaakt[-1]["area"]["kind"] == "shape"


# -- herreview #4429 ---------------------------------------------------------------------------------------------


def enter_event(soort, herhaling=False):
    from qgis.PyQt.QtGui import QKeyEvent

    return QKeyEvent(soort, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier, "\r", herhaling)


def test_enter_op_verwijderen_en_daarna_nog_een_enter_maakt_geen_project():
    from qgis.PyQt.QtWidgets import QApplication

    o = zoek_opzet()
    v = o.vul_in("Stad", bron=LIJST)
    assert v.aanmaken.isDefault()  # het echte venster, met de standaardknop Aanmaken
    z = zoeker(v)
    typ(o, z, "Centrum")
    gezocht(o, z, "Centrum")
    vink(z, "Centrum (wijk, Utrecht)")
    vink(z, "Centrum (wijk, Zwolle)")
    v.activateWindow()
    z.gekozen_lijst.item(1).setSelected(True)
    z.verwijderen.setFocus()
    pomp(lambda: QApplication.focusWidget() is z.verwijderen)
    QCoreApplication.sendEvent(z.verwijderen, enter_event(QEvent.Type.KeyPress))
    assert gekozen_teksten(z) == ["Centrum (wijk, Utrecht)"]
    # een vastgehouden Enter (autorepeat) en een snelle tweede Enter, naar waar de focus nu is
    for herhaling in (True, False):
        doel = QApplication.focusWidget()
        assert doel is not None and (doel is z or z.isAncestorOf(doel)), doel
        QCoreApplication.sendEvent(doel, enter_event(QEvent.Type.KeyPress, herhaling))
        QCoreApplication.sendEvent(doel, enter_event(QEvent.Type.KeyRelease, herhaling))
    # ook een autorepeat die nog op de knop zelf binnenkomt, doet niets
    z.gekozen_lijst.item(0).setSelected(True)
    QCoreApplication.sendEvent(z.verwijderen, enter_event(QEvent.Type.KeyPress, True))
    assert gekozen_teksten(z) == ["Centrum (wijk, Utrecht)"]
    wacht(0.3)
    assert o.posts() == [] and v.stand == "invullen" and v.isVisible()


def test_de_selectie_in_de_gekozen_lijst_blijft_bij_opnieuw_opbouwen():
    o = zoek_opzet()
    z = zoeker(o.vul_in(bron=LIJST))
    typ(o, z, "Centrum")
    gezocht(o, z, "Centrum")
    vink(z, "Centrum (wijk, Utrecht)")
    vink(z, "Centrum (wijk, Zwolle)")
    z.gekozen_lijst.item(1).setSelected(True)
    typ(o, z, "Utrecht")
    gezocht(o, z, "Utrecht")
    vink(z, "Utrecht (provincie)")  # bouwt de gekozen lijst opnieuw op
    assert [z.gekozen_lijst.item(i).isSelected() for i in range(3)] == [False, True, False]
    assert z.verwijderen.isEnabled()


# -- herreview 2 #4429 ---------------------------------------------------------------------------------------------


def toets(widget, sleutel, tekst):
    from qgis.PyQt.QtGui import QKeyEvent

    for soort in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
        QCoreApplication.sendEvent(widget, QKeyEvent(soort, sleutel, Qt.KeyboardModifier.NoModifier, tekst))
        QCoreApplication.processEvents()


@pytest.mark.parametrize("leeg", [False, True], ids=["er-blijft-er-een", "lijst-leeg"])
@pytest.mark.parametrize("hoe", ["spatie", "muis"])
def test_verwijderen_met_spatie_of_muis_laat_de_focus_in_de_zoeker(hoe, leeg):
    from qgis.PyQt.QtTest import QTest
    from qgis.PyQt.QtWidgets import QApplication

    o = zoek_opzet()
    v = o.vul_in("Stad", bron=LIJST)
    assert v.aanmaken.isDefault()  # het echte venster, met de standaardknop Aanmaken
    z = zoeker(v)
    typ(o, z, "Centrum")
    gezocht(o, z, "Centrum")
    vink(z, "Centrum (wijk, Utrecht)")
    if not leeg:
        vink(z, "Centrum (wijk, Zwolle)")
    v.activateWindow()
    z.gekozen_lijst.item(z.gekozen_lijst.count() - 1).setSelected(True)
    z.verwijderen.setFocus()
    pomp(lambda: QApplication.focusWidget() is z.verwijderen)
    if hoe == "spatie":
        toets(z.verwijderen, Qt.Key.Key_Space, " ")
    else:
        QTest.mouseClick(z.verwijderen, Qt.MouseButton.LeftButton)
    QCoreApplication.processEvents()
    assert gekozen_teksten(z) == ([] if leeg else ["Centrum (wijk, Utrecht)"])
    for sleutel, tekst in ((Qt.Key.Key_Space, " "), (Qt.Key.Key_Return, "\r"), (Qt.Key.Key_Space, " ")):
        doel = QApplication.focusWidget()
        assert doel is not None and (doel is z or z.isAncestorOf(doel)), doel
        toets(doel, sleutel, tekst)
    wacht(0.3)
    assert o.posts() == [] and v.stand == "invullen" and v.isVisible()
    assert gekozen_teksten(z) == ([] if leeg else ["Centrum (wijk, Utrecht)"])


# -- herreview 3 #4429: geen widget in de zoeker zet zichzelf uit ----------------------------------------------------


def focus_binnen(z):
    from qgis.PyQt.QtWidgets import QApplication

    doel = QApplication.focusWidget()
    return doel is not None and (doel is z or z.isAncestorOf(doel))


def bewaak(v, z, actie, focus=None):
    """Zet de focus in de zoeker (standaard op Verwijderen), doet `actie` en eist dat de focus daarna niet op een
    knop buiten de zoeker ligt (Aanmaken, Annuleren): daar zou een volgende Enter of spatie het project maken."""
    from qgis.PyQt.QtWidgets import QApplication, QPushButton

    v.activateWindow()
    (focus or z.verwijderen).setFocus()
    pomp(lambda: focus_binnen(z))
    actie()
    QCoreApplication.processEvents()
    doel = QApplication.focusWidget()
    assert not (isinstance(doel, QPushButton) and not z.isAncestorOf(doel)), doel


def test_na_elke_actie_in_de_zoeker_blijft_de_focus_van_aanmaken_af():
    o = zoek_opzet()
    v = o.vul_in("Stad", bron=LIJST)
    z = zoeker(v)

    def zoek(term):
        typ(o, z, term)
        gezocht(o, z, term)

    bewaak(v, z, lambda: zoek("Centrum"))  # zoekantwoord
    bewaak(v, z, lambda: vink(z, "Centrum (wijk, Utrecht)"))  # aanvinken
    bewaak(v, z, lambda: vink(z, "Centrum (wijk, Zwolle)"))
    bewaak(v, z, lambda: vink(z, "Centrum (wijk, Zwolle)", aan=False))  # uitvinken
    z.gekozen_lijst.item(0).setSelected(True)
    bewaak(v, z, z.verwijderen.click)  # verwijderen
    bewaak(v, z, lambda: z.soort.setCurrentIndex(z.soort.findData("wijk")))  # soort wisselen
    bewaak(v, z, lambda: zoek("Utrecht"))
    o.dienst.zoek_antwoord = TE_VEEL_ANTWOORD
    bewaak(v, z, lambda: zoek("Utrech"))  # 429
    o.dienst.zoek_antwoord = Response(503, {}, b'{"statusCode":503,"message":"weg"}')
    z._rust_tot = 0.0
    bewaak(v, z, lambda: zoek("Utre"))  # fout
    for widget in (z.treffers, z.gekozen_lijst, z.soort, z.veld):
        bewaak(v, z, lambda: None, focus=widget)
    assert o.posts() == []


def test_een_heropbouw_van_de_gekozen_lijst_met_focus_op_verwijderen_maakt_geen_project():
    from qgis.PyQt.QtWidgets import QApplication

    o = zoek_opzet()
    hengelo = {"type": "woonplaats", "ref": "1735", "label": "Hengelo", "context": None}
    o.dienst.gebieden = [hengelo, CENTRUM]
    v = o.vul_in("Stad", bron=LIJST)
    assert v.aanmaken.isDefault()
    z = zoeker(v)
    typ(o, z, "Hengelo")
    gezocht(o, z, "Hengelo")
    vink(z, "Hengelo (woonplaats)")
    typ(o, z, "Centrum")
    gezocht(o, z, "Centrum")
    vink(z, "Centrum (wijk, Utrecht)")
    z.gekozen_lijst.item(1).setSelected(True)
    v.activateWindow()
    z.verwijderen.setFocus()
    pomp(lambda: QApplication.focusWidget() is z.verwijderen)
    o.dienst.gebieden.append({"type": "woonplaats", "ref": "1093", "label": "Hengelo", "context": None})
    typ(o, z, "Hengelo")  # het antwoord maakt Hengelo dubbel: de gekozen lijst wordt opnieuw opgebouwd
    gezocht(o, z, "Hengelo")
    assert gekozen_teksten(z) == ["Hengelo (woonplaats, 1735)", "Centrum (wijk, Utrecht)"]
    assert focus_binnen(z) and z.verwijderen.isEnabled()
    for sleutel, tekst in ((Qt.Key.Key_Return, "\r"), (Qt.Key.Key_Space, " "), (Qt.Key.Key_Return, "\r")):
        assert focus_binnen(z), QApplication.focusWidget()
        toets(QApplication.focusWidget(), sleutel, tekst)
    wacht(0.3)
    assert o.posts() == [] and v.stand == "invullen"


def test_verwijderen_zonder_selectie_doet_niets_en_staat_aan():
    o = zoek_opzet()
    v = o.vul_in("Stad", bron=LIJST)
    z = zoeker(v)
    assert z.verwijderen.isEnabled()  # ook zonder gekozen gebieden
    typ(o, z, "Centrum")
    gezocht(o, z, "Centrum")
    vink(z, "Centrum (wijk, Utrecht)")
    assert z.verwijderen.isEnabled() and not z.gekozen_lijst.selectedItems()
    bewaak(v, z, z.verwijderen.click)
    toets(z.verwijderen, Qt.Key.Key_Return, "\r")
    toets(z.verwijderen, Qt.Key.Key_Space, " ")
    assert gekozen_teksten(z) == ["Centrum (wijk, Utrecht)"] and z.verwijderen.isEnabled()
    wacht(0.3)
    assert o.posts() == []


# -- core#4742: knop, meldingen en zoekstatus kloppen met de stand ------------------------------------------------


def test_zonder_gekozen_gebied_uit_de_lijst_staat_aanmaken_aan_en_geeft_de_klik_de_melding():
    o = zoek_opzet()
    v = o.vul_in("Stad", bron=LIJST)
    assert v.aanmaken.isEnabled()
    v.aanmaken.click()
    assert v.melding.text() == gz.NIETS_GEKOZEN_MELDING and zichtbaar(v.melding)
    assert o.posts() == [] and v.stand == "invullen"


def test_de_melding_over_het_gebied_gaat_weg_als_de_selectie_verandert():
    gemeenten = laag(wkts=[vierkant(150000, 460000), vierkant(160000, 470000)], selecteer=False)
    o = Opzet()
    v = o.vul_in(bron=1)
    v.aanmaken.click()
    assert v.melding.text() == vorm_uit_qgis.GEEN_SELECTIE.format(laag="Gemeenten")
    gemeenten.selectAll()
    assert v.samenvatting.text() == "Gebied: 2 geselecteerde vlakken uit Gemeenten"
    assert v.melding.text() == "" and not zichtbaar(v.melding)


def test_de_melding_over_het_gebied_gaat_weg_als_er_een_gebied_gekozen_wordt():
    o = zoek_opzet()
    v = o.vul_in("Stad", bron=LIJST)
    z = zoeker(v)
    v.aanmaken.click()
    assert v.melding.text() == gz.NIETS_GEKOZEN_MELDING
    typ(o, z, "Centrum")
    gezocht(o, z, "Centrum")
    assert v.melding.text() == gz.NIETS_GEKOZEN_MELDING  # zoeken alleen verandert het gebied niet
    vink(z, "Centrum (wijk, Zwolle)")
    assert v.melding.text() == "" and not zichtbaar(v.melding)


def test_een_melding_over_de_naam_of_van_de_dienst_blijft_staan_als_het_gebied_verandert():
    gemeenten = laag(wkts=[vierkant(150000, 460000)], selecteer=False)
    o = Opzet()
    v = o.vul_in(naam="", bron=0)
    v.aanmaken.click()
    assert v.melding.text() == np.NAAM_ONTBREEKT
    gemeenten.selectAll()
    v.kies_bron(1)
    assert v.melding.text() == np.NAAM_ONTBREEKT
    v.fout("De dienst weigert dit.")
    gemeenten.removeSelection()
    assert v.melding.text() == "De dienst weigert dit."


def test_bij_een_term_die_lang_genoeg_is_staat_er_meteen_zoeken():
    o = zoek_opzet()
    z = zoeker(o.vul_in(bron=LIJST))
    typ(o, z, "U")
    assert z.status.text() == gz.TYP_VERDER
    typ(o, z, "Utrecht")
    assert z.status.text() == gz.ZOEKEN and zoeken(o) == []  # tijdens de pauze: nog niets verstuurd
    gezocht(o, z, "Utrecht", 1)
    assert z.status.text() == "2 gevonden"


def test_een_andere_soort_kiezen_haalt_de_oude_telling_meteen_weg():
    o = zoek_opzet()
    z = zoeker(o.vul_in(bron=LIJST))
    typ(o, z, "Utrecht")
    gezocht(o, z, "Utrecht", 1)
    assert z.status.text() == "2 gevonden"
    o.voor_typen = 1
    z.soort.setCurrentIndex(z.soort.findData("gemeente"))
    assert z.status.text() == gz.ZOEKEN  # de oude telling is weg; de treffers blijven tot het antwoord er is
    gezocht(o, z, "Utrecht", 2)
    assert getoond(z) == ["Utrecht (gemeente, Utrecht)"] and z.status.text() == "1 gevonden"


def test_tijdens_de_rust_na_een_429_blijft_de_melding_even_wachten_staan(monkeypatch):
    monkeypatch.setattr(gz, "RUST_S", 2)
    o = zoek_opzet()
    o.dienst.zoek_antwoord = TE_VEEL_ANTWOORD
    z = zoeker(o.vul_in(bron=LIJST))
    typ(o, z, "Centrum")
    gezocht(o, z, "Centrum", 1)
    assert z.status.text() == gz.EVEN_WACHTEN
    o.dienst.zoek_antwoord = None
    typ(o, z, "Utrecht")
    assert z.status.text() == gz.EVEN_WACHTEN  # er wordt nu niet gezocht: "Zoeken…" zou niet kloppen
    gezocht(o, z, "Utrecht", 2)
    assert z.status.text() == "2 gevonden"


def test_na_een_weggehaalde_laag_toont_de_keuzelijst_geen_laag_tot_de_gebruiker_kiest():
    gemeenten = laag(wkts=[vierkant(150000, 460000)])
    andere = laag(wkts=[vierkant(160000, 470000)], naam="Andere")
    o = Opzet()
    v = o.vul_in(bron=1)
    bron = v.bronnen[1]
    bron.kies_laag(gemeenten)
    QgsProject.instance().removeMapLayer(gemeenten.id())
    QCoreApplication.processEvents()
    assert bron.laag() is None and bron._lijst.currentText() == ""
    assert v.samenvatting.text() == "Gebied: " + venster_mod.LAAG_WEG.format(laag="Gemeenten")
    assert not v.aanmaken.isEnabled()
    andere.removeSelection()
    andere.selectAll()  # een selectie elders kiest niet stil een laag: de gebruiker kiest zelf opnieuw
    assert bron.laag() is None and not v.aanmaken.isEnabled()
    # De gebruiker kiest in de lijst: de lege regel verdwijnt en de laag geldt.
    lijst = bron._lijst
    lijst.setCurrentIndex(lijst.findText("Andere"))
    lijst.activated.emit(lijst.currentIndex())
    assert bron.laag() is andere and v.aanmaken.isEnabled()
    assert v.samenvatting.text() == "Gebied: 1 geselecteerd vlak uit Andere"
    assert lijst.findText("") == -1  # geen lege regel meer


def test_de_lege_regel_kiezen_na_een_weggehaalde_laag_houdt_aanmaken_uit():
    gemeenten = laag(wkts=[vierkant(150000, 460000)])
    laag(wkts=[vierkant(160000, 470000)], naam="Andere")
    o = Opzet()
    v = o.vul_in(bron=1)
    bron = v.bronnen[1]
    bron.kies_laag(gemeenten)
    QgsProject.instance().removeMapLayer(gemeenten.id())
    QCoreApplication.processEvents()
    lijst = bron._lijst
    lijst.activated.emit(lijst.currentIndex())  # de lege regel nog eens aanklikken
    assert bron.laag() is None and not v.aanmaken.isEnabled()
    assert v.samenvatting.text() == "Gebied: " + venster_mod.LAAG_WEG.format(laag="Gemeenten")


def test_een_zoekresultaat_met_gelijknamige_gebieden_laat_de_melding_staan():
    """Gezien in QGIS 3.44 op macOS: treffers met dezelfde naam geven een signaal (de regel "Gebied:" kan er codes
    bij krijgen), maar zonder gekozen gebied verandert er niets aan wat Aanmaken zou versturen."""
    o = zoek_opzet()
    o.dienst.gebieden = [
        {"type": "woonplaats", "ref": "1735", "label": "Hengelo", "context": None},
        {"type": "woonplaats", "ref": "1093", "label": "Hengelo", "context": None},
    ]
    v = o.vul_in("Stad", bron=LIJST)
    z = zoeker(v)
    v.aanmaken.click()
    assert v.melding.text() == gz.NIETS_GEKOZEN_MELDING
    typ(o, z, "Hengelo")
    gezocht(o, z, "Hengelo")
    assert getoond(z) == ["Hengelo (woonplaats, 1735)", "Hengelo (woonplaats, 1093)"]
    assert v.melding.text() == gz.NIETS_GEKOZEN_MELDING and zichtbaar(v.melding)
    vink(z, "Hengelo (woonplaats, 1735)")
    assert v.melding.text() == ""
