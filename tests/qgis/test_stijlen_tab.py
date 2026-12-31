# SPDX-License-Identifier: GPL-2.0-or-later
"""Het tabblad Stijlen: de stijlen per laag uit de database van de organisatie."""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest
from fakes import FakeTokens, json_response
from qgis.core import Qgis, QgsApplication, QgsProject
from qgis.PyQt.QtCore import QCoreApplication, Qt
from test_layers import (
    ANDER,
    PAND,
    PID,
    auth_configuratie,  # noqa: F401 - autouse: een echte auth-configuratie voor de lagen
    per_sleutel,
    qml_met_kleur,
    vulkleur,
)
from test_layers import zet_op as lagen_in_project
from test_projects_tab import (
    OPEN_TABS,
    pomp,
    tabs_sluiten,  # noqa: F401 - autouse: de tabs na elke test sluiten
)
from test_zet_op import (
    LOGIN,
    WACHTWOORD,
    ZetOpRoutes,
    schoon_project,  # noqa: F401 - autouse: het hoofdwachtwoord en een leeg project
)

from motomo.api.client import ApiClient
from motomo.api.errors import ApiError, NotLoggedIn
from motomo.core import layers, stijlen, stijlopslag
from motomo.core.offline_project import EIGENSCHAP
from motomo.ui import projects_tab, stijlen_tab
from motomo.ui.stijlen_tab import StijlenTab


def rij(id_, tabel, kolom, naam, standaard, eigenaar, bijgewerkt, van_mij):
    return [id_, tabel, kolom, naam, standaard, eigenaar, bijgewerkt, van_mij]


RIJEN = [
    rij(1, "pand_actueel", "geometrie", "motomo: standaard", True, "vuller", "2026-12-01 10:00:00", False),
    rij(2, "pand_actueel", "geometrie", "bouwjaar", True, "ik", "2026-12-02 10:00:00", True),
    rij(3, "perceel", "begrenzing", "rood", False, "zij", "2026-12-03 10:00:00", False),
]


def gelezen(monkeypatch, *rijen, beschikbaar=True, schrijven=True):
    """Laat `stijlopslag.lees` deze rijen geven; de lijst die terugkomt onthoudt op welke threads dat gebeurde."""
    threads = []

    def lees(verbinding, gebruiker):
        threads.append(threading.current_thread())
        return stijlopslag.Gelezen(stijlen.uit_rijen(rijen), beschikbaar, schrijven)

    monkeypatch.setattr(stijlopslag, "lees", lees)
    return threads


class StijlOpzet:
    def __init__(self, routes=None, ingelogd=True, namen=()):
        self.routes = routes or ZetOpRoutes()
        self.ingelogd = ingelogd
        self.meldingen = []
        self.succes = []
        self.geselecteerd = []
        self.inlogklikken = 0
        self.namen = list(namen)  # wat het naamvenster achtereenvolgens geeft; None is annuleren
        self.gevraagd = []
        self.bevestigingen = []
        self.ja = True
        self.tab = StijlenTab(
            ApiClient(self.routes, FakeTokens("t")),
            melding=self.meldingen.append,
            ingelogd=lambda: self.ingelogd,
            inloggen=self._inloggen,
            succes=self.succes.append,
            geselecteerde_lagen=lambda: self.geselecteerd,
            vraag_naam=self._vraag_naam,
            bevestig=self._bevestig,
        )
        OPEN_TABS.append(self.tab)

    def _inloggen(self):
        self.inlogklikken += 1

    def _vraag_naam(self, titel):
        self.gevraagd.append(titel)
        return self.namen.pop(0)

    def _bevestig(self, vraag, knop):
        self.bevestigingen.append((vraag, knop))
        return self.ja

    def laad(self):
        self.tab.sessie_bijgewerkt()
        self.tab.vernieuwen()
        pomp(lambda: not self.tab.bezig)

    def stijlregels(self):
        boom = self.tab.boom
        lagen = [boom.topLevelItem(i) for i in range(boom.topLevelItemCount())]
        return [laag.child(i) for laag in lagen for i in range(laag.childCount())]

    def kies(self, stijl_id):
        [regel] = [r for r in self.stijlregels() if r.data(0, stijlen_tab.STIJL_ID) == stijl_id]
        self.tab.boom.setCurrentItem(regel)

    def kies_laag(self, titel):
        boom = self.tab.boom
        [regel] = [r for r in map(boom.topLevelItem, range(boom.topLevelItemCount())) if r.text(0) == titel]
        boom.setCurrentItem(regel)


def regels(o):
    """[(laagtitel, [(stijl, van, standaard), ...]), ...] zoals de boom ze toont."""
    boom = o.tab.boom
    lagen = [boom.topLevelItem(i) for i in range(boom.topLevelItemCount())]
    return [
        (laag.text(0), [tuple(laag.child(i).text(k) for k in range(3)) for i in range(laag.childCount())])
        for laag in lagen
    ]


def test_de_lijst_toont_per_laag_de_stijlen_met_herkomst_en_standaard(monkeypatch):
    threads = gelezen(monkeypatch, *RIJEN)
    o = StijlOpzet()
    o.laad()
    assert regels(o) == [
        ("pand_actueel", [("motomo: standaard", "motomo", ""), ("bouwjaar", "eigen", "●")]),
        ("perceel", [("rood", "collega", "")]),
    ]
    assert o.meldingen == [] and o.tab.status.text() == ""
    assert threads and all(t is not threading.main_thread() for t in threads)
    assert all(t is not threading.main_thread() for t in o.routes.threads)
    assert o.tab.vernieuw.isEnabled() and not o.tab.toepassen.isEnabled()


def test_een_laag_staat_uitgeklapt_en_is_te_kiezen_en_het_teken_heeft_uitleg(monkeypatch):
    gelezen(monkeypatch, *RIJEN)
    o = StijlOpzet()
    o.laad()
    laag = o.tab.boom.topLevelItem(0)
    assert laag.isExpanded() and laag.flags() & Qt.ItemFlag.ItemIsSelectable
    assert laag.data(0, stijlen_tab.STIJL_ID) is None
    assert [r.data(0, stijlen_tab.STIJL_ID) for r in o.stijlregels()] == [1, 2, 3]
    assert [r.toolTip(2) for r in o.stijlregels()] == ["", stijlen_tab.STANDAARD_TIP, ""]


def test_niet_ingelogd_vraagt_het_tabblad_om_in_te_loggen(monkeypatch):
    gelezen(monkeypatch, *RIJEN)
    o = StijlOpzet(ingelogd=False)
    o.tab.sessie_bijgewerkt()
    o.tab.show()
    assert o.tab.uitleg.text() == stijlen_tab.UITLEG and o.tab.uitleg.isVisibleTo(o.tab)
    assert not o.tab.boom.isVisibleTo(o.tab) and o.routes.calls == []
    assert not o.tab.vernieuw.isVisibleTo(o.tab) and not o.tab.toepassen.isVisibleTo(o.tab)
    assert o.tab.inloggen.isVisibleTo(o.tab)
    o.tab.inloggen.click()
    assert o.inlogklikken == 1


def test_het_tabblad_laadt_pas_bij_het_tonen(monkeypatch):
    gelezen(monkeypatch, *RIJEN)
    o = StijlOpzet()
    o.tab.sessie_bijgewerkt()
    assert o.routes.calls == []
    o.tab.show()
    pomp(lambda: not o.tab.bezig and o.tab.boom.topLevelItemCount() == 2)
    aantal = len(o.routes.calls)
    o.tab.hide()
    o.tab.show()
    assert not o.tab.bezig and len(o.routes.calls) == aantal  # alleen het eerste tonen laadt


def test_inloggen_terwijl_het_tabblad_open_staat_laadt_meteen(monkeypatch):
    gelezen(monkeypatch, *RIJEN)
    o = StijlOpzet(ingelogd=False)
    o.tab.sessie_bijgewerkt()
    o.tab.show()
    o.ingelogd = True
    o.tab.sessie_bijgewerkt()
    pomp(lambda: not o.tab.bezig and o.tab.boom.topLevelItemCount() == 2)
    assert o.tab.boom.isVisibleTo(o.tab) and not o.tab.uitleg.isVisibleTo(o.tab)


def test_tijdens_het_laden_staat_vernieuwen_uit(monkeypatch):
    gelezen(monkeypatch, *RIJEN)
    o = StijlOpzet()
    o.tab.sessie_bijgewerkt()
    o.tab.vernieuwen()
    assert o.tab.bezig and o.tab.status.text() == stijlen_tab.BEZIG and not o.tab.vernieuw.isEnabled()
    pomp(lambda: not o.tab.bezig)
    assert o.tab.status.text() == "" and o.tab.vernieuw.isEnabled()


@pytest.mark.parametrize("beschikbaar", [False, True])
def test_een_database_zonder_stijlen_is_geen_fout(monkeypatch, beschikbaar):
    gelezen(monkeypatch, beschikbaar=beschikbaar)
    o = StijlOpzet()
    o.laad()
    assert o.tab.status.text() == stijlen_tab.GEEN_STIJLEN and o.meldingen == []


def test_een_onbereikbare_database_is_een_melding_en_vernieuwen_werkt_daarna(monkeypatch):
    def kapot(verbinding, gebruiker):
        raise stijlopslag.Onbereikbaar()

    monkeypatch.setattr(stijlopslag, "lees", kapot)
    o = StijlOpzet()
    o.laad()
    assert o.meldingen == [stijlen_tab.ONBEREIKBAAR] and o.tab.vernieuw.isEnabled()
    assert o.tab.status.text() == stijlen_tab.ONBEREIKBAAR
    gelezen(monkeypatch, *RIJEN)
    o.laad()
    assert len(regels(o)) == 2 and o.tab.status.text() == ""


def test_een_organisatie_die_niet_levert_ziet_de_tekst_van_mijn_projecten(monkeypatch):
    gelezen(monkeypatch, *RIJEN)
    o = StijlOpzet(ZetOpRoutes(delivery=json_response(200, {"state": "not-delivering", "reason": "no-database"})))
    o.laad()
    assert o.tab.status.text() == projects_tab.LEVERING["no-database"] and o.meldingen == []


def test_een_levering_die_stopt_haalt_de_oude_lijst_weg(monkeypatch):
    gelezen(monkeypatch, *RIJEN)
    o = StijlOpzet()
    o.laad()
    assert o.tab._verbinding and len(o.tab._lagen) == 2
    o.routes.antwoorden["/delivery"] = json_response(200, {"state": "waiting"})
    o.laad()
    assert regels(o) == [] and o.tab._lagen == () and o.tab._verbinding is None
    assert o.tab.status.text() == projects_tab.LEVERING_WACHT and o.meldingen == []


def test_een_fout_van_de_dienst_geeft_de_melding_van_zet_op(monkeypatch):
    threads = gelezen(monkeypatch, *RIJEN)
    o = StijlOpzet(ZetOpRoutes(login=json_response(500, {"statusCode": 500, "message": "stuk"})))
    o.laad()
    assert len(o.meldingen) == 1 and o.meldingen[0] not in ("", stijlen_tab.LADEN_MISLUKT)
    assert o.meldingen != [projects_tab.ZET_OP_MISLUKT]
    assert threads == [] and o.tab.vernieuw.isEnabled() and o.tab.status.text() == ""


def test_een_login_die_niet_te_bewaren_is_geeft_haar_eigen_tekst(monkeypatch):
    threads = gelezen(monkeypatch, *RIJEN)

    def weigert(login, database_id):
        raise layers.AuthStoreError("De login kon niet worden bewaard.")

    monkeypatch.setattr(layers, "ensure_db_authcfg", weigert)
    o = StijlOpzet()
    o.laad()
    assert o.meldingen == ["De login kon niet worden bewaard."] and threads == []
    assert o.tab.vernieuw.isEnabled() and o.tab.status.text() == ""


def logboek_volgen():
    logboek = []
    QgsApplication.messageLog().messageReceived[str, str, "Qgis::MessageLevel"].connect(
        lambda tekst, tag, niveau: logboek.append(tekst)
    )
    return logboek


def test_een_onverwachte_fout_noemt_alleen_het_type_in_het_logboek(monkeypatch):
    def kapot(verbinding, gebruiker):
        raise RuntimeError("geheim")

    monkeypatch.setattr(stijlopslag, "lees", kapot)
    logboek = logboek_volgen()
    o = StijlOpzet()
    o.laad()
    assert o.meldingen == [stijlen_tab.LADEN_MISLUKT]
    assert "Stijlen laden: RuntimeError" in logboek and not any("geheim" in t for t in logboek)


def test_een_onverwachte_fout_tussen_de_twee_taken_laat_het_tabblad_niet_bezig(monkeypatch):
    def kapot(login, database_id):
        raise ValueError(f"{login.username} {login.password}")

    monkeypatch.setattr(layers, "ensure_db_authcfg", kapot)
    logboek = logboek_volgen()
    o = StijlOpzet()
    o.laad()
    assert o.meldingen == [stijlen_tab.LADEN_MISLUKT] and o.tab.vernieuw.isEnabled()
    assert "Stijlen laden: ValueError" in logboek
    assert not any(LOGIN["username"] in t or WACHTWOORD in t for t in logboek)


@pytest.mark.parametrize("fout", [layers.AuthStoreError("De login kon niet worden bewaard."), None])
@pytest.mark.parametrize("einde", ["uitloggen", "sluiten"])
def test_uitloggen_of_sluiten_tijdens_het_bewaren_van_de_login_geeft_niets_meer(monkeypatch, einde, fout):
    """Het venster voor het hoofdwachtwoord heeft een eigen event loop: daarbinnen kan de sessie verlopen."""
    threads = gelezen(monkeypatch, *RIJEN)
    logboek = logboek_volgen()
    o = StijlOpzet()
    bewaard = []

    def bewaren(login, database_id):
        if einde == "uitloggen":
            o.ingelogd = False
            o.tab.sessie_bijgewerkt()
        else:
            o.tab.sluit()
        bewaard.append(database_id)
        if fout is not None:
            raise fout
        return "abc1234"

    monkeypatch.setattr(layers, "ensure_db_authcfg", bewaren)
    o.tab.sessie_bijgewerkt()
    o.tab.vernieuwen()
    pomp(lambda: bewaard and not o.tab._beheer.taken)
    assert o.meldingen == [] and threads == [] and regels(o) == []
    assert not any(t.startswith("Stijlen laden") for t in logboek)


def test_een_fout_bij_het_vullen_van_de_lijst_laat_het_tabblad_niet_bezig(monkeypatch):
    gelezen(monkeypatch, *RIJEN)

    def kapot(rijen, ook=()):
        raise RuntimeError("geheim")

    monkeypatch.setattr(stijlen, "per_laag", kapot)
    logboek = logboek_volgen()
    o = StijlOpzet()
    o.laad()
    assert o.meldingen == [stijlen_tab.LADEN_MISLUKT] and not o.tab.bezig
    assert o.tab.vernieuw.isEnabled() and o.tab.status.text() == ""
    assert "Stijlen laden: RuntimeError" in logboek and not any("geheim" in t for t in logboek)


def test_uitloggen_tijdens_het_laden_laat_een_lege_lijst_en_geen_late_vulling(monkeypatch):
    wacht, begonnen, klaar = threading.Event(), threading.Event(), threading.Event()

    def traag(verbinding, gebruiker):
        begonnen.set()
        wacht.wait(5)
        klaar.set()
        return stijlopslag.Gelezen(stijlen.uit_rijen(RIJEN), True)

    monkeypatch.setattr(stijlopslag, "lees", traag)
    o = StijlOpzet()
    o.tab.sessie_bijgewerkt()
    o.tab.vernieuwen()
    pomp(begonnen.is_set)
    o.ingelogd = False
    o.tab.sessie_bijgewerkt()
    wacht.set()
    pomp(lambda: klaar.is_set() and not o.tab._beheer.taken)
    for _ in range(50):
        QCoreApplication.processEvents()
    assert o.tab.boom.topLevelItemCount() == 0 and o.meldingen == [] and not o.tab.bezig
    assert o.tab._verbinding is None and o.tab._lagen == ()


def test_uitloggen_haalt_de_lijst_weg_en_opnieuw_inloggen_laadt_weer(monkeypatch):
    gelezen(monkeypatch, *RIJEN)
    o = StijlOpzet()
    o.laad()
    o.ingelogd = False
    o.tab.sessie_bijgewerkt()
    assert regels(o) == [] and o.tab._lagen == () and o.tab._verbinding is None
    o.ingelogd = True
    o.tab.sessie_bijgewerkt()
    o.tab.show()
    pomp(lambda: not o.tab.bezig and o.tab.boom.topLevelItemCount() == 2)


def test_het_lezen_krijgt_de_login_van_het_lid_ook_na_een_wissel(monkeypatch):
    gevraagd = []

    def lees(verbinding, gebruiker):
        gevraagd.append((verbinding, gebruiker))
        return stijlopslag.Gelezen(stijlen.uit_rijen(RIJEN), True)

    monkeypatch.setattr(stijlopslag, "lees", lees)
    o = StijlOpzet()
    o.laad()
    assert [g for _, g in gevraagd] == [LOGIN["username"]] and o.tab._gebruiker == LOGIN["username"]
    o.ingelogd = False
    o.tab.sessie_bijgewerkt()
    assert o.tab._gebruiker is None and o.tab._verbinding is None
    o.routes.login = json_response(200, {**LOGIN, "username": "sam_b"})
    o.ingelogd = True
    o.laad()
    assert [g for _, g in gevraagd] == [LOGIN["username"], "sam_b"] and o.tab._gebruiker == "sam_b"
    assert gevraagd[0][0] == gevraagd[1][0]  # dezelfde verbindingstekst: alleen de naam onderscheidt de leden


def test_een_ingehaalde_aanvraag_doet_niets_meer(monkeypatch):
    wacht, begonnen = threading.Event(), threading.Event()

    def traag(verbinding, gebruiker):
        begonnen.set()
        wacht.wait(5)
        raise RuntimeError("te laat")

    monkeypatch.setattr(stijlopslag, "lees", traag)
    o = StijlOpzet()
    o.tab.sessie_bijgewerkt()
    o.tab.vernieuwen()
    pomp(begonnen.is_set)
    gelezen(monkeypatch, *RIJEN)
    o.tab.vernieuwen()
    wacht.set()
    pomp(lambda: not o.tab.bezig and not o.tab._beheer.taken)
    assert len(regels(o)) == 2 and o.meldingen == []


def test_afbreken_tijdens_het_laden_laadt_opnieuw_bij_het_volgende_tonen(monkeypatch):
    gelezen(monkeypatch, *RIJEN)
    o = StijlOpzet()
    o.tab.sessie_bijgewerkt()
    o.tab.show()
    assert o.tab.bezig
    o.tab.annuleer()
    assert not o.tab.bezig and o.tab.status.text() == "" and o.tab.vernieuw.isEnabled()
    o.tab.hide()
    o.tab.show()
    pomp(lambda: not o.tab.bezig and o.tab.boom.topLevelItemCount() == 2)


def test_de_gekozen_stijl_blijft_gekozen_na_vernieuwen(monkeypatch):
    gelezen(monkeypatch, *RIJEN)
    o = StijlOpzet()
    o.laad()
    o.kies(2)
    o.laad()
    assert o.tab.boom.currentItem().data(0, stijlen_tab.STIJL_ID) == 2


def test_een_gekozen_stijl_die_weg_is_laat_niets_gekozen(monkeypatch):
    gelezen(monkeypatch, *RIJEN)
    o = StijlOpzet()
    o.laad()
    o.kies(2)
    gelezen(monkeypatch, RIJEN[0], RIJEN[2])
    o.laad()
    assert o.tab.boom.selectedItems() == []


# -- toepassen -------------------------------------------------------------------------------------------


def met_lagen(project_id=PID):
    """Zet de lagen van een project van motomo in het QGIS-project, zoals "Zet op"."""
    lagen_in_project(QgsProject.instance(), project_id=project_id)


def laag(sleutel):
    return per_sleutel(QgsProject.instance())[sleutel]


def qml(monkeypatch, tekst):
    """Laat `stijlopslag.lees_qml` deze tekst geven; onthoudt de gevraagde ids en op welke threads dat gebeurde."""
    gevraagd = SimpleNamespace(ids=[], threads=[])

    def lees_qml(verbinding, stijl_id):
        gevraagd.ids.append(stijl_id)
        gevraagd.threads.append(threading.current_thread())
        return tekst

    monkeypatch.setattr(stijlopslag, "lees_qml", lees_qml)
    return gevraagd


def trage_qml(monkeypatch, tekst):
    """Zoals `qml`, maar het antwoord wacht op `poort`; `begonnen` zegt dat de taak loopt."""
    stand = SimpleNamespace(begonnen=threading.Event(), poort=threading.Event())

    def lees_qml(verbinding, stijl_id):
        stand.begonnen.set()
        stand.poort.wait(5)
        return tekst

    monkeypatch.setattr(stijlopslag, "lees_qml", lees_qml)
    return stand


def klik(o, knop=None):
    knop = knop or o.tab.toepassen
    assert knop.isEnabled()
    knop.click()
    pomp(lambda: not o.tab.bezig)


def met_gekozen_stijl(monkeypatch):
    gelezen(monkeypatch, *RIJEN)
    met_lagen()
    o = StijlOpzet()
    o.laad()
    o.kies(2)
    return o


def test_toepassen_zet_de_gekozen_stijl_op_de_laag(monkeypatch):
    gevraagd = qml(monkeypatch, qml_met_kleur("#ff0000"))
    o = met_gekozen_stijl(monkeypatch)
    klik(o)
    pand = laag(PAND)
    assert pand.styleManager().currentStyle() == "bouwjaar" and vulkleur(pand) == "#ff0000"
    assert o.succes == ["bouwjaar staat nu op de laag Pand."] and o.meldingen == []
    assert gevraagd.ids == [2] and all(t is not threading.main_thread() for t in gevraagd.threads)
    assert o.tab.toepassen.isEnabled() and o.tab.vernieuw.isEnabled()


def test_zonder_laag_in_het_project_staat_toepassen_uit_met_de_reden(monkeypatch):
    gelezen(monkeypatch, *RIJEN)
    o = StijlOpzet()
    o.laad()
    o.kies(2)
    assert not o.tab.toepassen.isEnabled() and o.tab.toepassen.toolTip() == stijlen_tab.NIET_IN_PROJECT_TIP
    met_lagen()
    pomp(lambda: o.tab.toepassen.isEnabled())
    assert o.tab.toepassen.toolTip() == ""
    QgsProject.instance().removeMapLayer(laag(PAND).id())
    pomp(lambda: not o.tab.toepassen.isEnabled())
    assert o.tab.toepassen.toolTip() == stijlen_tab.NIET_IN_PROJECT_TIP


def test_zonder_gekozen_stijl_staat_toepassen_uit(monkeypatch):
    gelezen(monkeypatch, *RIJEN)
    met_lagen()
    o = StijlOpzet()
    o.laad()
    assert not o.tab.toepassen.isEnabled() and o.tab.toepassen.toolTip() == stijlen_tab.KIES_STIJL_TIP
    o.kies(2)
    assert o.tab.toepassen.isEnabled()
    o.kies_laag("pand_actueel")  # de laagregel zelf
    assert not o.tab.toepassen.isEnabled() and o.tab.toepassen.toolTip() == stijlen_tab.KIES_STIJL_TIP


def test_een_stijl_waarvan_de_selectie_is_opgeheven_is_niet_gekozen(monkeypatch):
    o = met_gekozen_stijl(monkeypatch)
    o.tab.boom.clearSelection()  # zoals Ctrl+klik: de regel blijft de huidige, maar is niet meer gemarkeerd
    assert not o.tab.toepassen.isEnabled() and o.tab.toepassen.toolTip() == stijlen_tab.KIES_STIJL_TIP


def test_bij_twee_lagen_van_dezelfde_tabel_krijgt_de_geselecteerde_de_stijl(monkeypatch):
    qml(monkeypatch, qml_met_kleur("#ff0000"))
    o = met_gekozen_stijl(monkeypatch)
    met_lagen(ANDER)  # een tweede project van motomo met dezelfde tabellen
    eerste, tweede = stijlopslag.lagen_voor(QgsProject.instance(), "pand_actueel", "geometrie")
    o.geselecteerd = [tweede]
    klik(o)
    assert tweede.styleManager().currentStyle() == "bouwjaar"
    assert eerste.styleManager().currentStyle() == "Pand standaard"
    o.geselecteerd = []
    klik(o)
    assert eerste.styleManager().currentStyle() == "bouwjaar"


def test_een_stijl_die_niet_past_is_een_waarschuwing_en_de_laag_blijft(monkeypatch):
    qml(monkeypatch, qml_met_kleur("#ff0000", "Point"))
    o = met_gekozen_stijl(monkeypatch)
    klik(o)
    assert o.meldingen == ["De stijl bouwjaar past niet op de laag Pand; er is niets veranderd."] and o.succes == []
    assert laag(PAND).styleManager().styles() == ["Pand standaard", "Pand status"]


def test_een_stijl_die_intussen_weg_is_vraagt_om_te_vernieuwen(monkeypatch):
    qml(monkeypatch, "")
    o = met_gekozen_stijl(monkeypatch)
    klik(o)
    assert o.meldingen == ["De stijl bouwjaar staat niet meer in de database. Vernieuw de lijst."] and o.succes == []
    assert laag(PAND).styleManager().styles() == ["Pand standaard", "Pand status"]


def test_tijdens_toepassen_staan_de_knoppen_uit(monkeypatch):
    stand = trage_qml(monkeypatch, qml_met_kleur("#ff0000"))
    o = met_gekozen_stijl(monkeypatch)
    o.tab.toepassen.click()
    pomp(stand.begonnen.is_set)
    assert o.tab.bezig and not o.tab.toepassen.isEnabled() and not o.tab.vernieuw.isEnabled()
    o.kies(1)  # een andere keuze zet de knop niet aan zolang de taak loopt
    assert not o.tab.toepassen.isEnabled()
    stand.poort.set()
    pomp(lambda: not o.tab.bezig)
    assert o.tab.toepassen.isEnabled() and o.tab.vernieuw.isEnabled()
    assert o.succes == ["bouwjaar staat nu op de laag Pand."]  # de stijl van de klik, niet de latere keuze


def test_tijdens_het_laden_staat_toepassen_uit(monkeypatch):
    o = met_gekozen_stijl(monkeypatch)
    o.tab.vernieuwen()
    assert o.tab.bezig and not o.tab.toepassen.isEnabled()
    pomp(lambda: not o.tab.bezig)
    assert o.tab.toepassen.isEnabled()


def test_een_laag_die_tijdens_toepassen_verdwijnt_geeft_geen_melding(monkeypatch):
    stand = trage_qml(monkeypatch, qml_met_kleur("#ff0000"))
    o = met_gekozen_stijl(monkeypatch)
    o.tab.toepassen.click()
    pomp(stand.begonnen.is_set)
    QgsProject.instance().removeMapLayer(laag(PAND).id())
    stand.poort.set()
    pomp(lambda: not o.tab.bezig)
    assert o.meldingen == [] and o.succes == [] and o.tab.vernieuw.isEnabled()
    assert not o.tab.toepassen.isEnabled() and o.tab.toepassen.toolTip() == stijlen_tab.NIET_IN_PROJECT_TIP


def klik_met_de_tweede_van_twee_lagen(monkeypatch):
    """Twee lagen op dezelfde tabel, een klik met de tweede geselecteerd; de QML is nog onderweg."""
    stand = trage_qml(monkeypatch, qml_met_kleur("#ff0000"))
    o = met_gekozen_stijl(monkeypatch)
    met_lagen(ANDER)
    eerste, tweede = stijlopslag.lagen_voor(QgsProject.instance(), "pand_actueel", "geometrie")
    o.geselecteerd = [tweede]
    o.tab.toepassen.click()
    pomp(stand.begonnen.is_set)
    return o, stand, eerste, tweede


def test_een_andere_selectie_tijdens_toepassen_verandert_de_laag_van_de_klik_niet(monkeypatch):
    o, stand, eerste, tweede = klik_met_de_tweede_van_twee_lagen(monkeypatch)
    o.geselecteerd = [eerste]
    stand.poort.set()
    pomp(lambda: not o.tab.bezig)
    assert tweede.styleManager().currentStyle() == "bouwjaar"
    assert eerste.styleManager().styles() == ["Pand standaard", "Pand status"]
    assert o.succes == ["bouwjaar staat nu op de laag Pand."] and o.meldingen == []


def test_als_de_laag_van_de_klik_verdwijnt_krijgt_een_andere_laag_de_stijl_niet(monkeypatch):
    o, stand, eerste, tweede = klik_met_de_tweede_van_twee_lagen(monkeypatch)
    o.geselecteerd = []
    QgsProject.instance().removeMapLayer(tweede.id())
    stand.poort.set()
    pomp(lambda: not o.tab.bezig)
    assert eerste.styleManager().currentStyle() == "Pand standaard"
    assert eerste.styleManager().styles() == ["Pand standaard", "Pand status"]
    assert o.succes == [] and o.meldingen == [] and o.tab.toepassen.isEnabled()


def test_een_onbereikbare_database_bij_toepassen_is_een_melding(monkeypatch):
    def kapot(verbinding, stijl_id):
        raise stijlopslag.Onbereikbaar()

    monkeypatch.setattr(stijlopslag, "lees_qml", kapot)
    o = met_gekozen_stijl(monkeypatch)
    voor = regels(o)
    klik(o)
    assert o.meldingen == [stijlen_tab.ONBEREIKBAAR] and o.succes == []
    assert regels(o) == voor and len(o.stijlregels()) == 3 and o.tab.toepassen.isEnabled()
    assert laag(PAND).styleManager().currentStyle() == "Pand standaard"


@pytest.mark.parametrize("stap", ["lees_qml", "pas_toe"])  # in de taak, en in de terugroep op de hoofdthread
def test_een_onverwachte_fout_bij_toepassen_noemt_alleen_het_type_in_het_logboek(monkeypatch, stap):
    def kapot(*args):
        raise RuntimeError("geheim")

    qml(monkeypatch, qml_met_kleur("#ff0000"))
    monkeypatch.setattr(stijlopslag, stap, kapot)
    logboek = logboek_volgen()
    o = met_gekozen_stijl(monkeypatch)
    klik(o)
    assert o.meldingen == [stijlen_tab.TOEPASSEN_MISLUKT] and o.succes == []
    assert "Stijl toepassen: RuntimeError" in logboek and not any("geheim" in t for t in logboek)
    assert o.tab.toepassen.isEnabled() and o.tab.vernieuw.isEnabled()


def test_uitloggen_tijdens_toepassen_laat_de_laag_met_rust(monkeypatch):
    stand = trage_qml(monkeypatch, qml_met_kleur("#ff0000"))
    o = met_gekozen_stijl(monkeypatch)
    o.tab.toepassen.click()
    pomp(stand.begonnen.is_set)
    o.ingelogd = False
    o.tab.sessie_bijgewerkt()
    stand.poort.set()
    pomp(lambda: not o.tab._beheer.taken)
    assert o.meldingen == [] and o.succes == [] and not o.tab.bezig and not o.tab.toepassen.isEnabled()
    assert laag(PAND).styleManager().currentStyle() == "Pand standaard"


def test_na_sluiten_volgt_het_tabblad_het_project_niet_meer(monkeypatch):
    gelezen(monkeypatch, *RIJEN)
    o = StijlOpzet()
    o.laad()
    o.kies(2)
    o.tab.sluit()
    met_lagen()
    for _ in range(50):
        QCoreApplication.processEvents()
    assert not o.tab._lagen_timer.isActive() and not o.tab.toepassen.isEnabled()


# -- opslaan als eigen stijl -----------------------------------------------------------------------------


MIJN = rij(7, "pand_actueel", "geometrie", "mijn", False, "ik", "2026-12-09 10:00:00", True)


def bewaard(monkeypatch, gelukt=True, daarna=None):
    """Laat `stijlopslag.bewaar` `gelukt` geven (of die fout gooien) en onthoudt elke aanroep met zijn thread. Met
    `daarna` geeft `stijlopslag.lees` na het bewaren die rijen."""
    aanroepen = []

    def bewaar(verbinding, gebruiker, tabel, geometriekolom, geometrietype, naam, qml, sld, was_standaard=None):
        aanroepen.append(
            SimpleNamespace(
                verbinding=verbinding,
                gebruiker=gebruiker,
                tabel=tabel,
                geometriekolom=geometriekolom,
                geometrietype=geometrietype,
                naam=naam,
                qml=qml,
                sld=sld,
                was_standaard=was_standaard,
                thread=threading.current_thread(),
            )
        )
        if isinstance(gelukt, Exception):
            raise gelukt
        if daarna is not None:
            gelezen(monkeypatch, *daarna)
        return gelukt

    monkeypatch.setattr(stijlopslag, "bewaar", bewaar)
    return aanroepen


def trage_bewaar(monkeypatch):
    """Een `stijlopslag.bewaar` die wacht op `poort`; `begonnen` zegt dat de taak loopt."""
    stand = SimpleNamespace(begonnen=threading.Event(), poort=threading.Event(), qml=[])

    def bewaar(verbinding, gebruiker, tabel, geometriekolom, geometrietype, naam, qml, sld, was_standaard=None):
        stand.qml.append(qml)
        stand.begonnen.set()
        stand.poort.wait(5)
        gelezen(monkeypatch, *RIJEN, MIJN)
        return True

    monkeypatch.setattr(stijlopslag, "bewaar", bewaar)
    return stand


def klaar_om_op_te_slaan(monkeypatch, *namen, stijl_id=1):
    gelezen(monkeypatch, *RIJEN)
    met_lagen()
    o = StijlOpzet(namen=namen)
    o.laad()
    o.kies(stijl_id)
    return o


def test_opslaan_bewaart_de_stijl_van_de_laag_onder_de_gegeven_naam(monkeypatch):
    aanroepen = bewaard(monkeypatch, daarna=[*RIJEN, MIJN])
    o = klaar_om_op_te_slaan(monkeypatch, "  mijn ")
    klik(o, o.tab.opslaan)
    (a,) = aanroepen
    assert (a.tabel, a.geometriekolom, a.naam, a.was_standaard) == ("pand_actueel", "geometrie", "mijn", None)
    assert a.geometrietype == laag(PAND).wkbType() == Qgis.WkbType.MultiPolygon
    assert (a.verbinding, a.gebruiker) == (o.tab._verbinding, LOGIN["username"])
    assert a.qml.startswith("<!DOCTYPE qgis") and a.sld and a.thread is not threading.main_thread()
    assert o.gevraagd == ["pand_actueel"] and o.bevestigingen == []
    assert o.succes == ["mijn is opgeslagen als eigen stijl van pand_actueel."] and o.meldingen == []
    assert o.tab.boom.currentItem().data(0, stijlen_tab.STIJL_ID) == 7
    assert o.tab.opslaan.isEnabled() and o.tab.vernieuw.isEnabled()


@pytest.mark.parametrize(
    "naam, melding",
    [
        ("motomo: mooi", stijlen_tab.NAAM_VAN_MOTOMO),
        ("Motomo :x", stijlen_tab.NAAM_VAN_MOTOMO),
        ("   ", stijlen_tab.NAAM_LEEG),
        ("motomo: standaard", stijlen_tab.NAAM_VAN_MOTOMO),
    ],
)
def test_een_naam_die_niet_mag_wordt_geweigerd_voor_het_schrijven(monkeypatch, naam, melding):
    aanroepen = bewaard(monkeypatch)
    o = klaar_om_op_te_slaan(monkeypatch, naam)
    o.tab.opslaan.click()
    assert o.meldingen == [melding] and aanroepen == [] and not o.tab.bezig


def test_de_naam_van_een_collega_op_dezelfde_laag_wordt_geweigerd(monkeypatch):
    aanroepen = bewaard(monkeypatch)
    gelezen(monkeypatch, *RIJEN, rij(8, "pand_actueel", "geometrie", "van collega", False, "zij", "t", False))
    met_lagen()
    o = StijlOpzet(namen=["van collega"])
    o.laad()
    o.kies(1)
    o.tab.opslaan.click()
    assert o.meldingen == [stijlen_tab.NAAM_VAN_COLLEGA] and aanroepen == [] and not o.tab.bezig


def test_een_eigen_naam_overschrijven_vraagt_eerst_en_houdt_de_standaard(monkeypatch):
    aanroepen = bewaard(monkeypatch, daarna=RIJEN)  # "bouwjaar" (id 2) is eigen en standaard
    o = klaar_om_op_te_slaan(monkeypatch, "bouwjaar", "bouwjaar", stijl_id=2)
    o.ja = False
    o.tab.opslaan.click()
    assert aanroepen == [] and o.meldingen == [] and not o.tab.bezig
    assert o.bevestigingen == [
        ("Je hebt al een stijl bouwjaar op de laag pand_actueel. Overschrijven?", "Overschrijven")
    ]
    o.ja = True
    klik(o, o.tab.opslaan)
    assert aanroepen[0].was_standaard == 2
    assert o.succes == ["bouwjaar is opgeslagen als eigen stijl van pand_actueel."]


def test_een_eigen_stijl_die_geen_standaard_is_wordt_dat_niet_door_overschrijven(monkeypatch):
    aanroepen = bewaard(monkeypatch, daarna=[*RIJEN, MIJN])
    gelezen(monkeypatch, *RIJEN, MIJN)
    met_lagen()
    o = StijlOpzet(namen=["mijn"])
    o.laad()
    o.kies(1)
    klik(o, o.tab.opslaan)
    assert len(o.bevestigingen) == 1 and aanroepen[0].was_standaard is None
    assert o.succes == ["mijn is opgeslagen als eigen stijl van pand_actueel."]


def test_annuleren_van_de_naam_doet_niets(monkeypatch):
    aanroepen = bewaard(monkeypatch)
    o = klaar_om_op_te_slaan(monkeypatch, None)
    o.tab.opslaan.click()
    assert o.gevraagd == ["pand_actueel"] and not o.tab.bezig
    assert aanroepen == [] and o.meldingen == [] and o.succes == []


ZONDER_VLAG = [RIJEN[0], rij(2, "pand_actueel", "geometrie", "bouwjaar", False, "ik", "t", True), RIJEN[2]]


@pytest.mark.parametrize(
    "naam, gelukt, daarna",
    [
        ("mijn", True, RIJEN),
        ("mijn", False, RIJEN),
        ("mijn", False, [*RIJEN, MIJN]),
        ("bouwjaar", True, ZONDER_VLAG),
        ("bouwjaar", False, ZONDER_VLAG),
        ("mijn", True, [*RIJEN, rij(8, "pand_actueel", "geometrie", "mijn", False, "zij", "t", False)]),
        ("mijn", False, [*RIJEN, rij(8, "pand_actueel", "geometrie", "mijn", False, "zij", "t", False)]),
    ],
    ids=[
        "QGIS zegt gelukt maar de rij is er niet",
        "QGIS zegt mislukt",
        "mislukt maar de naam bestond al",
        "overschreven maar de standaardvlag is weg",
        "overschreven en bewaar meldt dat de standaardvlag weg is",
        "QGIS zegt gelukt maar de naam is van een collega",
        "mislukt en de naam is van een collega",
    ],
)
def test_staat_het_resultaat_er_niet_dan_is_het_niet_opgeslagen(monkeypatch, naam, gelukt, daarna):
    aanroepen = bewaard(monkeypatch, gelukt=gelukt, daarna=daarna)
    o = klaar_om_op_te_slaan(monkeypatch, naam)
    klik(o, o.tab.opslaan)
    assert len(aanroepen) == 1 and o.meldingen == [stijlen_tab.NIET_OPGESLAGEN] and o.succes == []
    [pand] = [la for la in o.tab._lagen if la.tabel == "pand_actueel"]
    assert len(o.stijlregels()) == len(daarna)  # de lijst is wel bijgewerkt
    assert pand.standaard.id == (1 if daarna is ZONDER_VLAG else 2)
    assert o.tab.boom.currentItem().data(0, stijlen_tab.STIJL_ID) == 1  # de keuze van voor de klik


def test_zonder_schrijfrecht_staat_opslaan_uit_met_de_reden(monkeypatch):
    gelezen(monkeypatch, *RIJEN, schrijven=False)
    met_lagen()
    o = StijlOpzet()
    o.laad()
    o.kies(1)
    assert not o.tab.opslaan.isEnabled() and o.tab.opslaan.toolTip() == stijlen_tab.GEEN_SCHRIJFRECHT_TIP
    assert o.tab.toepassen.isEnabled()  # lezen en toepassen blijven werken


def test_een_laag_zonder_stijl_in_de_database_staat_in_de_lijst_en_is_op_te_slaan(monkeypatch):
    alleen_perceel = [RIJEN[2]]
    aanroepen = bewaard(monkeypatch, daarna=[*alleen_perceel, MIJN])
    gelezen(monkeypatch, *alleen_perceel)
    met_lagen()
    o = StijlOpzet(namen=["mijn"])
    o.laad()
    assert ("pand_actueel", []) in regels(o)
    o.kies_laag("pand_actueel")
    assert not o.tab.toepassen.isEnabled() and o.tab.toepassen.toolTip() == stijlen_tab.KIES_STIJL_TIP
    klik(o, o.tab.opslaan)
    assert aanroepen[0].tabel == "pand_actueel" and o.succes


def test_de_lijst_volgt_de_lagen_in_het_project_en_houdt_de_gekozen_laag(monkeypatch):
    gelezen(monkeypatch)
    o = StijlOpzet()
    o.laad()
    assert regels(o) == [] and o.tab.status.text() == stijlen_tab.GEEN_STIJLEN
    met_lagen()
    pomp(lambda: ("pand_actueel", []) in regels(o))
    assert o.tab.status.text() == ""
    o.kies_laag("pand_actueel")
    andere = next(la for sleutel, la in per_sleutel(QgsProject.instance()).items() if sleutel != PAND)
    aantal = len(regels(o))
    QgsProject.instance().removeMapLayer(andere.id())
    pomp(lambda: len(regels(o)) == aantal - 1)
    assert [r.text(0) for r in o.tab.boom.selectedItems()] == ["pand_actueel"] and o.tab.opslaan.isEnabled()
    QgsProject.instance().clear()
    pomp(lambda: regels(o) == [])
    assert o.tab.status.text() == stijlen_tab.GEEN_STIJLEN


def test_na_uitloggen_vult_het_project_de_lijst_niet(monkeypatch):
    gelezen(monkeypatch, *RIJEN)
    o = StijlOpzet()
    o.laad()
    met_lagen()  # de lijst staat klaar om bijgewerkt te worden
    o.ingelogd = False
    o.tab.sessie_bijgewerkt()
    for _ in range(50):
        QCoreApplication.processEvents()
    assert regels(o) == [] and o.tab._lagen == () and not o.tab.opslaan.isEnabled()


def test_zonder_gekozen_regel_staat_opslaan_uit(monkeypatch):
    gelezen(monkeypatch, *RIJEN, schrijven=False)
    o = StijlOpzet()
    o.laad()
    assert not o.tab.opslaan.isEnabled() and o.tab.opslaan.toolTip() == stijlen_tab.KIES_LAAG_TIP


def test_zonder_laag_in_het_project_staat_opslaan_uit(monkeypatch):
    gelezen(monkeypatch, *RIJEN)
    o = StijlOpzet()
    o.laad()
    o.kies(1)
    assert not o.tab.opslaan.isEnabled() and o.tab.opslaan.toolTip() == stijlen_tab.NIET_IN_PROJECT_TIP


def test_een_stijl_die_niet_te_lezen_is_gaat_niet_naar_de_database(monkeypatch):
    aanroepen = bewaard(monkeypatch)
    o = klaar_om_op_te_slaan(monkeypatch, "mijn")
    monkeypatch.setattr(stijlopslag, "stijl_van", lambda laag: None)
    o.tab.opslaan.click()
    assert o.meldingen == ["De stijl van de laag pand_actueel kon niet worden gelezen."]
    assert aanroepen == [] and o.succes == [] and not o.tab.bezig


def test_bij_twee_lagen_van_dezelfde_tabel_gaat_de_stijl_van_de_geselecteerde_naar_de_database(monkeypatch):
    aanroepen = bewaard(monkeypatch, daarna=[*RIJEN, MIJN])
    o = klaar_om_op_te_slaan(monkeypatch, "mijn")
    met_lagen(ANDER)
    _eerste, tweede = stijlopslag.lagen_voor(QgsProject.instance(), "pand_actueel", "geometrie")
    assert stijlopslag.pas_toe(tweede, "rood", qml_met_kleur("#ff0000"))
    # De lagen van de tabel hebben hier hetzelfde type; een ander type laat zien van welke laag het komt.
    monkeypatch.setattr(tweede, "wkbType", lambda: Qgis.WkbType.CurvePolygon, raising=False)
    o.geselecteerd = [tweede]
    klik(o, o.tab.opslaan)
    assert aanroepen[0].qml == stijlopslag.stijl_van(tweede)[0] and o.succes
    assert aanroepen[0].geometrietype == Qgis.WkbType.CurvePolygon


def test_een_wijziging_van_de_laag_tijdens_opslaan_verandert_de_stijl_van_de_klik_niet(monkeypatch):
    stand = trage_bewaar(monkeypatch)
    o = klaar_om_op_te_slaan(monkeypatch, "mijn")
    bij_de_klik = stijlopslag.stijl_van(laag(PAND))[0]
    o.tab.opslaan.click()
    pomp(stand.begonnen.is_set)
    assert o.tab.bezig
    assert not any(k.isEnabled() for k in (o.tab.opslaan, o.tab.toepassen, o.tab.vernieuw))
    QgsProject.instance().removeMapLayer(laag(PAND).id())
    stand.poort.set()
    pomp(lambda: not o.tab.bezig)
    assert stand.qml == [bij_de_klik]
    assert o.succes == ["mijn is opgeslagen als eigen stijl van pand_actueel."] and o.meldingen == []


@pytest.mark.parametrize("venster", ["naam", "bevestiging"])
@pytest.mark.parametrize("einde", ["uitloggen", "sluiten"])
def test_uitloggen_of_sluiten_terwijl_een_venster_open_staat_schrijft_niets(monkeypatch, einde, venster):
    aanroepen = bewaard(monkeypatch)
    o = klaar_om_op_te_slaan(monkeypatch)

    def weg():
        if einde == "uitloggen":
            o.ingelogd = False
            o.tab.sessie_bijgewerkt()
        else:
            o.tab.sluit()

    def vraag_naam(titel):
        if venster == "naam":
            weg()
        return "bouwjaar"

    def bevestig(vraag, knop):
        assert venster == "bevestiging"  # na het naamvenster komt er geen tweede vraag meer
        weg()
        return True

    monkeypatch.setattr(o.tab, "_vraag_naam", vraag_naam)
    monkeypatch.setattr(o.tab, "_bevestig", bevestig)
    o.tab.opslaan.click()
    assert aanroepen == [] and o.meldingen == [] and o.succes == [] and not o.tab.bezig


def test_uitloggen_tijdens_opslaan_geeft_niets_meer(monkeypatch):
    stand = trage_bewaar(monkeypatch)
    o = klaar_om_op_te_slaan(monkeypatch, "mijn")
    o.tab.opslaan.click()
    pomp(stand.begonnen.is_set)
    o.ingelogd = False
    o.tab.sessie_bijgewerkt()
    stand.poort.set()
    pomp(lambda: not o.tab._beheer.taken)
    assert o.meldingen == [] and o.succes == [] and regels(o) == [] and not o.tab.bezig


@pytest.mark.parametrize(
    "fout, melding",
    [
        (stijlopslag.Onbereikbaar(), stijlen_tab.ONBEREIKBAAR),
        (stijlopslag.AndereLogin(), stijlen_tab.ANDERE_LOGIN),
    ],
    ids=["onbereikbaar", "andere login"],
)
def test_een_bekende_fout_bij_het_opslaan_is_een_melding_en_leest_niet_opnieuw(monkeypatch, fout, melding):
    bewaard(monkeypatch, gelukt=fout)
    o = klaar_om_op_te_slaan(monkeypatch, "mijn")
    voor, gelezen_na = regels(o), gelezen(monkeypatch, *RIJEN)
    klik(o, o.tab.opslaan)
    assert o.meldingen == [melding] and o.succes == [] and gelezen_na == []
    assert regels(o) == voor and o.tab.opslaan.isEnabled() and o.tab.vernieuw.isEnabled()


def test_een_onbereikbare_database_bij_het_opnieuw_lezen_is_geen_succes(monkeypatch):
    o = klaar_om_op_te_slaan(monkeypatch, "mijn")

    def kapot(verbinding, gebruiker):
        raise stijlopslag.Onbereikbaar()

    bewaard(monkeypatch)
    monkeypatch.setattr(stijlopslag, "lees", kapot)
    klik(o, o.tab.opslaan)
    assert o.meldingen == [stijlen_tab.ONBEREIKBAAR] and o.succes == [] and o.tab.opslaan.isEnabled()


@pytest.mark.parametrize("stap", ["taak", "terugroep"])
def test_een_onverwachte_fout_bij_opslaan_noemt_alleen_het_type_in_het_logboek(monkeypatch, stap):
    bewaard(monkeypatch, gelukt=RuntimeError("geheim") if stap == "taak" else True)
    o = klaar_om_op_te_slaan(monkeypatch, "mijn")
    if stap == "terugroep":

        def kapot(rijen, ook=()):
            raise RuntimeError("geheim")

        monkeypatch.setattr(stijlen, "per_laag", kapot)
    logboek = logboek_volgen()
    klik(o, o.tab.opslaan)
    assert o.meldingen == [stijlen_tab.SCHRIJVEN_MISLUKT] and o.succes == []
    assert "Stijl opslaan: RuntimeError" in logboek and not any("geheim" in t for t in logboek)
    assert o.tab.opslaan.isEnabled() and o.tab.vernieuw.isEnabled()


@pytest.mark.parametrize("antwoord, naam", [(("mijn", True), "mijn"), (("mijn", False), None)])
def test_het_naamvenster_noemt_de_laag_en_geeft_bij_annuleren_niets(monkeypatch, antwoord, naam):
    vragen = []

    def get_text(parent, titel, label):
        vragen.append((titel, label))
        return antwoord

    monkeypatch.setattr(stijlen_tab.QInputDialog, "getText", get_text)
    assert stijlen_tab.vraag_naam(None, "pand_actueel") == naam
    assert vragen == [("Opslaan als eigen stijl", "Naam van de stijl voor pand_actueel:")]


def test_het_bevestigvenster_heeft_annuleren_als_standaard():
    box, doen = stijlen_tab.bevestig_venster(None, "Overschrijven?", "Overschrijven")
    assert box.text() == "Overschrijven?" and doen.text() == "Overschrijven"
    assert box.defaultButton().text() == "Annuleren" and box.escapeButton() is box.defaultButton()


@pytest.mark.parametrize("knop, ja", [("Overschrijven", True), ("Annuleren", False)])
def test_bevestigen_is_alleen_ja_met_de_knop_van_de_actie(monkeypatch, knop, ja):
    assert callable(stijlen_tab.Bevestigvraag.exec)  # bestaat in PyQt5 en PyQt6

    def kies_knop(box):  # in plaats van het modale venster te tonen
        next(b for b in box.buttons() if b.text() == knop).click()

    monkeypatch.setattr(stijlen_tab.Bevestigvraag, "exec", kies_knop)
    assert stijlen_tab.bevestig(None, "Overschrijven?", "Overschrijven") is ja


# -- de standaard kiezen en verwijderen ------------------------------------------------------------------


EIGEN = rij(4, "perceel", "begrenzing", "groen", False, "ik", "2026-12-04 10:00:00", True)
KNOP_EN_ACTIE = [
    ("maak_standaard", "maak_standaard"),
    ("geen_standaard", "geen_standaard"),
    ("verwijderen", "verwijder"),
]


def rijknoppen(o):
    return o.tab.maak_standaard, o.tab.geen_standaard, o.tab.verwijderen


def actie(monkeypatch, naam, gelukt=True, daarna=None):
    """Als `bewaard`, voor `stijlopslag.<naam>` op één rij: `maak_standaard`, `geen_standaard` of `verwijder`."""
    aanroepen = []

    def wijzig(verbinding, gebruiker, stijl_id):
        aanroepen.append(
            SimpleNamespace(
                verbinding=verbinding, gebruiker=gebruiker, stijl_id=stijl_id, thread=threading.current_thread()
            )
        )
        if isinstance(gelukt, Exception):
            raise gelukt
        if daarna is not None:
            gelezen(monkeypatch, *daarna)
        return gelukt

    monkeypatch.setattr(stijlopslag, naam, wijzig)
    return aanroepen


def met_eigen_stijl(monkeypatch, knop):
    """Een geladen tabblad met de eigen stijl "groen" (id 4) gekozen, in een stand waarin `knop` aan staat."""
    vlag = knop == "geen_standaard"
    gelezen(monkeypatch, *RIJEN, rij(4, "perceel", "begrenzing", "groen", vlag, "ik", "2026-12-04 10:00:00", True))
    o = StijlOpzet()
    o.laad()
    o.kies(4)
    return o


def test_maak_standaard_zet_de_eigen_stijl_als_standaard(monkeypatch):
    nu = rij(4, "perceel", "begrenzing", "groen", True, "ik", "2026-12-29 10:00:00", True)
    aanroepen = actie(monkeypatch, "maak_standaard", daarna=[*RIJEN, nu])
    o = met_eigen_stijl(monkeypatch, "maak_standaard")
    klik(o, o.tab.maak_standaard)
    (a,) = aanroepen
    assert (a.verbinding, a.gebruiker, a.stijl_id) == (o.tab._verbinding, LOGIN["username"], 4)
    assert a.thread is not threading.main_thread()
    assert o.succes == ["groen is nu de standaard van perceel."] and o.meldingen == []
    assert ("perceel", [("groen", "eigen", "●"), ("rood", "collega", "")]) in regels(o)
    assert o.tab.boom.currentItem().data(0, stijlen_tab.STIJL_ID) == 4
    assert not o.tab.maak_standaard.isEnabled() and o.tab.geen_standaard.isEnabled()


def test_maak_standaard_is_pas_gelukt_als_een_nieuwe_laag_de_stijl_krijgt(monkeypatch):
    # De vlag staat aan, maar een collega koos intussen later: een nieuwe laag krijgt die stijl.
    mijn = rij(4, "perceel", "begrenzing", "groen", True, "ik", "2026-12-29 10:00:00", True)
    later = rij(3, "perceel", "begrenzing", "rood", True, "zij", "2026-12-29 10:00:01", False)
    actie(monkeypatch, "maak_standaard", daarna=[*RIJEN[:2], later, mijn])
    o = met_eigen_stijl(monkeypatch, "maak_standaard")
    klik(o, o.tab.maak_standaard)
    assert o.meldingen == [stijlen_tab.NIET_OPGESLAGEN] and o.succes == []


def test_een_eigen_standaard_die_niet_meer_wint_kan_opnieuw_standaard_worden(monkeypatch):
    mijn = rij(4, "perceel", "begrenzing", "groen", True, "ik", "2026-12-01 10:00:00", True)
    later = rij(3, "perceel", "begrenzing", "rood", True, "zij", "2026-12-05 10:00:00", False)
    gelezen(monkeypatch, *RIJEN[:2], later, mijn)
    o = StijlOpzet()
    o.laad()
    o.kies(4)
    assert o.tab.maak_standaard.isEnabled() and o.tab.geen_standaard.isEnabled()


def test_geen_standaard_meer_zet_de_vlag_uit(monkeypatch):
    uit = rij(2, "pand_actueel", "geometrie", "bouwjaar", False, "ik", "2026-12-02 10:00:00", True)
    gelezen(monkeypatch, *RIJEN)
    aanroepen = actie(monkeypatch, "geen_standaard", daarna=[RIJEN[0], uit, RIJEN[2]])
    o = StijlOpzet()
    o.laad()
    o.kies(2)
    klik(o, o.tab.geen_standaard)
    (a,) = aanroepen
    assert (a.gebruiker, a.stijl_id) == (LOGIN["username"], 2) and a.thread is not threading.main_thread()
    assert o.succes == ["bouwjaar is geen standaard meer van pand_actueel."] and o.meldingen == []
    assert ("pand_actueel", [("motomo: standaard", "motomo", "●"), ("bouwjaar", "eigen", "")]) in regels(o)


def test_verwijderen_vraagt_eerst_en_haalt_de_stijl_uit_de_lijst(monkeypatch):
    aanroepen = actie(monkeypatch, "verwijder", daarna=RIJEN)
    o = met_eigen_stijl(monkeypatch, "verwijderen")
    o.ja = False
    o.tab.verwijderen.click()
    assert aanroepen == [] and not o.tab.bezig and o.meldingen == [] and o.succes == []
    assert o.bevestigingen == [
        ("De stijl groen van de laag perceel verwijderen? Dat kan niet ongedaan worden gemaakt.", "Verwijderen")
    ]
    o.ja = True
    klik(o, o.tab.verwijderen)
    (a,) = aanroepen
    assert (a.gebruiker, a.stijl_id) == (LOGIN["username"], 4) and a.thread is not threading.main_thread()
    assert o.succes == ["groen is verwijderd."] and o.meldingen == []
    assert ("perceel", [("rood", "collega", "")]) in regels(o)


@pytest.mark.parametrize("knop, naam", KNOP_EN_ACTIE)
def test_raakt_de_actie_geen_rij_dan_is_het_niet_opgeslagen_en_is_de_lijst_bij(monkeypatch, knop, naam):
    actie(monkeypatch, naam, gelukt=False, daarna=RIJEN)  # de rij is intussen weg
    o = met_eigen_stijl(monkeypatch, knop)
    klik(o, getattr(o.tab, knop))
    assert o.meldingen == [stijlen_tab.NIET_OPGESLAGEN] and o.succes == []
    assert ("perceel", [("rood", "collega", "")]) in regels(o)


@pytest.mark.parametrize(
    "knop, naam, vlag",
    [("maak_standaard", "maak_standaard", False), ("geen_standaard", "geen_standaard", True)],
)
def test_staat_de_vlag_na_de_actie_niet_goed_dan_is_het_niet_opgeslagen(monkeypatch, knop, naam, vlag):
    ongewijzigd = rij(4, "perceel", "begrenzing", "groen", vlag, "ik", "2026-12-04 10:00:00", True)
    actie(monkeypatch, naam, daarna=[*RIJEN, ongewijzigd])
    o = met_eigen_stijl(monkeypatch, knop)
    klik(o, getattr(o.tab, knop))
    assert o.meldingen == [stijlen_tab.NIET_OPGESLAGEN] and o.succes == []


def test_een_stijl_die_er_na_verwijderen_nog_staat_is_niet_opgeslagen(monkeypatch):
    actie(monkeypatch, "verwijder", daarna=[*RIJEN, EIGEN])
    o = met_eigen_stijl(monkeypatch, "verwijderen")
    klik(o, o.tab.verwijderen)
    assert o.meldingen == [stijlen_tab.NIET_OPGESLAGEN] and o.succes == []


def test_een_stijl_die_na_geen_standaard_meer_weg_is_is_niet_opgeslagen(monkeypatch):
    actie(monkeypatch, "geen_standaard", daarna=RIJEN)
    o = met_eigen_stijl(monkeypatch, "geen_standaard")
    klik(o, o.tab.geen_standaard)
    assert o.meldingen == [stijlen_tab.NIET_OPGESLAGEN] and o.succes == []


@pytest.mark.parametrize("knop, naam", KNOP_EN_ACTIE)
def test_een_verbinding_van_een_andere_login_is_een_melding_en_leest_niet_opnieuw(monkeypatch, knop, naam):
    actie(monkeypatch, naam, gelukt=stijlopslag.AndereLogin())
    o = met_eigen_stijl(monkeypatch, knop)
    voor, gelezen_na = regels(o), gelezen(monkeypatch, *RIJEN)
    klik(o, getattr(o.tab, knop))
    assert o.meldingen == [stijlen_tab.ANDERE_LOGIN] and o.succes == [] and gelezen_na == []
    assert regels(o) == voor and getattr(o.tab, knop).isEnabled() and o.tab.vernieuw.isEnabled()


@pytest.mark.parametrize("einde", ["uitloggen", "ander lid", "sluiten"])
def test_uitloggen_of_sluiten_tijdens_de_vraag_om_te_verwijderen_schrijft_niets(monkeypatch, einde):
    aanroepen = actie(monkeypatch, "verwijder", daarna=RIJEN)
    o = met_eigen_stijl(monkeypatch, "verwijderen")

    def bevestig(vraag, knop):
        if einde == "sluiten":
            o.tab.sluit()
            return True
        o.ingelogd = False
        o.tab.sessie_bijgewerkt()
        if einde == "ander lid":  # logt in en laadt terwijl de vraag nog openstaat
            o.ingelogd = True
            o.laad()
            assert o.tab._verbinding is not None
        return True

    monkeypatch.setattr(o.tab, "_bevestig", bevestig)
    o.tab.verwijderen.click()
    assert not o.tab.bezig and not o.tab._beheer.taken
    assert aanroepen == [] and o.meldingen == [] and o.succes == []


@pytest.mark.parametrize("stijl_id, hint", [(1, stijlen_tab.VAN_MOTOMO_TIP), (3, stijlen_tab.VAN_COLLEGA_TIP)])
def test_een_stijl_van_een_ander_is_niet_te_wijzigen(monkeypatch, stijl_id, hint):
    andere_kolom = rij(3, "pand_actueel", "geometrie", "rood", False, "zij", "2026-12-03 10:00:00", False)
    gelezen(monkeypatch, *RIJEN[:2], andere_kolom)  # beide stijlen op een laag die in het project staat
    met_lagen()
    o = StijlOpzet()
    o.laad()
    o.kies(stijl_id)
    for knop in rijknoppen(o):
        assert not knop.isEnabled() and knop.toolTip() == hint
    assert o.tab.toepassen.isEnabled() and o.tab.opslaan.isEnabled()


@pytest.mark.parametrize("stijl_id", [1, 2, 3])
def test_zonder_schrijfrecht_staan_de_drie_knoppen_uit_met_de_reden(monkeypatch, stijl_id):
    gelezen(monkeypatch, *RIJEN, schrijven=False)
    o = StijlOpzet()
    o.laad()
    o.kies(stijl_id)
    for knop in rijknoppen(o):
        assert not knop.isEnabled() and knop.toolTip() == stijlen_tab.GEEN_SCHRIJFRECHT_TIP


@pytest.mark.parametrize("schrijven", [True, False])
def test_zonder_gekozen_stijl_staan_de_drie_knoppen_uit(monkeypatch, schrijven):
    gelezen(monkeypatch, *RIJEN, schrijven=schrijven)
    o = StijlOpzet()
    o.laad()
    for keuze in (lambda: None, lambda: o.kies_laag("perceel")):  # niets, en een laagregel
        keuze()
        for knop in rijknoppen(o):
            assert not knop.isEnabled() and knop.toolTip() == stijlen_tab.KIES_STIJL_TIP


def test_de_knoppen_volgen_de_vlag_van_de_eigen_stijl(monkeypatch):
    gelezen(monkeypatch, *RIJEN, EIGEN)
    o = StijlOpzet()
    o.laad()
    o.kies(2)  # eigen en de standaard
    assert not o.tab.maak_standaard.isEnabled() and o.tab.maak_standaard.toolTip() == stijlen_tab.AL_STANDAARD_TIP
    assert o.tab.geen_standaard.isEnabled() and o.tab.verwijderen.isEnabled()
    assert o.tab.geen_standaard.toolTip() == o.tab.verwijderen.toolTip() == ""
    o.kies(4)  # eigen, geen standaard
    assert o.tab.maak_standaard.isEnabled() and o.tab.maak_standaard.toolTip() == ""
    assert not o.tab.geen_standaard.isEnabled() and o.tab.geen_standaard.toolTip() == stijlen_tab.GEEN_STANDAARD_TIP
    assert o.tab.verwijderen.isEnabled()


def test_tijdens_het_schrijven_staan_de_drie_knoppen_uit(monkeypatch):
    # Eigen, met de vlag aan maar niet de winnaar: dan staan alle drie de knoppen aan.
    mijn = rij(4, "perceel", "begrenzing", "groen", True, "ik", "2026-12-01 10:00:00", True)
    later = rij(3, "perceel", "begrenzing", "rood", True, "zij", "2026-12-05 10:00:00", False)
    gelezen(monkeypatch, *RIJEN[:2], later, mijn)
    begonnen, poort = threading.Event(), threading.Event()

    def traag(verbinding, gebruiker, stijl_id):
        begonnen.set()
        poort.wait(5)
        return True

    monkeypatch.setattr(stijlopslag, "geen_standaard", traag)
    o = StijlOpzet()
    o.laad()
    o.kies(4)
    assert all(knop.isEnabled() for knop in rijknoppen(o))
    o.tab.geen_standaard.click()
    pomp(begonnen.is_set)
    assert not any(knop.isEnabled() for knop in rijknoppen(o))
    poort.set()
    pomp(lambda: not o.tab.bezig)
    assert all(knop.isEnabled() for knop in rijknoppen(o))


# -- in een offline kopie (motomoio/core#4839) -------------------------------------------------------------


def open_offline(o):
    """Een offline kopie als het open project, zoals het dock het meldt."""
    QgsProject.instance().clear()
    o.tab.project_gesloten()
    assert QgsProject.instance().writeEntry(*EIGENSCHAP, '{"projecten": []}')
    o.tab.project_geopend()


def sluit_project(o):
    QgsProject.instance().clear()
    o.tab.project_gesloten()


def offline_regel_te_zien(o):
    return o.tab.offline.isVisibleTo(o.tab)


@pytest.mark.parametrize("ingelogd", [True, False])
def test_stijlen_zegt_het_in_een_regel(monkeypatch, ingelogd):
    gelezen(monkeypatch, *RIJEN)
    o = StijlOpzet(ingelogd=ingelogd)
    o.tab.sessie_bijgewerkt()
    o.tab.project_geopend()  # een gewoon project
    assert not offline_regel_te_zien(o)

    open_offline(o)
    assert offline_regel_te_zien(o)
    regel = "Dit is een offline kopie. Stijlen uit de database werken alleen voor databaselagen."
    assert o.tab.offline.text() == stijlen_tab.OFFLINE_REGEL == regel
    o.tab.show()
    if ingelogd:
        pomp(lambda: not o.tab.bezig)
        assert [titel for titel, _stijlen in regels(o)] == ["pand_actueel", "perceel"]
    assert offline_regel_te_zien(o) and o.meldingen == []

    sluit_project(o)
    assert not offline_regel_te_zien(o)


def test_een_tabblad_dat_later_komt_toont_de_regel_meteen():
    assert QgsProject.instance().writeEntry(*EIGENSCHAP, '{"projecten": []}')
    assert offline_regel_te_zien(StijlOpzet())


@pytest.fixture(params=["geen antwoord", "geen sessie", "database"])
def geen_verbinding(request, monkeypatch):
    """(routes, de melding ervan) als er vanaf hier geen verbinding of geen sessie is."""
    gelezen(monkeypatch, *RIJEN)
    if request.param == "geen antwoord":
        return ZetOpRoutes(delivery=ApiError(0, None, "Geen verbinding met motomo.")), "Geen verbinding met motomo."
    if request.param == "geen sessie":
        monkeypatch.setattr(FakeTokens, "refresh", lambda self: False)
        return ZetOpRoutes(delivery=json_response(401, {})), NotLoggedIn().message

    def kapot(verbinding, gebruiker):
        raise stijlopslag.Onbereikbaar()

    monkeypatch.setattr(stijlopslag, "lees", kapot)
    return ZetOpRoutes(), stijlen_tab.ONBEREIKBAAR


def toon(o):
    o.tab.sessie_bijgewerkt()
    o.tab.show()
    assert o.tab.bezig
    pomp(lambda: not o.tab.bezig)


def test_vanzelf_laden_zonder_verbinding_is_stil_in_een_offline_project(geen_verbinding):
    routes, melding = geen_verbinding
    o = StijlOpzet(routes)
    open_offline(o)
    toon(o)
    assert o.meldingen == [] and o.tab.status.text() == "" and offline_regel_te_zien(o)

    o.tab.vernieuw.click()  # wie zelf klikt krijgt wel antwoord
    pomp(lambda: not o.tab.bezig)
    assert o.meldingen == [melding]


def test_vanzelf_laden_zonder_verbinding_blijft_een_melding_in_een_gewoon_project(geen_verbinding):
    routes, melding = geen_verbinding
    o = StijlOpzet(routes)
    toon(o)
    assert o.meldingen == [melding]


def test_een_andere_fout_bij_vanzelf_laden_blijft_offline_een_melding():
    o = StijlOpzet(ZetOpRoutes(delivery=json_response(500, {"statusCode": 500, "message": "stuk"})))
    open_offline(o)
    toon(o)
    assert len(o.meldingen) == 1


@pytest.mark.parametrize("daarna", ["leeg project", "opnieuw tonen"])
def test_na_stil_mislukken_laadt_het_tabblad_later_opnieuw(monkeypatch, daarna):
    """Zonder melding en zonder lijst zou het tabblad anders leeg blijven zonder uitleg."""
    gelezen(monkeypatch, *RIJEN)
    routes = ZetOpRoutes()
    levering = routes.antwoorden["/delivery"]
    routes.antwoorden["/delivery"] = ApiError(0, None, "Geen verbinding met motomo.")
    o = StijlOpzet(routes)
    open_offline(o)
    toon(o)
    assert o.meldingen == [] and not o.tab.bezig  # niet steeds opnieuw
    routes.antwoorden["/delivery"] = levering
    if daarna == "leeg project":
        sluit_project(o)
    else:
        o.tab.hide()
        o.tab.show()
    pomp(lambda: not o.tab.bezig and len(regels(o)) == 2)
    assert o.meldingen == []
