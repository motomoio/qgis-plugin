# SPDX-License-Identifier: GPL-2.0-or-later
import time

from qgis.PyQt.QtCore import QCoreApplication
from qgis.PyQt.QtWidgets import QWidget

from motomo import config
from motomo.api.errors import ApiError
from motomo.auth.loopback import LoginCancelled, LoginTimedOut
from motomo.auth.oauth import Session
from motomo.auth.store import OPSLAAN_MISLUKT, SessionStoreError
from motomo.ui.login_panel import LoginPanel


class FakeSession:
    def __init__(self, ingelogd=False):
        self.huidig = Session("t", time.time() + 3600, "Gemeente Utrecht", "Mila") if ingelogd else None
        self.on_logged_out = None
        self.on_session_changed = None
        self.opgeslagen = False
        self.refresh_resultaat = False
        self.refreshes = 0
        self.logins = 0
        self.logouts = 0
        self.fout = None
        self.wacht_op_annuleren = False
        self.volgende = Session("t2", time.time() + 3600, "Provincie Utrecht", "Sem")

    def session(self):
        return self.huidig

    def login(self, cancelled=lambda: False):
        self.logins += 1
        if self.wacht_op_annuleren:
            einde = time.monotonic() + 5
            while not cancelled() and time.monotonic() < einde:
                time.sleep(0.02)
            raise LoginCancelled()
        if self.fout:
            raise self.fout
        self.huidig = self.volgende
        return self.huidig

    def has_stored_session(self):
        return self.opgeslagen

    def refresh(self):
        self.refreshes += 1
        if self.refresh_resultaat:
            self.huidig = self.volgende
        return self.refresh_resultaat

    def logout(self):
        self.logouts += 1
        self.huidig = None


def pomp(voorwaarde, seconden=5):
    einde = time.monotonic() + seconden
    while time.monotonic() < einde:
        QCoreApplication.processEvents()
        if voorwaarde():
            return
        time.sleep(0.01)
    raise AssertionError("voorwaarde niet bereikt")


def panel(sessie, geopend=None):
    ouder = QWidget()
    p = LoginPanel(sessie, ouder, open_url=(geopend.append if geopend is not None else (lambda url: None)))
    p._ouder = ouder  # houdt het ouderwidget in leven
    return p


def knoppen(p):
    return {naam: not getattr(p, naam).isHidden() for naam in ("inloggen", "toegang", "wissel", "annuleren")}


def test_niet_ingelogd_toont_inloggen_en_toegang_aanvragen():
    p = panel(FakeSession())
    assert p.status.text() == "Niet ingelogd"
    assert knoppen(p) == {"inloggen": True, "toegang": True, "wissel": False, "annuleren": False}


def test_ingelogd_toont_naam_organisatie_en_wissel():
    p = panel(FakeSession(ingelogd=True))
    assert p.status.text() == "Mila · Gemeente Utrecht"
    assert knoppen(p) == {"inloggen": False, "toegang": False, "wissel": True, "annuleren": False}


def test_toegang_aanvragen_opent_de_mailto():
    geopend = []
    p = panel(FakeSession(), geopend)
    p.toegang.click()
    assert geopend == [config.REQUEST_MAILTO]


def test_inloggen_loopt_in_een_taak_en_wisselt_de_knoppen():
    sessie = FakeSession()
    p = panel(sessie)
    p.inloggen.click()
    assert knoppen(p)["annuleren"] and not knoppen(p)["inloggen"]
    pomp(lambda: knoppen(p)["wissel"])
    assert p.status.text() == "Sem · Provincie Utrecht"
    assert sessie.logins == 1
    assert knoppen(p) == {"inloggen": False, "toegang": False, "wissel": True, "annuleren": False}


def test_wissel_logt_uit_en_weer_in():
    sessie = FakeSession(ingelogd=True)
    p = panel(sessie)
    p.wissel.click()
    pomp(lambda: p.status.text() == "Sem · Provincie Utrecht")
    assert (sessie.logouts, sessie.logins) == (1, 1)


def test_annuleren_stopt_de_login_zonder_melding():
    sessie = FakeSession()
    sessie.wacht_op_annuleren = True
    p = panel(sessie)
    p.inloggen.click()
    pomp(lambda: sessie.logins == 1)
    p.annuleren.click()
    pomp(lambda: knoppen(p)["inloggen"])
    assert p.status.text() == "Niet ingelogd"
    assert p.melding.isHidden()


def test_mislukte_login_toont_de_melding_en_de_knoppen_komen_terug():
    sessie = FakeSession()
    sessie.fout = ApiError(0, None, "Geen verbinding met motomo.")
    p = panel(sessie)
    p.inloggen.click()
    pomp(lambda: knoppen(p)["inloggen"])
    assert p.melding.text() == "Geen verbinding met motomo."
    assert not p.melding.isHidden()


def test_een_sessie_die_niet_bewaard_kan_worden_toont_de_reden():
    sessie = FakeSession()
    sessie.fout = SessionStoreError(OPSLAAN_MISLUKT)
    p = panel(sessie)
    p.inloggen.click()
    pomp(lambda: knoppen(p)["inloggen"])
    assert p.melding.text() == OPSLAAN_MISLUKT


def test_wissel_toont_de_reden_als_uitloggen_niet_bewaard_kan_worden():
    sessie = FakeSession(ingelogd=True)

    def logout():
        raise SessionStoreError(OPSLAAN_MISLUKT)

    sessie.logout = logout
    p = panel(sessie)
    p.wissel.click()
    assert p.melding.text() == OPSLAAN_MISLUKT
    assert sessie.logins == 0


def test_time_out_toont_een_melding():
    sessie = FakeSession()
    sessie.fout = LoginTimedOut()
    p = panel(sessie)
    p.inloggen.click()
    pomp(lambda: knoppen(p)["inloggen"])
    assert "te lang" in p.melding.text()


def test_verlopen_sessie_gaat_naar_niet_ingelogd_met_melding():
    sessie = FakeSession(ingelogd=True)
    p = panel(sessie)
    sessie.huidig = None
    sessie.on_logged_out("Je sessie bij motomo is verlopen. Log opnieuw in.")
    pomp(lambda: knoppen(p)["inloggen"])
    assert p.status.text() == "Niet ingelogd"
    assert "opnieuw in" in p.melding.text()


def test_shutdown_breekt_een_lopende_login_af():
    sessie = FakeSession()
    sessie.wacht_op_annuleren = True
    p = panel(sessie)
    p.inloggen.click()
    pomp(lambda: sessie.logins == 1)
    p.shutdown()
    pomp(lambda: p._task is None)


def test_opstart_met_refresh_token_hervat_stil_en_toont_daarna_ingelogd():
    sessie = FakeSession()
    sessie.opgeslagen = True
    sessie.refresh_resultaat = True
    p = panel(sessie)
    assert p.status.text() == "Sessie hervatten…"
    assert not any(knoppen(p).values())
    pomp(lambda: knoppen(p)["wissel"])
    assert p.status.text() == "Sem · Provincie Utrecht"
    assert sessie.refreshes == 1


def test_opstart_met_mislukte_hervatting_toont_niet_ingelogd_zonder_melding():
    sessie = FakeSession()
    sessie.opgeslagen = True
    p = panel(sessie)
    pomp(lambda: knoppen(p)["inloggen"])
    assert p.status.text() == "Niet ingelogd"
    assert p.melding.isHidden()


def test_opstart_zonder_refresh_token_doet_geen_netwerk():
    sessie = FakeSession()
    p = panel(sessie)
    assert sessie.refreshes == 0
    assert p.status.text() == "Niet ingelogd"


def test_sessie_die_ontstaat_door_verversen_werkt_het_paneel_bij():
    sessie = FakeSession()
    p = panel(sessie)
    sessie.huidig = sessie.volgende
    sessie.on_session_changed()
    pomp(lambda: knoppen(p)["wissel"])
    assert p.status.text() == "Sem · Provincie Utrecht"
