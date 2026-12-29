# SPDX-License-Identifier: GPL-2.0-or-later
import threading
import time

import pytest
from fakes import FakeTokens, json_response
from qgis.core import QgsProject, QgsRectangle, QgsVectorLayer
from qgis.PyQt.QtCore import QCoreApplication, QEvent, Qt
from qgis.PyQt.QtWidgets import QWidget

from motomo import config
from motomo.api.client import ApiClient
from motomo.auth.oauth import Session
from motomo.ui import projects_tab
from motomo.ui.dock import MotomoDock
from motomo.ui.projects_tab import ProjectsTab

PID = "6f1c1d6a-0000-4000-8000-000000000001"
ZONDER = "6f1c1d6a-0000-4000-8000-000000000002"
BASIS = f"{config.API_URL}/org-catalog"
POLYGOON = {"type": "Polygon", "coordinates": [[[5.0, 52.0], [5.2, 52.0], [5.2, 52.2], [5.0, 52.2], [5.0, 52.0]]]}


def project(id=PID, naam="Utrecht", soort="areas", vorm=True, entiteiten=("pand", "perceel"), werkgebied=False):
    return {
        "id": id,
        "name": naam,
        "area": {"kind": soort},
        "shape": {"key": "k", "areaKm2": 1.0, "fixedAt": "2026-12-01T00:00:00Z"} if vorm else None,
        "entities": list(entiteiten),
        "level": "wijzigen",
        "workArea": werkgebied,
        "description": None,
    }


def stand(**kw):
    return {"filled": True, "updatedAt": "2026-12-10T08:00:00Z", "rows": 1200, "bytes": 1, "failed": False, **kw}


PROJECTEN = [project(werkgebied=True), project(ZONDER, "Heel NL", "none", False, ("pand",))]
ENTITEITEN = [
    {
        "entity": "pand",
        "known": True,
        "refresh": "auto",
        "title": "Pand",
        "source": {"id": "bag", "title": "BAG"},
        "projectIds": [PID, ZONDER],
        "table": "pand",
        "state": stand(),
        "aspects": [
            {
                "aspect": "gebruiksdoel",
                "refresh": "auto",
                "title": "Gebruiksdoel",
                "state": stand(rows=None, failed=True),
            }
        ],
    },
    {"entity": "perceel", "known": True, "refresh": "auto", "aspects": [], "projectIds": [PID]},
]
LEVERT = {"state": "delivering", "databaseId": "db1"}


class Routes:
    """Antwoordt op de catalogusroutes en onthoudt welke url's op welke thread binnenkwamen."""

    def __init__(self, **antwoorden):
        self.antwoorden = {
            "/projects": json_response(200, PROJECTEN),
            "/entities": json_response(200, ENTITEITEN),
            "/delivery": json_response(200, LEVERT),
            f"/projects/{PID}/shape": json_response(200, {"key": "k", "geometry": POLYGOON}),
        }
        for sleutel, waarde in antwoorden.items():
            self.antwoorden["/" + sleutel.replace("__", "/")] = waarde
        self.calls = []
        self.threads = []

    def request(self, method, url, headers, body, timeout_s=30):
        self.calls.append(url)
        self.threads.append(threading.current_thread())
        assert url.startswith(BASIS), url
        antwoord = self.antwoorden.get(url[len(BASIS) :])
        if antwoord is None:
            return json_response(404, {"statusCode": 404, "message": "niet gevonden"})
        if callable(antwoord):
            antwoord = antwoord()
        if isinstance(antwoord, Exception):
            raise antwoord
        return antwoord


def pomp(voorwaarde, seconden=5):
    einde = time.monotonic() + seconden
    while time.monotonic() < einde:
        QCoreApplication.processEvents()
        if voorwaarde():
            return
        time.sleep(0.01)
    raise AssertionError("voorwaarde niet bereikt")


OPEN_TABS = []  # elke tab uit Opzet; `tabs_sluiten` sluit ze na de test


@pytest.fixture(autouse=True)
def tabs_sluiten():
    """Een tab hangt aan de signalen van QgsProject.instance(); na de test sluiten zodat hij niet doorleeft."""
    yield
    while OPEN_TABS:
        tab = OPEN_TABS.pop()
        try:
            tab.sluit()
        except RuntimeError:  # het C++-object is al weg
            pass


class Opzet:
    def __init__(self, routes=None, ingelogd=True):
        self.routes = routes or Routes()
        self.ingelogd = ingelogd
        self.meldingen = []
        self.geopend = []
        self.inlogklikken = 0
        self.catalogus = []
        self.zoom = []
        self.ouder = QWidget()
        self.tab = ProjectsTab(
            ApiClient(self.routes, FakeTokens("t")),
            self.meldingen.append,
            ingelogd=lambda: self.ingelogd,
            inloggen=self._inloggen,
            in_catalogus=self.catalogus.append,
            toon_op_kaart=self.zoom.append,
            open_url=self.geopend.append,
            parent=self.ouder,
        )
        OPEN_TABS.append(self.tab)
        self.tab.sessie_bijgewerkt()

    def _inloggen(self):
        self.inlogklikken += 1

    def laad(self):
        self.ouder.show()
        pomp(lambda: not self.tab.bezig and self.tab.boom.topLevelItemCount() > 0)

    def projecten(self):
        return [self.tab.boom.topLevelItem(i) for i in range(self.tab.boom.topLevelItemCount())]

    def kies(self, nummer):
        self.tab.boom.setCurrentItem(self.projecten()[nummer])


@pytest.fixture(autouse=True)
def schone_kaart():
    QgsProject.instance().removeAllMapLayers()
    yield
    QgsProject.instance().removeAllMapLayers()


def gebiedslagen():
    return [la for la in QgsProject.instance().mapLayers().values() if la.customProperty(projects_tab.EIGENSCHAP)]


# -- niet ingelogd ---------------------------------------------------------------------------------------


def test_niet_ingelogd_toont_alleen_de_uitleg_en_de_knoppen_en_vraagt_niets():
    o = Opzet(ingelogd=False)
    o.ouder.show()
    QCoreApplication.processEvents()
    assert not o.tab.uitleg.isHidden() and "Log in" in o.tab.uitleg.text()
    assert not o.tab.inloggen.isHidden() and not o.tab.toegang.isHidden()
    assert not o.tab.boom.isVisible() and not o.tab.vernieuwen_knop.isVisible()
    assert o.routes.calls == []
    o.tab.vernieuwen()
    assert o.routes.calls == []


def test_de_knoppen_van_een_uitgelogd_tabblad_loggen_in_en_vragen_toegang_aan():
    o = Opzet(ingelogd=False)
    o.tab.inloggen.click()
    assert o.inlogklikken == 1
    o.tab.toegang.click()
    assert o.geopend == [config.REQUEST_MAILTO]


# -- laden en tonen --------------------------------------------------------------------------------------


def test_het_tabblad_laadt_bij_inloggen_op_een_werkthread_ook_zonder_getoond_te_worden():
    o = Opzet()
    pomp(lambda: not o.tab.bezig and o.tab.boom.topLevelItemCount() > 0)
    assert not o.tab.isVisible()
    o.laad()
    assert len(o.routes.calls) == 3  # tonen laadt niet nog eens
    assert o.routes.calls[:3] == [f"{BASIS}/projects", f"{BASIS}/entities", f"{BASIS}/delivery"]
    assert o.routes.threads and all(t is not threading.main_thread() for t in o.routes.threads)


def test_de_boom_toont_projecten_met_werkgebied_entiteiten_en_stand():
    o = Opzet()
    o.laad()
    utrecht, heel = o.projecten()
    assert (utrecht.text(0), utrecht.text(1)) == ("Utrecht", "werkgebied")
    assert (heel.text(0), heel.text(1)) == ("Heel NL", "")
    pand, perceel = (utrecht.child(i) for i in range(2))
    # Bij het gekozen project staat op een gevulde entiteit de knop "Toevoegen"; de stand staat dan in de tooltip.
    assert (pand.text(0), pand.toolTip(1)) == ("Pand", "gevuld, 1.200 rijen")
    assert (heel.child(0).text(0), heel.child(0).text(1)) == ("Pand", "gevuld, 1.200 rijen")
    assert (perceel.text(0), perceel.text(1)) == ("perceel", "nog geen tabel")
    assert (pand.child(0).text(0), pand.child(0).text(1)) == ("Gebruiksdoel", "fout bij het vullen")
    assert o.tab.levering.isHidden()


@pytest.mark.parametrize(
    "reden, tekst",
    [
        ("no-database", "Je organisatie heeft nog geen gehoste database. Lagen laden kan daarom niet."),
        ("no-right", "Je abonnement levert geen catalogus."),
        ("organization-off", "Je organisatie staat uit."),
    ],
)
def test_not_delivering_toont_per_reden_een_regel_en_de_projecten_blijven(reden, tekst):
    o = Opzet(Routes(delivery=json_response(200, {"state": "not-delivering", "reason": reden})))
    o.laad()
    assert not o.tab.levering.isHidden()
    assert o.tab.levering.text() == tekst
    assert len(o.projecten()) == 2


def test_waiting_toont_een_eigen_regel():
    levering = {"state": "waiting", "reason": "does-not-fit", "databaseId": "db1", "estimateGb": 3, "sizeGb": 2}
    o = Opzet(Routes(delivery=json_response(200, levering)))
    o.laad()
    assert "past nog niet" in o.tab.levering.text()


def test_geen_projecten_zegt_dat():
    o = Opzet(Routes(projects=json_response(200, [])))
    o.ouder.show()
    pomp(lambda: o.tab.status.text() == projects_tab.GEEN_PROJECTEN)
    assert o.tab.boom.topLevelItemCount() == 0


def test_in_catalogus_krijgt_de_entiteiten_van_de_catalogus_na_het_laden():
    o = Opzet()
    o.laad()
    assert o.catalogus == [frozenset({"pand", "perceel"})]


# -- fouten ----------------------------------------------------------------------------------------------


def test_een_fout_komt_als_melding_en_laat_de_boom_staan():
    o = Opzet(Routes())
    o.laad()
    o.routes.antwoorden["/projects"] = json_response(503, {"statusCode": 503, "message": "Even geduld."})
    o.tab.vernieuwen()
    pomp(lambda: o.meldingen)
    assert o.meldingen == ["Even geduld."]
    assert len(o.projecten()) == 2
    assert not o.tab.bezig


def test_geen_verbinding_geeft_een_melding_geen_traceback():
    o = Opzet(Routes(projects=ConnectionError("boem")))
    o.ouder.show()
    pomp(lambda: o.meldingen)
    assert o.meldingen == ["Geen verbinding met motomo."]
    assert not o.tab.bezig


def test_een_onverwachte_fout_geeft_een_algemene_melding(monkeypatch):
    def stuk(client):
        raise ValueError("kapot")

    monkeypatch.setattr(projects_tab.catalog, "projects", stuk)
    o = Opzet()
    o.ouder.show()
    pomp(lambda: o.meldingen)
    assert o.meldingen == [projects_tab.ONVERWACHT]


@pytest.mark.parametrize(
    "code, woorden",
    [("NO_DATABASE", "gehoste database"), ("DB_UNAVAILABLE", "bereikbaar"), ("NO_DB_LOGIN", "eigen login")],
)
def test_weigeringen_met_een_code_krijgen_een_eigen_uitleg_in_de_melding(code, woorden):
    antwoord = json_response(404, {"statusCode": 404, "code": code, "message": "tekst van de server"})
    o = Opzet(Routes(entities=antwoord))
    o.ouder.show()
    pomp(lambda: o.meldingen)
    assert woorden in o.meldingen[0] and o.meldingen[0] != "tekst van de server"


def test_het_antwoord_van_een_oudere_aanvraag_overschrijft_de_boom_niet():
    poort = threading.Event()
    eerste = {"ja": True}

    def projecten():
        if eerste.pop("ja", False):
            poort.wait(5)
            return json_response(200, [project(PID, "Oud")])
        return json_response(200, [project(PID, "Nieuw")])

    o = Opzet(Routes(projects=projecten))
    o.ouder.show()
    pomp(lambda: len(o.routes.calls) >= 1)  # de eerste hangt
    o.tab.vernieuwen()
    pomp(lambda: [i.text(0) for i in o.projecten()] == ["Nieuw"])
    poort.set()
    pomp(lambda: not o.tab._beheer.taken)
    assert [i.text(0) for i in o.projecten()] == ["Nieuw"]
    assert o.meldingen == []


# -- sessie ----------------------------------------------------------------------------------------------


def test_inloggen_laadt_een_verversing_van_het_token_niet_en_uitloggen_ruimt_op():
    o = Opzet(ingelogd=False)
    o.ouder.show()
    QCoreApplication.processEvents()
    assert o.routes.calls == []
    o.ingelogd = True
    o.tab.sessie_bijgewerkt()
    pomp(lambda: o.tab.boom.topLevelItemCount() == 2 and not o.tab.bezig)
    aanroepen = len(o.routes.calls)
    o.tab.sessie_bijgewerkt()  # een verversing van het token: zelfde toestand
    QCoreApplication.processEvents()
    assert len(o.routes.calls) == aanroepen
    assert not o.tab.uitleg.isVisible() and o.tab.boom.isVisible()
    o.ingelogd = False
    o.tab.sessie_bijgewerkt()
    assert o.tab.boom.topLevelItemCount() == 0
    assert o.tab.uitleg.isVisible() and o.tab.boom.isHidden()
    assert o.catalogus[-1] == frozenset()


def test_uitloggen_tijdens_het_laden_laat_het_antwoord_vervallen():
    poort = threading.Event()

    def projecten():
        poort.wait(5)
        return json_response(200, PROJECTEN)

    o = Opzet(Routes(projects=projecten))
    o.ouder.show()
    pomp(lambda: len(o.routes.calls) == 1)
    o.ingelogd = False
    o.tab.sessie_bijgewerkt()
    poort.set()
    pomp(lambda: not o.tab._beheer.taken)
    assert o.tab.boom.topLevelItemCount() == 0
    assert o.meldingen == []
    assert o.catalogus == [frozenset()]


def test_annuleren_laat_de_late_terugroep_vervallen_en_laadt_opnieuw_bij_tonen():
    poort = threading.Event()
    eerste = {"ja": True}

    def projecten():
        if eerste.pop("ja", False):
            poort.wait(5)
        return json_response(200, PROJECTEN)

    o = Opzet(Routes(projects=projecten))
    o.ouder.show()
    pomp(lambda: len(o.routes.calls) == 1)
    o.tab.annuleer()
    poort.set()
    pomp(lambda: not o.tab._beheer.taken)
    assert o.tab.boom.topLevelItemCount() == 0 and not o.tab.bezig
    o.ouder.hide()
    o.ouder.show()
    pomp(lambda: o.tab.boom.topLevelItemCount() == 2)


def test_na_sluiten_raakt_een_late_terugroep_het_tabblad_niet_meer():
    poort = threading.Event()

    def projecten():
        poort.wait(5)
        return json_response(503, {"statusCode": 503, "message": "Even geduld."})

    o = Opzet(Routes(projects=projecten))
    o.ouder.show()
    pomp(lambda: len(o.routes.calls) == 1)
    o.tab.sluit()
    o.tab.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    poort.set()
    pomp(lambda: not o.tab._beheer.taken)
    assert o.meldingen == []


# -- gebied ----------------------------------------------------------------------------------------------


def test_toon_gebied_zet_een_geheugenlaag_en_zoomt_erheen():
    o = Opzet()
    o.laad()
    o.kies(0)
    assert o.tab.toon_gebied.isEnabled()
    n = len(o.routes.calls)
    o.tab.toon_gebied.click()
    pomp(lambda: gebiedslagen())
    [laag] = gebiedslagen()
    assert laag.name() == "motomo: gebied Utrecht"
    assert laag.providerType() == "memory"
    assert laag.crs().authid() == "EPSG:4326"
    assert laag.featureCount() == 1
    assert QgsProject.instance().mapLayer(laag.id()) is laag
    [extent] = o.zoom
    assert isinstance(extent, QgsRectangle)
    assert extent.contains(QgsRectangle(5.0, 52.0, 5.2, 52.2))
    assert o.routes.calls[n:] == [f"{BASIS}/projects/{PID}/shape"]
    assert o.routes.threads[-1] is not threading.main_thread()


def test_een_tweede_klik_hergebruikt_de_eigen_laag_en_laat_een_laag_van_de_gebruiker_staan():
    eigen = QgsVectorLayer("Point?crs=EPSG:4326", "motomo: gebied Utrecht", "memory")  # zelfde naam, geen eigenschap
    QgsProject.instance().addMapLayer(eigen)
    o = Opzet()
    o.laad()
    o.kies(0)
    o.tab.toon_gebied.click()
    pomp(lambda: len(o.zoom) == 1)
    [eerste] = gebiedslagen()
    o.tab.toon_gebied.click()
    pomp(lambda: len(o.zoom) == 2)
    [tweede] = gebiedslagen()
    assert tweede.id() == eerste.id()
    assert tweede.featureCount() == 1
    assert QgsProject.instance().mapLayer(eigen.id()) is eigen
    assert len(QgsProject.instance().mapLayers()) == 2


def test_een_tweede_klik_laat_de_naam_die_de_gebruiker_gaf_staan():
    o = Opzet()
    o.laad()
    o.kies(0)
    o.tab.toon_gebied.click()
    pomp(lambda: len(o.zoom) == 1)
    [laag] = gebiedslagen()
    laag.setName("Mijn werkgebied")
    o.tab.toon_gebied.click()
    pomp(lambda: len(o.zoom) == 2)
    assert gebiedslagen()[0].name() == "Mijn werkgebied"


def test_een_project_zonder_gebied_is_uitgegrijsd_met_uitleg():
    o = Opzet()
    o.laad()
    o.kies(1)
    assert not o.tab.toon_gebied.isEnabled()
    assert o.tab.toon_gebied.toolTip() == "Dit project heeft geen gebied"
    o.tab.toon_gebied.click()
    QCoreApplication.processEvents()
    assert o.zoom == [] and gebiedslagen() == []
    o.kies(0)
    assert o.tab.toon_gebied.isEnabled() and o.tab.toon_gebied.toolTip() == ""


def test_zonder_gekozen_project_zijn_de_knoppen_uitgegrijsd():
    o = Opzet()
    o.laad()
    o.tab.boom.clearSelection()
    o.tab.boom.setCurrentItem(None)
    assert not o.tab.toon_gebied.isEnabled() and not o.tab.gebied_aanpassen.isEnabled()


def test_een_entiteit_kiezen_telt_als_het_project_kiezen():
    o = Opzet()
    o.laad()
    o.tab.boom.setCurrentItem(o.projecten()[1].child(0))
    assert not o.tab.toon_gebied.isEnabled()  # het project zonder gebied
    o.tab.boom.setCurrentItem(o.projecten()[0].child(0).child(0))  # een aspect
    assert o.tab.toon_gebied.isEnabled()


def test_shape_not_found_geeft_een_melding_en_geen_laag():
    antwoord = json_response(404, {"code": "shape_not_found", "message": "Dit project heeft geen vorm om te tekenen."})
    o = Opzet(Routes(**{f"projects__{PID}__shape": antwoord}))
    o.laad()
    o.kies(0)
    o.tab.toon_gebied.click()
    pomp(lambda: o.meldingen)
    assert o.meldingen == [projects_tab.GEEN_GEBIED_MELDING]
    assert gebiedslagen() == [] and o.zoom == []
    pomp(lambda: o.tab.toon_gebied.isEnabled())


def test_een_netwerkfout_bij_het_gebied_is_een_melding():
    o = Opzet(Routes(**{f"projects__{PID}__shape": ConnectionError("boem")}))
    o.laad()
    o.kies(0)
    o.tab.toon_gebied.click()
    pomp(lambda: o.meldingen)
    assert o.meldingen == ["Geen verbinding met motomo."]


def test_een_onbruikbare_geometrie_is_een_melding_en_geen_laag():
    kapot = json_response(200, {"key": "k", "geometry": {"type": "Point", "coordinates": [1, 2]}})
    o = Opzet(Routes(**{f"projects__{PID}__shape": kapot}))
    o.laad()
    o.kies(0)
    o.tab.toon_gebied.click()
    pomp(lambda: o.meldingen)
    assert o.meldingen == [projects_tab.ONVERWACHT_GEBIED]
    assert gebiedslagen() == []


def test_gebied_aanpassen_opent_de_projectpagina_op_motomo_nl():
    o = Opzet()
    o.laad()
    o.kies(0)
    o.tab.gebied_aanpassen.click()
    assert o.geopend == [f"https://motomo.nl/mijn-data/projecten/{PID}"]
    assert o.tab.gebied_aanpassen.text() == "Gebied aanpassen op motomo.nl"


def test_zoom_naar_wgs84_zet_het_kaartbeeld_om_naar_het_crs_van_de_kaart():
    from qgis.core import QgsCoordinateReferenceSystem
    from qgis.gui import QgsMapCanvas

    kaart = QgsMapCanvas()
    kaart.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:28992"))
    projects_tab.zoom_naar_wgs84(kaart, QgsRectangle(5.0, 52.0, 5.2, 52.2))
    ext = kaart.extent()
    assert 100_000 < ext.xMinimum() < ext.xMaximum() < 200_000  # RD-coördinaten rond Utrecht
    assert 400_000 < ext.yMinimum() < ext.yMaximum() < 600_000


# -- in het dock -----------------------------------------------------------------------------------------


class FakeSession:
    def __init__(self):
        self.huidig = None
        self.on_logged_out = None
        self.on_session_changed = None

    def session(self):
        return self.huidig

    def has_stored_session(self):
        return False

    def refresh(self):
        return False

    def logout(self):
        self.huidig = None


class HervattendeSessie(FakeSession):
    """Een bewaarde sessie die bij het opstarten stil wordt hervat, zoals OAuthSession dat doet."""

    def has_stored_session(self):
        return True

    def refresh(self):
        self.huidig = Session("t", time.time() + 3600, "Gemeente Utrecht", "Mila")
        if self.on_session_changed is not None:
            self.on_session_changed()
        return True


def dock_opzet(iface, routes=None, sessie=None):
    routes = routes or Routes()
    sessie = sessie or FakeSession()
    dock = MotomoDock(sessie, ApiClient(routes, FakeTokens("t")), lambda tekst: None, parent=iface.mainWindow())
    iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, dock)
    return dock, sessie, routes


def test_het_tabblad_staat_na_het_register_en_zet_het_label_in_je_catalogus_aan_en_uit(iface):
    dock, sessie, routes = dock_opzet(iface)
    assert [dock.tabs.tabText(i) for i in range(dock.tabs.count())] == ["Register", "Mijn projecten", "Stijlen"]
    # Een register met één entiteit "pand", zonder netwerk.
    from motomo.api.records import Record

    dock.register._toevoegen(Record("pand", "Pand", "", (), None, None, (), None))
    dock.register._toevoegen(Record("kerk", "Kerk", "", (), None, None, (), None))
    rij = lambda i: dock.register.lijst.itemWidget(dock.register.lijst.item(i))  # noqa: E731
    assert rij(0).in_catalogus.isHidden() and rij(1).in_catalogus.isHidden()

    iface.mainWindow().show()
    dock.tabs.setCurrentWidget(dock.projecten)
    sessie.huidig = Session("t", time.time() + 3600, "Gemeente Utrecht", "Mila")
    dock.login.sessie_gewijzigd.emit()
    pomp(lambda: dock.projecten.boom.topLevelItemCount() == 2 and not dock.projecten.bezig)
    assert not rij(0).in_catalogus.isHidden()  # pand zit in de catalogus
    assert rij(1).in_catalogus.isHidden()  # kerk niet

    sessie.logout()
    dock.login.sessie_gewijzigd.emit()
    assert rij(0).in_catalogus.isHidden()
    assert dock.projecten.boom.topLevelItemCount() == 0
    dock.shutdown()
    iface.mainWindow().hide()


def test_het_sluiten_van_het_dock_annuleert_de_taken_van_de_tabbladen(iface):
    from qgis.PyQt.QtGui import QCloseEvent

    dock, sessie, routes = dock_opzet(iface)
    nummers = (dock.register._volgnummer, dock.projecten._volgnummer)
    sessie.huidig = Session("t", time.time() + 3600, "Gemeente Utrecht", "Mila")
    dock.stijlen.vernieuwen()
    assert dock.stijlen.bezig and dock.stijlen._beheer.taken
    dock.closeEvent(QCloseEvent())
    assert dock.register._volgnummer == nummers[0] + 1
    assert dock.projecten._volgnummer == nummers[1] + 1
    assert not dock.stijlen.bezig
    pomp(lambda: not dock.stijlen._beheer.taken)
    dock.shutdown()
    assert dock.register._beheer.gesloten and dock.projecten._beheer.gesloten and dock.stijlen._beheer.gesloten


def _register_met_twee_records(dock):
    from motomo.api.records import Record

    dock.register._toevoegen(Record("pand", "Pand", "", (), None, None, (), None))
    dock.register._toevoegen(Record("kerk", "Kerk", "", (), None, None, (), None))
    return lambda i: dock.register.lijst.itemWidget(dock.register.lijst.item(i))


def test_inloggen_vanaf_het_register_zet_het_label_zonder_mijn_projecten_te_openen(iface):
    dock, sessie, routes = dock_opzet(iface)
    rij = _register_met_twee_records(dock)
    iface.mainWindow().show()
    assert dock.tabs.currentWidget() is dock.register  # het Register blijft het actieve tabblad
    sessie.huidig = Session("t", time.time() + 3600, "Gemeente Utrecht", "Mila")
    dock.login.sessie_gewijzigd.emit()
    pomp(lambda: not rij(0).in_catalogus.isHidden())
    assert rij(1).in_catalogus.isHidden()
    assert dock.tabs.currentWidget() is dock.register
    dock.shutdown()
    iface.mainWindow().hide()


def test_een_stil_hervatte_sessie_zet_het_label_zonder_mijn_projecten_te_openen(iface):
    iface.mainWindow().show()
    dock, sessie, routes = dock_opzet(iface, sessie=HervattendeSessie())
    rij = _register_met_twee_records(dock)
    pomp(lambda: not rij(0).in_catalogus.isHidden())
    assert rij(1).in_catalogus.isHidden()
    assert dock.tabs.currentWidget() is dock.register
    dock.shutdown()
    iface.mainWindow().hide()
