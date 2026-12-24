# SPDX-License-Identifier: GPL-2.0-or-later
"""Register: "Voeg toe aan project…" (#4425), tegen een nagebootste dienst die zich gedraagt zoals de code van motomo
(tests/unit/nepdienst.py): de echte OAuthSession, het echte Schrijfrecht en de echte SchrijfActie."""

from __future__ import annotations

import json
import threading
import time
from urllib.parse import unquote

import pytest
from nepdienst import LEESSCOPES, NepDienst
from qgis.PyQt import sip
from qgis.PyQt.QtCore import QCoreApplication, QEvent, QEventLoop, Qt
from qgis.PyQt.QtWidgets import QWidget

from motomo import config
from motomo.api import links
from motomo.api.client import ApiClient
from motomo.api.errors import ApiError
from motomo.api.records import Record
from motomo.api.transport import Response
from motomo.auth.oauth import OAuthSession
from motomo.auth.schrijfrecht import Schrijfrecht
from motomo.core import toevoegen
from motomo.ui import toevoeg_paneel
from motomo.ui.register_tab import RegisterTab
from motomo.ui.schrijven import GEANNULEERD

A = "6f1c1d6a-0000-4000-8000-00000000000a"
B = "6f1c1d6a-0000-4000-8000-00000000000b"
C = "6f1c1d6a-0000-4000-8000-00000000000c"
W = "6f1c1d6a-0000-4000-8000-00000000000f"
SCHRIJFSCOPES = LEESSCOPES + " catalog:write"
VOL = (
    "Deze wijziging past niet in je database: 9,5 GB van 10 GB is in gebruik. Kies meer opslag op de pagina "
    "Abonnement: https://motomo.example/abonnement, of haal iets uit je catalogus. Wat er al staat blijft verversen."
)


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


def project(id, naam, level="wijzigen", entiteiten=(), werkgebied=False):
    return {
        "id": id,
        "name": naam,
        "area": {"kind": "areas"},
        "shape": None,
        "entities": list(entiteiten),
        "level": level,
        "workArea": werkgebied,
        "description": None,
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
    """Onthoudt op welke thread elke aanroep binnenkwam; `stil_na_verzenden`: de PUT komt aan, maar er komt geen
    antwoord terug (zoals een tijdslimiet nadat het verzoek weg was)."""

    def __init__(self):
        super().__init__()
        self.draden: list[tuple[str, threading.Thread]] = []
        self.stil_na_verzenden = False

    def request(self, method, url, headers, body, timeout_s=30):
        self.draden.append((method, threading.current_thread()))
        antwoord = super().request(method, url, headers, body, timeout_s)
        if method == "PUT" and self.stil_na_verzenden:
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
    def __init__(self, scopes=SCHRIJFSCOPES, ingelogd=True, projecten=None):
        OPZETTEN.append(self)
        self.dienst = DraadDienst()
        cid = self.dienst.registreer_bestaand(scopes=SCHRIJFSCOPES)
        rt = self.dienst.geef_refresh_token(cid, scopes)
        self.store = MemoryStore({"client_id": cid, "port": self.dienst.poorten[cid], "refresh_token": rt})
        self.sessie = OAuthSession(self.dienst, self.store, self.dienst)
        self.ingelogd = ingelogd
        if ingelogd:
            assert self.sessie.access_token()  # hervat de sessie, zoals de plugin bij het opstarten
        self.dienst.projecten = (
            projecten
            if projecten is not None
            else [
                project(W, "Werk", werkgebied=True),
                project(A, "Alpha"),
                project(B, "Beta", level="zien"),
                project(C, "Gamma", entiteiten=("pand",)),
            ]
        )
        self.wijzigingen = []
        self.geopend = []
        self.meldingen = []
        self.ouder = QWidget()
        self.tab = RegisterTab(
            ApiClient(self.dienst, self.sessie),
            self.meldingen.append,
            open_url=self.geopend.append,
            vertraging_ms=10,
            parent=self.ouder,
            ingelogd=lambda: self.ingelogd,
            schrijfrecht=Schrijfrecht(self.sessie),
            na_wijziging=lambda: self.wijzigingen.append(1),
        )

    def rij(self, id="pand", titel="Pand", collection="entiteiten", **record):
        self.tab._toevoegen(Record(id, titel, "", (), None, None, (), None, **record), collection)
        return self.tab.lijst.itemWidget(self.tab.lijst.item(self.tab.lijst.count() - 1))

    def paneel(self, rij):
        rij.uitklap.setChecked(True)
        assert rij.toevoeg is not None
        return rij.toevoeg

    def kiezen(self, rij):
        paneel = self.paneel(rij)
        paneel.knop.click()
        pomp(lambda: paneel.stand != "laden")
        return paneel

    def puts(self):
        return [url for methode, url in self.dienst.aanroepen if methode == "PUT"]


def keuzes(paneel):
    return [paneel.keuze.itemText(i) for i in range(paneel.keuze.count())]


def kies(paneel, label):
    paneel.keuze.setCurrentIndex(keuzes(paneel).index(label))


def zichtbaar(widget):
    return not widget.isHidden()


# -- de knop ------------------------------------------------------------------------------------------------------


def test_zonder_inloggen_geen_knop_en_zonder_metadata_geen_pijltje():
    o = Opzet(ingelogd=False)
    rij = o.rij()
    assert rij.uitklap.isHidden()
    met_metadata = o.rij("perceel", "Perceel", license="CC0-1.0")
    met_metadata.uitklap.setChecked(True)
    assert met_metadata.toevoeg is None or met_metadata.toevoeg.isHidden()


def test_ingelogd_bij_een_entiteit_de_knop_maar_niet_bij_een_bron_of_een_naam_die_geen_entiteit_kan_zijn():
    o = Opzet()
    paneel = o.paneel(o.rij())
    assert zichtbaar(paneel) and zichtbaar(paneel.knop) and paneel.knop.text() == "Voeg toe aan project…"
    bron = o.rij("bag", "BAG", collection="bronnen", license="CC0-1.0")
    bron.uitklap.setChecked(True)
    assert bron.toevoeg is None
    vreemd = o.rij("Pand Groot", "Vreemd", license="CC0-1.0")
    vreemd.uitklap.setChecked(True)
    assert vreemd.toevoeg is None


def test_de_knop_volgt_in_en_uitloggen():
    o = Opzet()
    o.ingelogd = False
    rij = o.rij()
    assert rij.uitklap.isHidden()
    o.ingelogd = True
    o.tab.sessie_bijgewerkt()
    assert zichtbaar(rij.uitklap)
    paneel = o.paneel(rij)
    paneel.knop.click()
    pomp(lambda: paneel.stand == "kiezen")
    o.ingelogd = False
    o.tab.sessie_bijgewerkt()
    assert rij.uitklap.isHidden() and not rij.uitklap.isChecked()
    assert paneel.isHidden() and paneel.stand == "rust"


# -- de keuze -------------------------------------------------------------------------------------------------


def test_de_keuzelijst_toont_alleen_projecten_waarop_je_mag_wijzigen_en_waar_hij_nog_niet_in_zit():
    o = Opzet()
    paneel = o.kiezen(o.rij())
    assert paneel.stand == "kiezen"
    assert keuzes(paneel) == ["Werk (werkgebied)", "Alpha"]
    assert o.puts() == []  # kiezen schrijft niets


def test_zonder_project_met_wijzigen_een_melding_met_een_link_naar_motomo():
    o = Opzet(projecten=[project(B, "Beta", level="zien")])
    paneel = o.kiezen(o.rij())
    assert paneel.stand == "rust"
    assert paneel.tekst.text() == toevoegen.GEEN_PROJECT
    assert zichtbaar(paneel.motomo) and paneel.keuze.isHidden()
    paneel.motomo.click()
    assert o.geopend == [links.projecten_url()]


def test_al_in_elk_project_met_wijzigen_zegt_dat_in_plaats_van_een_lege_keuze():
    o = Opzet(projecten=[project(A, "Alpha", entiteiten=("pand",)), project(B, "Beta", level="zien")])
    paneel = o.kiezen(o.rij())
    assert paneel.stand == "rust"
    assert paneel.tekst.text() == toevoegen.OVERAL_AL
    assert paneel.keuze.isHidden() and paneel.keuze.count() == 0


def test_annuleren_van_de_keuze_schrijft_niets():
    o = Opzet()
    paneel = o.kiezen(o.rij())
    paneel.terug.click()
    assert paneel.stand == "rust" and zichtbaar(paneel.knop)
    wacht(0.1)
    assert o.puts() == []


# -- toevoegen ------------------------------------------------------------------------------------------------


def test_toevoegen_koppelt_buiten_de_hoofdthread_en_toont_meteen_in_je_catalogus():
    o = Opzet()
    rij = o.rij()
    paneel = o.kiezen(rij)
    kies(paneel, "Alpha")
    assert rij.in_catalogus.isHidden()
    paneel.bevestig.click()
    pomp(lambda: paneel.stand == "rust")
    assert o.dienst.toevoegingen == [(A, "pand")]
    assert o.puts() == [f"{config.API_URL}/org-catalog/projects/{A}/entities/pand"]
    [draad] = [d for methode, d in o.dienst.draden if methode == "PUT"]
    assert draad is not threading.main_thread()
    assert zichtbaar(rij.in_catalogus)  # zonder verversen
    assert o.wijzigingen == [1]  # Mijn projecten haalt de stand op
    assert paneel.tekst.text() == toevoegen.gelukt_tekst(_project(A, "Alpha"))
    assert zichtbaar(paneel.aspecten)
    paneel.aspecten.click()
    assert o.geopend == [links.entiteit_url("pand")]
    assert zichtbaar(paneel.knop) and paneel.knop.isEnabled()  # nog een project kan


def _project(id, naam):
    from motomo.api.catalog import Project

    return Project(id, naam, "areas", False, (), False, None, "wijzigen")


def test_dubbelklikken_of_twee_keer_starten_geeft_een_aanroep():
    o = Opzet()
    o.dienst.toevoeg_vertraging_s = 0.4
    paneel = o.kiezen(o.rij())
    tweede = o.kiezen(o.rij())  # hetzelfde item nog eens in de lijst
    paneel.bevestig.click()
    paneel.bevestig.click()
    paneel.knop.click()
    tweede.bevestig.click()
    assert tweede.tekst.text() == toevoeg_paneel.AL_BEZIG and tweede.stand == "kiezen"
    pomp(lambda: paneel.stand == "rust")
    wacht(0.2)
    assert len(o.puts()) == 1


def test_een_weigering_van_het_abonnement_toont_de_tekst_van_de_dienst_en_de_knop_naar_het_abonnement():
    o = Opzet()
    o.dienst.toevoeg_antwoord = Response(
        402,
        {"content-type": "application/json"},
        json.dumps({"statusCode": 402, "code": "DATABASE_FULL", "message": VOL}).encode(),
    )
    rij = o.rij()
    paneel = o.kiezen(rij)
    paneel.bevestig.click()
    pomp(lambda: paneel.stand == "rust")
    assert paneel.tekst.text() == VOL + " Er is niets gewijzigd."
    assert zichtbaar(paneel.abonnement) and paneel.aspecten.isHidden()
    paneel.abonnement.click()
    assert o.geopend == [links.abonnement_url()]
    assert rij.in_catalogus.isHidden() and o.wijzigingen == []


def test_402_zonder_code_herkent_de_plugin_aan_de_status():
    o = Opzet()
    o.dienst.toevoeg_antwoord = Response(402, {}, json.dumps({"statusCode": 402, "message": VOL}).encode())
    paneel = o.kiezen(o.rij())
    paneel.bevestig.click()
    pomp(lambda: paneel.stand == "rust")
    assert zichtbaar(paneel.abonnement)


@pytest.mark.parametrize(
    "status,lichaam,verwacht",
    [
        (
            409,
            {"code": "IETS", "message": "Iemand wijzigde dit net."},
            "Iemand wijzigde dit net. Er is niets gewijzigd.",
        ),
        (
            404,
            {"statusCode": 404, "code": "PROJECT_NOT_FOUND", "message": "Project niet gevonden.", "error": "Not Found"},
            "Project niet gevonden. Er is niets gewijzigd.",
        ),
        (
            404,
            {"statusCode": 404, "message": "Not Found"},
            "Dit project of deze entiteit bestaat niet (meer). Er is niets gewijzigd.",
        ),
    ],
)
def test_een_andere_weigering_toont_de_tekst_van_de_dienst_nooit_json_of_engels(status, lichaam, verwacht):
    o = Opzet()
    o.dienst.toevoeg_antwoord = Response(status, {}, json.dumps(lichaam).encode())
    rij = o.rij()
    paneel = o.kiezen(rij)
    paneel.bevestig.click()
    pomp(lambda: paneel.stand == "rust")
    assert paneel.tekst.text() == verwacht
    assert paneel.abonnement.isHidden() and paneel.aspecten.isHidden()
    assert rij.in_catalogus.isHidden() and o.wijzigingen == []


def test_een_project_waarop_je_niet_meer_mag_wijzigen_geeft_de_tekst_van_de_dienst():
    o = Opzet()
    paneel = o.kiezen(o.rij())
    kies(paneel, "Alpha")
    o.dienst.projecten[1]["level"] = "zien"  # intussen in de web-app veranderd
    paneel.bevestig.click()
    pomp(lambda: paneel.stand == "rust")
    assert paneel.tekst.text() == "Je mag dit project niet wijzigen. Er is niets gewijzigd."
    assert o.dienst.toevoegingen == []


def test_zonder_schrijfrecht_vraagt_de_actie_toestemming_en_herhaalt_een_keer():
    o = Opzet(scopes=LEESSCOPES)
    rij = o.rij()
    paneel = o.kiezen(rij)
    kies(paneel, "Alpha")
    paneel.bevestig.click()
    pomp(lambda: o.tab._schrijven._vraag.venster is not None)
    box = o.tab._schrijven._vraag.venster
    [doorgaan] = [k for k in box.buttons() if k.text() == "Doorgaan"]
    doorgaan.click()
    pomp(lambda: paneel.stand == "rust", seconden=20)
    assert o.dienst.toevoegingen == [(A, "pand")]
    assert len(o.dienst.browser_urls) == 1
    assert "catalog:write" in unquote(o.dienst.browser_urls[0])
    assert paneel.tekst.text().startswith("Toegevoegd aan Alpha.")
    assert zichtbaar(rij.in_catalogus)


def test_annuleren_in_het_toestemmingsvenster_wijzigt_niets():
    o = Opzet(scopes=LEESSCOPES)
    rij = o.rij()
    paneel = o.kiezen(rij)
    paneel.bevestig.click()
    pomp(lambda: o.tab._schrijven._vraag.venster is not None)
    box = o.tab._schrijven._vraag.venster
    [annuleren] = [k for k in box.buttons() if k.text() == "Annuleren"]
    annuleren.click()
    pomp(lambda: paneel.stand == "rust")
    assert paneel.tekst.text() == GEANNULEERD
    assert o.puts() == [] and o.dienst.browser_urls == []
    assert rij.in_catalogus.isHidden() and o.wijzigingen == []


def test_geen_antwoord_na_verzenden_zegt_dat_het_niet_zeker_is_en_ververst():
    o = Opzet()
    o.dienst.stil_na_verzenden = True
    rij = o.rij()
    paneel = o.kiezen(rij)
    paneel.bevestig.click()
    pomp(lambda: paneel.stand == "rust")
    assert paneel.tekst.text() == toevoegen.ONZEKER
    assert "Toegevoegd" not in paneel.tekst.text()
    assert o.wijzigingen == [1]
    assert rij.in_catalogus.isHidden()  # de dienst zegt het bij het verversen, niet de plugin


def test_annuleren_van_het_tabblad_tijdens_het_toevoegen_meldt_geen_succes_en_ververst_bij_het_volgende_tonen():
    o = Opzet()
    o.dienst.toevoeg_vertraging_s = 0.5
    rij = o.rij()
    paneel = o.kiezen(rij)
    paneel.bevestig.click()
    wacht(0.1)
    o.tab.annuleer()  # het dock gaat dicht
    assert paneel.tekst.text() == toevoeg_paneel.AFGEBROKEN
    assert o.tab.schrijf_bezig is False
    wacht(1.0)
    assert "Toegevoegd" not in paneel.tekst.text()
    assert rij.in_catalogus.isHidden() and o.wijzigingen == []
    o.ouder.show()  # het dock weer open
    pomp(lambda: o.wijzigingen == [1])


def test_sluiten_tijdens_het_toevoegen_geeft_geen_crash_en_geen_terugroep():
    o = Opzet()
    o.dienst.toevoeg_vertraging_s = 0.5
    paneel = o.kiezen(o.rij())
    paneel.bevestig.click()
    wacht(0.1)
    o.tab.sluit()  # de plugin wordt uitgeladen
    o.ouder.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    wacht(1.0)
    assert o.wijzigingen == []


def test_een_nieuwe_zoekopdracht_tijdens_het_toevoegen_raakt_de_oude_regel_niet():
    o = Opzet()
    o.dienst.toevoeg_vertraging_s = 0.4
    paneel = o.kiezen(o.rij())
    paneel.bevestig.click()
    o.tab.lijst.clear()  # de regels zijn weg
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    nieuw = o.rij()
    pomp(lambda: o.wijzigingen == [1])
    assert zichtbaar(nieuw.in_catalogus)
    assert o.tab.schrijf_bezig is False


def test_geen_token_in_een_tekst_van_het_paneel():
    o = Opzet()
    token = o.sessie.access_token()
    o.dienst.stil_na_verzenden = True
    paneel = o.kiezen(o.rij())
    paneel.bevestig.click()
    pomp(lambda: paneel.stand == "rust")
    teksten = [paneel.tekst.text(), *(w.toolTip() for w in paneel.findChildren(QWidget)), *o.meldingen]
    assert token and not any(token in t for t in teksten)


# -- Mijn projecten -------------------------------------------------------------------------------------------


def test_na_toevoegen_toont_mijn_projecten_de_entiteit_met_de_stand_van_de_vulling(iface):
    from motomo.ui.dock import MotomoDock

    o = Opzet()
    dock = MotomoDock(o.sessie, ApiClient(o.dienst, o.sessie), lambda tekst: None, parent=iface.mainWindow())
    iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, dock)
    try:
        pomp(lambda: dock.projecten.boom.topLevelItemCount() == 4 and not dock.projecten.bezig)
        dock.register._toevoegen(Record("pand", "Pand", "", (), None, None, (), None), "entiteiten")
        rij = dock.register.lijst.itemWidget(dock.register.lijst.item(0))
        rij.uitklap.setChecked(True)
        paneel = rij.toevoeg
        paneel.knop.click()
        pomp(lambda: paneel.stand == "kiezen")
        kies(paneel, "Alpha")
        paneel.bevestig.click()
        pomp(lambda: paneel.stand == "rust")
        assert zichtbaar(rij.in_catalogus)

        def alpha_kinderen():
            for i in range(dock.projecten.boom.topLevelItemCount()):
                item = dock.projecten.boom.topLevelItem(i)
                if item.text(0) == "Alpha":
                    return [(item.child(j).text(0), item.child(j).text(1)) for j in range(item.childCount())]
            return []

        pomp(lambda: alpha_kinderen() == [("Pand", "wacht op vulling")] and not dock.projecten.bezig)
        assert zichtbaar(rij.in_catalogus)  # het verversen houdt het label
    finally:
        dock.shutdown()


def test_een_uitkomst_na_het_leegmaken_van_de_lijst_maar_voor_het_opruimen_van_de_regel_geeft_geen_crash():
    o = Opzet()
    o.dienst.toevoeg_vertraging_s = 0.3
    rij = o.rij()
    paneel = o.kiezen(rij)
    paneel.bevestig.click()
    o.tab.lijst.clear()  # de regel is nog niet opgeruimd (deleteLater), het item wel
    einde = time.monotonic() + 2
    while not o.wijzigingen and time.monotonic() < einde:
        QCoreApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
        time.sleep(0.01)
    assert o.wijzigingen == [1]


# -- herstelronde 1 -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "antwoord",
    [Response(307, {"location": "https://elders.example/"}, b""), Response(200, {}, b"{}")],
)
def test_een_omleiding_of_een_leeg_antwoord_is_niet_gelukt_maar_onzeker(antwoord):
    o = Opzet()
    o.dienst.toevoeg_antwoord = antwoord
    rij = o.rij()
    paneel = o.kiezen(rij)
    paneel.bevestig.click()
    pomp(lambda: paneel.stand == "rust")
    assert paneel.tekst.text() == toevoegen.ONZEKER
    assert rij.in_catalogus.isHidden() and o.wijzigingen == [1]
    assert paneel.aspecten.isHidden()


def test_uitloggen_tijdens_het_toevoegen_laat_geen_in_je_catalogus_achter():
    o = Opzet()
    o.dienst.toevoeg_vertraging_s = 0.5
    rij = o.rij()
    paneel = o.kiezen(rij)
    paneel.bevestig.click()
    wacht(0.1)
    o.ingelogd = False
    o.tab.sessie_bijgewerkt()
    assert o.tab.schrijf_bezig is False
    wacht(1.0)
    assert rij.in_catalogus.isHidden()
    assert o.wijzigingen == []
    assert "Toegevoegd" not in paneel.tekst.text()


def test_een_schrijfactie_zonder_uitkomst_is_onzeker_en_ververst():
    """SchrijfActie meldt NietUitgevoerd(ACTIE_AFGEBROKEN) als de taak zonder uitkomst stopte (schrijven.py)."""
    from motomo.auth.schrijfrecht import ACTIE_AFGEBROKEN, NietUitgevoerd

    o = Opzet()
    o.tab._schrijven.start = lambda naam, aanroep, klaar: klaar(NietUitgevoerd(ACTIE_AFGEBROKEN), None)
    rij = o.rij()
    paneel = o.kiezen(rij)
    paneel.bevestig.click()
    assert paneel.tekst.text() == toevoegen.AFGEBROKEN
    assert o.wijzigingen == [1] and rij.in_catalogus.isHidden()
    assert o.tab.schrijf_bezig is False


def test_het_dock_weer_openen_op_mijn_projecten_ververst_na_een_afgebroken_toevoeging(iface):
    from motomo.ui.dock import MotomoDock

    o = Opzet()
    iface.mainWindow().show()
    dock = MotomoDock(o.sessie, ApiClient(o.dienst, o.sessie), lambda tekst: None, parent=iface.mainWindow())
    iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, dock)
    try:
        pomp(lambda: dock.projecten.boom.topLevelItemCount() == 4 and not dock.projecten.bezig)
        dock.register._toevoegen(Record("pand", "Pand", "", (), None, None, (), None), "entiteiten")
        rij = dock.register.lijst.itemWidget(dock.register.lijst.item(0))
        rij.uitklap.setChecked(True)
        paneel = rij.toevoeg
        paneel.knop.click()
        pomp(lambda: paneel.stand == "kiezen")
        kies(paneel, "Alpha")
        o.dienst.toevoeg_vertraging_s = 0.4
        paneel.bevestig.click()
        wacht(0.1)
        dock.close()
        wacht(0.8)  # de PUT is intussen bij de dienst aangekomen; het dock weet het niet
        assert o.dienst.toevoegingen == [(A, "pand")]
        dock.tabs.setCurrentWidget(dock.projecten)
        dock.show()

        def alpha():
            for i in range(dock.projecten.boom.topLevelItemCount()):
                item = dock.projecten.boom.topLevelItem(i)
                if item.text(0) == "Alpha":
                    return [item.child(j).text(0) for j in range(item.childCount())]
            return []

        pomp(lambda: alpha() == ["Pand"] and not dock.projecten.bezig)
    finally:
        dock.shutdown()
        iface.mainWindow().hide()
