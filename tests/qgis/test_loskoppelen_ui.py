# SPDX-License-Identifier: GPL-2.0-or-later
"""Mijn projecten: "Loskoppelen…" bij een entiteit (#4428), tegen een nagebootste dienst die zich gedraagt zoals de code
van motomo (tests/unit/nepdienst.py): de echte OAuthSession, het echte Schrijfrecht en de echte SchrijfActie.

Eerst de voorvertoning, dan de bevestiging met wat die gaf, dan de DELETE; daarna ververst het tabblad."""

from __future__ import annotations

import json
import threading
import time
from urllib.parse import unquote

import pytest
from nepdienst import LEESSCOPES, NepDienst
from qgis.PyQt import sip
from qgis.PyQt.QtCore import QCoreApplication, QEvent, Qt
from qgis.PyQt.QtWidgets import QMessageBox, QWidget

from motomo import config
from motomo.api.client import ApiClient
from motomo.api.errors import ApiError
from motomo.api.transport import Response
from motomo.auth.oauth import OAuthSession
from motomo.auth.schrijfrecht import Schrijfrecht
from motomo.core import loskoppelen
from motomo.ui import projects_tab
from motomo.ui.projects_tab import ProjectsTab
from motomo.ui.schrijven import GEANNULEERD

A = "6f1c1d6a-0000-4000-8000-00000000000a"
B = "6f1c1d6a-0000-4000-8000-00000000000b"
C = "6f1c1d6a-0000-4000-8000-00000000000c"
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


def project(id, naam, level="wijzigen", entiteiten=()):
    return {
        "id": id,
        "name": naam,
        "area": {"kind": "areas"},
        "shape": None,
        "entities": list(entiteiten),
        "level": level,
        "workArea": False,
        "description": None,
    }


def entiteit(naam, titel, projecten):
    return {
        "entity": naam,
        "known": True,
        "refresh": "auto",
        "title": titel,
        "table": naam,
        "aspects": [],
        "projectIds": list(projecten),
        "state": {"filled": True, "updatedAt": "2026-12-10T08:00:00Z", "rows": 10, "bytes": 1, "failed": False},
    }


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
    """Onthoudt op welke thread elke aanroep binnenkwam; `stil_na_verzenden`: de DELETE komt aan, maar er komt geen
    antwoord terug."""

    def __init__(self):
        super().__init__()
        self.draden: list[tuple[str, threading.Thread]] = []
        self.stil_na_verzenden = False

    def request(self, method, url, headers, body, timeout_s=30):
        self.draden.append((method, threading.current_thread()))
        antwoord = super().request(method, url, headers, body, timeout_s)
        if method == "DELETE" and self.stil_na_verzenden:
            raise ApiError(0, None, "Geen verbinding met motomo.")
        return antwoord


OPZETTEN: list = []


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
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QCoreApplication.processEvents()


class Opzet:
    """Alpha (wijzigen) heeft pand en perceel, Beta (zien) perceel, Gamma (wijzigen) perceel: pand verlaat de
    catalogus als het uit Alpha gaat, perceel niet."""

    def __init__(self, scopes=SCHRIJFSCOPES, schrijfrecht=True):
        OPZETTEN.append(self)
        self.dienst = DraadDienst()
        cid = self.dienst.registreer_bestaand(scopes=SCHRIJFSCOPES)
        rt = self.dienst.geef_refresh_token(cid, scopes)
        self.store = MemoryStore({"client_id": cid, "port": self.dienst.poorten[cid], "refresh_token": rt})
        self.sessie = OAuthSession(self.dienst, self.store, self.dienst)
        self.ingelogd = True
        assert self.sessie.access_token()
        self.dienst.projecten = [
            project(A, "Alpha", entiteiten=("pand", "perceel")),
            project(B, "Beta", level="zien", entiteiten=("perceel",)),
            project(C, "Gamma", entiteiten=("perceel",)),
        ]
        self.dienst.entiteiten = [entiteit("pand", "Pand", [A]), entiteit("perceel", "Perceel", [A, B, C])]
        self.meldingen: list[str] = []
        self.successen: list[str] = []
        self.ouder = QWidget()
        self.tab = ProjectsTab(
            ApiClient(self.dienst, self.sessie),
            self.meldingen.append,
            ingelogd=lambda: self.ingelogd,
            succes=self.successen.append,
            parent=self.ouder,
            schrijfrecht=Schrijfrecht(self.sessie) if schrijfrecht else None,
        )
        self.tab.sessie_bijgewerkt()
        pomp(lambda: self.tab.boom.topLevelItemCount() == 3 and not self.tab.bezig)

    def kies(self, projectnaam, titel=None):
        for i in range(self.tab.boom.topLevelItemCount()):
            item = self.tab.boom.topLevelItem(i)
            if item.text(0) != projectnaam:
                continue
            if titel is None:
                self.tab.boom.setCurrentItem(item)
                return item
            for j in range(item.childCount()):
                if item.child(j).text(0) == titel:
                    self.tab.boom.setCurrentItem(item.child(j))
                    return item.child(j)
        raise AssertionError(f"{projectnaam}/{titel} niet in de boom")

    def kinderen(self, projectnaam):
        for i in range(self.tab.boom.topLevelItemCount()):
            item = self.tab.boom.topLevelItem(i)
            if item.text(0) == projectnaam:
                return [item.child(j).text(0) for j in range(item.childCount())]
        return None

    def open_venster(self, projectnaam="Alpha", titel="Pand"):
        self.kies(projectnaam, titel)
        self.tab.loskoppelen.click()
        pomp(lambda: self.tab.los_venster is not None or self.tab.los_stand == "rust")
        return self.tab.los_venster

    def deletes(self):
        return [url for methode, url in self.dienst.aanroepen if methode == "DELETE"]

    def voorvertoningen(self):
        return [url for methode, url in self.dienst.aanroepen if methode == "GET" and url.endswith("/leaving")]


def knop(box, tekst):
    [gevonden] = [k for k in box.buttons() if k.text() == tekst]
    return gevonden


def zichtbaar(widget):
    return not widget.isHidden()


# -- de knop ------------------------------------------------------------------------------------------------------


def test_de_knop_staat_er_alleen_bij_een_gekozen_entiteit():
    o = Opzet()
    o.kies("Alpha")
    assert not zichtbaar(o.tab.loskoppelen)
    o.kies("Alpha", "Pand")
    assert zichtbaar(o.tab.loskoppelen) and o.tab.loskoppelen.isEnabled()
    assert "Pand" in o.tab.loskoppelen.toolTip() and "Alpha" in o.tab.loskoppelen.toolTip()


def test_in_een_project_waarop_je_alleen_mag_zien_is_de_knop_uit_met_uitleg():
    o = Opzet()
    o.kies("Beta", "Perceel")
    assert zichtbaar(o.tab.loskoppelen)
    assert not o.tab.loskoppelen.isEnabled()
    assert o.tab.loskoppelen.toolTip() == projects_tab.NIET_WIJZIGEN_TIP


def test_zonder_schrijfrecht_of_uitgelogd_geen_knop():
    o = Opzet(schrijfrecht=False)
    o.kies("Alpha", "Pand")
    assert not zichtbaar(o.tab.loskoppelen)
    p = Opzet()
    p.kies("Alpha", "Pand")
    p.ingelogd = False
    p.tab.sessie_bijgewerkt()
    assert not zichtbaar(p.tab.loskoppelen)


# -- voorvertoning en bevestiging ---------------------------------------------------------------------------------


def test_loskoppelen_toont_eerst_wat_de_catalogus_verlaat_en_koppelt_na_bevestigen_los_buiten_de_hoofdthread():
    o = Opzet()
    o.dienst.draden.clear()  # het hervatten van de sessie bij het opzetten liep op de hoofdthread
    box = o.open_venster("Alpha", "Pand")
    assert box is not None
    assert o.deletes() == []  # eerst alleen de voorvertoning
    assert o.voorvertoningen() == [f"{config.API_URL}/org-catalog/projects/{A}/entities/pand/leaving"]
    assert "Pand" in box.text() and "Alpha" in box.text()
    assert "Pand (pand)" in box.informativeText() and "collega" in box.informativeText()
    assert box.defaultButton() is knop(box, "Annuleren")
    assert box.icon() == QMessageBox.Icon.Warning
    knop(box, "Loskoppelen").click()
    pomp(lambda: o.tab.los_stand == "rust" and not o.tab.bezig and o.kinderen("Alpha") == ["Perceel"])
    assert o.deletes() == [f"{config.API_URL}/org-catalog/projects/{A}/entities/pand?confirmed=true"]
    assert o.dienst.losgekoppeld == [(A, "pand", True)]
    assert o.successen == [loskoppelen.GELUKT.format(entiteit="Pand", project="Alpha")]
    assert o.meldingen == []
    hoofd = threading.main_thread()
    assert [m for m, d in o.dienst.draden if d is hoofd] == []  # al het netwerk buiten de hoofdthread


def test_een_entiteit_die_een_ander_project_houdt_gaat_zonder_bevestiging_van_vertrek():
    o = Opzet()
    box = o.open_venster("Alpha", "Perceel")
    assert box is not None
    assert box.informativeText().replace("<p>", "").replace("</p>", "") == loskoppelen.BLIJFT
    assert box.icon() == QMessageBox.Icon.Question
    knop(box, "Loskoppelen").click()
    pomp(lambda: o.tab.los_stand == "rust" and not o.tab.bezig and o.kinderen("Alpha") == ["Pand"])
    assert o.deletes() == [f"{config.API_URL}/org-catalog/projects/{A}/entities/perceel"]
    assert o.kinderen("Gamma") == ["Perceel"]


def test_annuleren_in_de_bevestiging_koppelt_niets_los():
    o = Opzet()
    box = o.open_venster()
    knop(box, "Annuleren").click()
    pomp(lambda: o.tab.los_stand == "rust")
    wacht(0.2)
    assert o.deletes() == [] and o.dienst.losgekoppeld == []
    assert o.tab.loskoppelen.isEnabled()


def test_escape_is_annuleren():
    o = Opzet()
    box = o.open_venster()
    box.reject()
    pomp(lambda: o.tab.los_stand == "rust")
    wacht(0.2)
    assert o.deletes() == []


@pytest.mark.parametrize(
    "antwoord",
    [
        Response(500, {}, b'{"statusCode":500,"message":"Internal server error"}'),
        Response(302, {"location": "https://elders.example/x"}, b'{"entities": []}'),
        Response(200, {}, b'{"iets": "anders"}'),
    ],
)
def test_zonder_bruikbare_voorvertoning_geen_bevestiging_en_geen_loskoppeling(antwoord):
    o = Opzet()
    o.dienst.voorvertoning_antwoord = antwoord
    assert o.open_venster() is None
    wacht(0.2)
    assert o.deletes() == []
    assert o.meldingen == [loskoppelen.VOORVERTONING_ONBRUIKBAAR]
    assert o.tab.loskoppelen.isEnabled()


def test_een_weigering_op_de_voorvertoning_toont_de_tekst_van_de_dienst():
    o = Opzet()
    o.dienst.projecten[0]["level"] = "zien"  # de rechten veranderden sinds het laden
    assert o.open_venster() is None
    assert o.meldingen == ["Je mag dit project niet wijzigen. Er is niets losgekoppeld."]
    assert o.deletes() == []


def test_twee_keer_klikken_geeft_een_voorvertoning():
    o = Opzet()
    o.kies("Alpha", "Pand")
    o.tab.loskoppelen.click()
    o.tab._loskoppelen()
    pomp(lambda: o.tab.los_venster is not None)
    assert len(o.voorvertoningen()) == 1
    assert not o.tab.loskoppelen.isEnabled()


# -- na het loskoppelen -------------------------------------------------------------------------------------------


def test_veranderde_de_stand_intussen_dan_weigert_de_dienst_en_ververst_het_tabblad():
    o = Opzet()
    box = o.open_venster("Alpha", "Perceel")  # nu houden Beta en Gamma hem nog

    def anderen_halen_hem_weg():
        for p in o.dienst.projecten[1:]:
            p["entities"].remove("perceel")

    o.dienst.bij_los = anderen_halen_hem_weg
    knop(box, "Loskoppelen").click()
    pomp(lambda: o.tab.los_stand == "rust" and not o.tab.bezig and o.meldingen)
    assert o.deletes() == [f"{config.API_URL}/org-catalog/projects/{A}/entities/perceel"]  # zonder confirmed
    assert o.dienst.losgekoppeld == []
    assert o.meldingen == [loskoppelen.VERANDERD.format(lijst="perceel")]
    assert o.successen == []
    pomp(lambda: o.kinderen("Beta") == [] and not o.tab.bezig)  # verversd met de stand van de dienst


@pytest.mark.parametrize(
    "antwoord,verwacht",
    [
        (
            Response(403, {}, b'{"statusCode":403,"message":"Forbidden resource","error":"Forbidden"}'),
            loskoppelen.EIGEN_ZIN[403] + " Er is niets gewijzigd.",
        ),
        (
            Response(
                404, {}, b'{"statusCode":404,"error":"Not Found","code":"PROJECT_NOT_FOUND","message":"Project weg."}'
            ),
            "Project weg. Er is niets gewijzigd.",
        ),
    ],
)
def test_een_weigering_toont_nederlandse_tekst_en_ververst(antwoord, verwacht):
    o = Opzet()
    o.dienst.los_antwoord = antwoord
    knop(o.open_venster(), "Loskoppelen").click()
    pomp(lambda: o.tab.los_stand == "rust" and o.meldingen)
    assert o.meldingen == [verwacht]
    assert o.successen == []
    pomp(lambda: not o.tab.bezig)
    assert o.kinderen("Alpha") == ["Pand", "Perceel"]


@pytest.mark.parametrize(
    "antwoord",
    [Response(307, {"location": "https://elders.example/x"}, b""), Response(200, {}, b'{"ok":true}')],
)
def test_een_omleiding_of_een_ander_antwoord_is_niet_zeker_en_ververst(antwoord):
    o = Opzet()
    o.dienst.los_antwoord = antwoord
    knop(o.open_venster(), "Loskoppelen").click()
    pomp(lambda: o.tab.los_stand == "rust" and o.meldingen)
    assert o.meldingen == [loskoppelen.ONZEKER]
    assert o.successen == []
    pomp(lambda: not o.tab.bezig)
    laden = len([u for m, u in o.dienst.aanroepen if m == "GET" and u.endswith("/projects")])
    assert laden == 2  # het laden bij het begin en het verversen na de onzekere uitkomst


def test_geen_antwoord_na_verzenden_is_niet_zeker_en_toont_de_stand_van_de_dienst():
    o = Opzet()
    o.dienst.stil_na_verzenden = True
    knop(o.open_venster(), "Loskoppelen").click()
    pomp(lambda: o.tab.los_stand == "rust" and o.meldingen)
    assert o.meldingen == [loskoppelen.ONZEKER]
    pomp(lambda: o.kinderen("Alpha") == ["Perceel"] and not o.tab.bezig)  # de dienst koppelde hem wel los


def test_zonder_schrijfscope_vraagt_het_toestemming_en_herhaalt_een_keer():
    o = Opzet(scopes=LEESSCOPES)
    knop(o.open_venster(), "Loskoppelen").click()
    pomp(lambda: o.tab._schrijven._vraag.venster is not None)
    knop(o.tab._schrijven._vraag.venster, "Doorgaan").click()
    pomp(lambda: o.tab.los_stand == "rust" and o.successen, seconden=20)
    assert o.dienst.losgekoppeld == [(A, "pand", True)]
    assert len(o.dienst.browser_urls) == 1 and "catalog:write" in unquote(o.dienst.browser_urls[0])


def test_annuleren_in_het_toestemmingsvenster_koppelt_niets_los():
    o = Opzet(scopes=LEESSCOPES)
    knop(o.open_venster(), "Loskoppelen").click()
    pomp(lambda: o.tab._schrijven._vraag.venster is not None)
    knop(o.tab._schrijven._vraag.venster, "Annuleren").click()
    pomp(lambda: o.tab.los_stand == "rust" and o.meldingen)
    assert o.meldingen == [GEANNULEERD]
    assert o.deletes() == [] and o.dienst.browser_urls == []


# -- afbreken -----------------------------------------------------------------------------------------------------


def test_annuleren_van_het_tabblad_sluit_een_open_bevestiging_zonder_loskoppelen():
    o = Opzet()
    box = o.open_venster()
    o.tab.annuleer()  # het dock gaat dicht
    assert o.tab.los_venster is None and o.tab.los_stand == "rust"
    assert not box.isVisible()
    wacht(0.2)
    assert o.deletes() == []


def test_uitloggen_met_een_open_bevestiging_koppelt_niets_los():
    o = Opzet()
    o.open_venster()
    o.ingelogd = False
    o.tab.sessie_bijgewerkt()
    wacht(0.2)
    assert o.tab.los_venster is None and o.deletes() == []


def test_annuleren_tijdens_het_loskoppelen_meldt_niets_en_ververst_bij_het_volgende_tonen():
    o = Opzet()
    o.dienst.los_vertraging_s = 0.5
    knop(o.open_venster(), "Loskoppelen").click()
    wacht(0.1)
    o.tab.annuleer()
    wacht(1.0)
    assert o.successen == [] and o.meldingen == []
    assert o.tab._ververs_bij_tonen is True
    o.ouder.show()  # het dock weer open
    pomp(lambda: o.kinderen("Alpha") == ["Perceel"] and not o.tab.bezig)
    assert o.tab._ververs_bij_tonen is False


def test_sluiten_tijdens_het_loskoppelen_geeft_geen_crash_en_geen_terugroep():
    o = Opzet()
    o.dienst.los_vertraging_s = 0.5
    knop(o.open_venster(), "Loskoppelen").click()
    wacht(0.1)
    o.tab.sluit()
    o.ouder.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    wacht(1.0)
    assert o.successen == [] and o.meldingen == []


def test_geen_token_in_een_tekst():
    o = Opzet()
    o.dienst.los_antwoord = Response(403, {}, b'{"statusCode":403,"message":"Forbidden resource"}')
    box = o.open_venster()
    teksten = [box.text(), box.informativeText(), o.tab.loskoppelen.toolTip()]
    knop(box, "Loskoppelen").click()
    pomp(lambda: o.tab.los_stand == "rust" and o.meldingen)
    token = o.sessie.access_token()
    assert token and not any(token in t for t in [*teksten, *o.meldingen, *o.successen])


def test_een_titel_van_de_dienst_wordt_nooit_als_html_getoond():
    o = Opzet()
    o.dienst.entiteiten[0]["title"] = "<b>Pand</b>"
    o.tab.vernieuwen()
    pomp(lambda: not o.tab.bezig)
    box = o.open_venster("Alpha", "<b>Pand</b>")
    assert box.textFormat() == Qt.TextFormat.PlainText
    assert "&lt;b&gt;Pand&lt;/b&gt; (pand)" in box.informativeText()


def test_in_het_dock_heeft_mijn_projecten_de_knop(iface):
    from motomo.ui.dock import MotomoDock

    o = Opzet()
    dock = MotomoDock(o.sessie, ApiClient(o.dienst, o.sessie), lambda tekst: None, parent=iface.mainWindow())
    iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, dock)
    try:
        pomp(lambda: dock.projecten.boom.topLevelItemCount() == 3 and not dock.projecten.bezig)
        alpha = dock.projecten.boom.topLevelItem(0)
        dock.projecten.boom.setCurrentItem(alpha.child(0))
        assert zichtbaar(dock.projecten.loskoppelen) and dock.projecten.loskoppelen.isEnabled()
    finally:
        dock.shutdown()


@pytest.mark.parametrize("lijst", [["perceel"], ["pand", "perceel"]])
def test_een_voorvertoning_die_iets_anders_noemt_dan_de_gekozen_entiteit_is_onbruikbaar(lijst):
    o = Opzet()
    o.dienst.voorvertoning_antwoord = Response(200, {}, json.dumps({"entities": lijst}).encode())
    assert o.open_venster("Alpha", "Pand") is None
    pomp(lambda: o.tab.los_stand == "rust" and not o.tab.bezig)
    assert o.deletes() == []
    assert o.meldingen == [loskoppelen.VOORVERTONING_ONBRUIKBAAR]
    laden = len([u for m, u in o.dienst.aanroepen if m == "GET" and u.endswith("/projects")])
    assert laden == 2  # de stand opnieuw opgehaald
    o.kies("Alpha", "Pand")
    assert o.tab.loskoppelen.isEnabled()


def test_een_fout_bij_het_tonen_van_de_bevestiging_laat_de_knop_niet_uit(monkeypatch):
    def kapot(*_):
        raise RuntimeError("kapot")

    monkeypatch.setattr(projects_tab, "los_venster", kapot)
    o = Opzet()
    assert o.open_venster() is None
    pomp(lambda: o.tab.los_stand == "rust")
    o.kies("Alpha", "Pand")
    assert o.tab.loskoppelen.isEnabled()
    assert o.meldingen == [loskoppelen.MISLUKT_IN_PLUGIN] and o.deletes() == []


def test_een_fout_bij_het_starten_van_het_loskoppelen_laat_de_knop_niet_uit():
    o = Opzet()
    box = o.open_venster()

    def kapot(*_):
        raise RuntimeError("kapot")

    o.tab._schrijven.start = kapot
    knop(box, "Loskoppelen").click()
    pomp(lambda: o.tab.los_stand == "rust")
    o.kies("Alpha", "Pand")
    assert o.tab.loskoppelen.isEnabled()
    assert o.meldingen == [loskoppelen.MISLUKT_IN_PLUGIN] and o.deletes() == []
