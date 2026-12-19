# SPDX-License-Identifier: GPL-2.0-or-later
"""De UI-kant van stapsgewijze toestemming: het venster en de ingang SchrijfActie (taken + venster + herhaling)."""

from __future__ import annotations

import threading
import time

from qgis.PyQt.QtCore import QCoreApplication
from qgis.PyQt.QtWidgets import QMessageBox, QWidget

from motomo.auth.schrijfrecht import NietUitgevoerd, ToestemmingNodig
from motomo.ui.schrijven import GEANNULEERD, UITLEG, VRAAG, SchrijfActie, toestemmingsvenster, vraag_in_venster
from motomo.ui.taken import TaakBeheer


def pomp(voorwaarde, seconden=5):
    einde = time.monotonic() + seconden
    while time.monotonic() < einde:
        QCoreApplication.processEvents()
        if voorwaarde():
            return
        time.sleep(0.01)
    raise AssertionError("voorwaarde niet bereikt")


class NepRecht:
    """Schrijfrecht zonder netwerk: `heeft` zegt of de sessie de scope heeft."""

    def __init__(self, heeft=False, toestemming=True, vertraging_s=0.0):
        self.heeft = heeft
        self.toestemming = toestemming
        self.vertraging_s = vertraging_s
        self.vragen = 0
        self.lock = threading.Lock()

    def probeer(self, aanroep):
        if not self.heeft:
            raise ToestemmingNodig(0, na_weigering=False)
        return aanroep()

    def met_toestemming(self, aanroep, cancelled=lambda: False, stand=None):
        with self.lock:
            self.vragen += 1
        time.sleep(self.vertraging_s)
        if not self.toestemming:
            raise NietUitgevoerd("Je gaf geen toestemming om je catalogus te wijzigen. Er is niets gewijzigd.")
        self.heeft = True
        return aanroep()

    def na_toestemming(self, aanroep):
        return aanroep()


class Vraag:
    """Speelt het venster: onthoudt elke vraag; `antwoord` geeft Doorgaan (True) of Annuleren (False)."""

    def __init__(self, antwoord=None):
        self.antwoord = antwoord
        self.open: list = []
        self.keer = 0

    def __call__(self, terug):
        self.keer += 1
        self.gesloten = False
        if self.antwoord is None:
            self.open.append(terug)  # de gebruiker heeft nog niet gekozen
        else:
            terug(self.antwoord)

        def sluit():
            self.gesloten = True

        return sluit


def actie(recht, vraag):
    taken = TaakBeheer()
    return SchrijfActie(taken, recht, vraag), taken


def uitkomsten():
    lijst = []
    return lijst, lambda fout, resultaat: lijst.append((fout, resultaat))


def test_met_scope_geen_venster_en_direct_het_resultaat():
    recht, vraag = NepRecht(heeft=True), Vraag()
    schrijf, _ = actie(recht, vraag)
    lijst, klaar = uitkomsten()
    schrijf.start("motomo: schrijven", lambda: "gedaan", klaar)
    pomp(lambda: lijst)
    assert lijst == [(None, "gedaan")]
    assert vraag.keer == 0 and recht.vragen == 0


def test_zonder_scope_venster_doorgaan_toestemming_en_een_herhaling():
    recht, vraag = NepRecht(), Vraag(antwoord=True)
    schrijf, _ = actie(recht, vraag)
    aanroepen = []
    lijst, klaar = uitkomsten()
    schrijf.start("motomo: schrijven", lambda: aanroepen.append(1) or "gedaan", klaar)
    pomp(lambda: lijst)
    assert lijst == [(None, "gedaan")]
    assert vraag.keer == 1 and recht.vragen == 1
    assert aanroepen == [1]


def test_annuleren_in_het_venster_meldt_niet_uitgevoerd_zonder_browser():
    recht, vraag = NepRecht(), Vraag(antwoord=False)
    schrijf, _ = actie(recht, vraag)
    lijst, klaar = uitkomsten()
    schrijf.start("motomo: schrijven", lambda: "gedaan", klaar)
    pomp(lambda: lijst)
    [(fout, resultaat)] = lijst
    assert isinstance(fout, NietUitgevoerd) and str(fout) == GEANNULEERD
    assert resultaat is None
    assert recht.vragen == 0


def test_weigeren_in_de_browser_meldt_niet_uitgevoerd():
    recht, vraag = NepRecht(toestemming=False), Vraag(antwoord=True)
    schrijf, _ = actie(recht, vraag)
    lijst, klaar = uitkomsten()
    schrijf.start("motomo: schrijven", lambda: "gedaan", klaar)
    pomp(lambda: lijst)
    [(fout, _)] = lijst
    assert isinstance(fout, NietUitgevoerd)
    assert "niets gewijzigd" in str(fout)


def test_twee_acties_tegelijk_een_venster_en_een_toestemming():
    recht, vraag = NepRecht(vertraging_s=0.2), Vraag()
    schrijf, _ = actie(recht, vraag)
    lijst, klaar = uitkomsten()
    schrijf.start("motomo: schrijven", lambda: "een", klaar)
    schrijf.start("motomo: schrijven", lambda: "twee", klaar)
    pomp(lambda: vraag.keer == 1)
    QCoreApplication.processEvents()
    time.sleep(0.1)
    QCoreApplication.processEvents()
    assert vraag.keer == 1  # de tweede wacht op het eerste venster
    vraag.open[0](True)
    pomp(lambda: len(lijst) == 2)
    assert sorted(r for _, r in lijst) == ["een", "twee"]
    assert vraag.keer == 1 and recht.vragen == 1


def test_twee_acties_tegelijk_en_annuleren_geeft_beide_niet_uitgevoerd():
    recht, vraag = NepRecht(), Vraag()
    schrijf, _ = actie(recht, vraag)
    lijst, klaar = uitkomsten()
    schrijf.start("motomo: schrijven", lambda: "een", klaar)
    schrijf.start("motomo: schrijven", lambda: "twee", klaar)
    pomp(lambda: vraag.keer == 1 and len(vraag.open) == 1)
    time.sleep(0.1)
    QCoreApplication.processEvents()
    vraag.open[0](False)
    pomp(lambda: len(lijst) == 2)
    assert all(isinstance(f, NietUitgevoerd) for f, _ in lijst)
    assert recht.vragen == 0


def test_na_annuleren_van_de_taken_vraagt_een_nieuwe_actie_weer():
    recht, vraag = NepRecht(vertraging_s=0.3), Vraag(antwoord=True)
    schrijf, taken = actie(recht, vraag)
    lijst, klaar = uitkomsten()
    schrijf.start("motomo: schrijven", lambda: "een", klaar)
    pomp(lambda: recht.vragen == 1)
    taken.annuleer()  # het tabblad sluit: de terugroep vervalt
    pomp(lambda: not taken.taken)
    recht.heeft = False
    schrijf.start("motomo: schrijven", lambda: "twee", klaar)
    pomp(lambda: lijst)
    assert lijst == [(None, "twee")]
    assert vraag.keer == 2


def test_het_venster_legt_in_gewone_woorden_uit_wat_er_gevraagd_wordt():
    ouder = QWidget()
    box = toestemmingsvenster(ouder)
    assert box.text() == VRAAG == "motomo vraagt toestemming om je catalogus te wijzigen."
    assert box.informativeText() == UITLEG
    knoppen = {k.text(): box.buttonRole(k) for k in box.buttons()}
    assert knoppen == {"Doorgaan": QMessageBox.ButtonRole.AcceptRole, "Annuleren": QMessageBox.ButtonRole.RejectRole}
    assert box.escapeButton().text() == "Annuleren"
    assert box.defaultButton().text() == "Doorgaan"


def test_vraag_in_venster_geeft_doorgaan_en_annuleren_door_zonder_te_blokkeren():
    ouder = QWidget()
    vraag = vraag_in_venster(ouder)
    for knop, verwacht in (("Doorgaan", True), ("Annuleren", False)):
        antwoorden = []
        vraag(antwoorden.append)  # keert meteen terug: het venster is open, niet in een eigen lus
        box = vraag.venster
        assert box is not None and box.isVisible()
        [doel] = [k for k in box.buttons() if k.text() == knop]
        doel.click()
        pomp(lambda a=antwoorden: a)
        assert antwoorden == [verwacht]


def test_vraag_in_venster_sluiten_telt_als_annuleren_en_antwoordt_een_keer():
    ouder = QWidget()
    vraag = vraag_in_venster(ouder)
    antwoorden = []
    vraag(antwoorden.append)
    vraag.venster.reject()
    pomp(lambda: antwoorden)
    QCoreApplication.processEvents()
    assert antwoorden == [False]


def test_annuleren_van_de_taken_sluit_een_open_venster_en_doorgaan_doet_daarna_niets():
    recht, vraag = NepRecht(), Vraag()
    schrijf, taken = actie(recht, vraag)
    lijst, klaar = uitkomsten()
    schrijf.start("motomo: schrijven", lambda: "een", klaar)
    pomp(lambda: vraag.open)
    taken.annuleer()
    assert vraag.gesloten is True
    vraag.open[0](True)  # een late klik
    QCoreApplication.processEvents()
    time.sleep(0.1)
    QCoreApplication.processEvents()
    assert recht.vragen == 0 and lijst == []


def test_sluiten_van_het_tabblad_sluit_het_echte_venster():
    ouder = QWidget()
    recht = NepRecht()
    vraag = vraag_in_venster(ouder)
    schrijf, taken = actie(recht, vraag)
    lijst, klaar = uitkomsten()
    schrijf.start("motomo: schrijven", lambda: "een", klaar)
    pomp(lambda: vraag.venster is not None)
    box = vraag.venster
    [doorgaan] = [k for k in box.buttons() if k.text() == "Doorgaan"]
    taken.sluit()
    QCoreApplication.processEvents()
    assert vraag.venster is None
    assert not box.isVisible()
    doorgaan.click()  # kan niet meer: het venster is dicht en antwoordt niet nog eens
    QCoreApplication.processEvents()
    time.sleep(0.1)
    QCoreApplication.processEvents()
    assert recht.vragen == 0 and lijst == []


def test_een_fout_in_een_terugroep_stopt_de_wachtende_niet_en_logt_alleen_de_typenaam():
    from qgis.core import QgsApplication

    berichten = []
    QgsApplication.messageLog().messageReceived.connect(lambda tekst, tag, niveau: berichten.append((tekst, tag)))
    recht, vraag = NepRecht(), Vraag()
    schrijf, _ = actie(recht, vraag)
    lijst = []

    def stuk(fout, resultaat):
        raise ValueError("geheim-token-abc")

    schrijf.start("motomo: schrijven", lambda: "een", stuk)
    schrijf.start("motomo: schrijven", lambda: "twee", lambda f, r: lijst.append((f, r)))
    pomp(lambda: vraag.open)
    time.sleep(0.1)
    QCoreApplication.processEvents()
    vraag.open[0](True)
    pomp(lambda: lijst)
    assert lijst == [(None, "twee")]
    pomp(lambda: any("ValueError" in t for t, _ in berichten))
    assert not any("geheim" in t for t, _ in berichten)
