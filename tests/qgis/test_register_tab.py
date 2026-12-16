# SPDX-License-Identifier: GPL-2.0-or-later
import threading
import time

from fakes import FakeTokens, json_response
from qgis.PyQt.QtCore import QCoreApplication
from qgis.PyQt.QtWidgets import QWidget

from motomo.api.client import ApiClient
from motomo.ui import register_tab
from motomo.ui.register_tab import RegisterTab

LANDELIJK = {"type": "Polygon", "coordinates": [[[3.2, 50.75], [7.22, 50.75], [7.22, 53.7], [3.2, 53.7], [3.2, 50.75]]]}
BASIS = "https://api.motomo.nl/records/collections"


def feature(id, titel, frequentie="P1M"):
    return {
        "id": id,
        "type": "Feature",
        "geometry": LANDELIJK,
        "properties": {
            "type": "dataset",
            "title": titel,
            "description": f"Over {titel}",
            "updateFrequency": frequentie,
        },
        "links": [{"rel": "alternate", "type": "text/html", "href": f"https://motomo.nl/data/{id}"}],
    }


def pagina(*features, matched=None, volgende=None):
    links = [] if volgende is None else [{"rel": "next", "href": f"{BASIS}/entiteiten/items?offset={volgende}"}]
    return json_response(
        200,
        {
            "type": "FeatureCollection",
            "features": list(features),
            "numberMatched": len(features) if matched is None else matched,
            "links": links,
        },
    )


class Transport:
    """Antwoordt per aanroep met `antwoord(url)` en onthoudt op welke thread en met welke url."""

    def __init__(self, antwoord):
        self.antwoord = antwoord
        self.calls = []
        self.threads = []

    def request(self, method, url, headers, body, timeout_s=30):
        self.calls.append((url, headers))
        self.threads.append(threading.current_thread())
        antwoord = self.antwoord(url)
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


class Opzet:
    def __init__(self, antwoord, token="t", bbox=None):
        self.transport = Transport(antwoord)
        self.meldingen = []
        self.geopend = []
        self.bbox = bbox
        self.ouder = QWidget()
        self.tab = RegisterTab(
            ApiClient(self.transport, FakeTokens(token)),
            self.meldingen.append,
            kaartbeeld=lambda: self.bbox,
            open_url=self.geopend.append,
            vertraging_ms=10,
            parent=self.ouder,
        )

    def titels(self):
        return [self.tab.lijst.itemWidget(self.tab.lijst.item(i)).titel.text() for i in range(self.tab.lijst.count())]

    def klaar(self):
        pomp(lambda: not self.tab.tijdklok.isActive() and not self.tab.bezig)


def opzet(antwoord, **kw):
    return Opzet(antwoord, **kw)


def test_zoeken_gebeurt_niet_op_de_hoofdthread():
    o = opzet(lambda url: pagina(feature("pand", "Pand")))
    o.tab.zoek.setText("pand")
    o.klaar()
    assert o.titels() == ["Pand"]
    assert o.transport.threads and all(t is not threading.main_thread() for t in o.transport.threads)


def test_het_tabblad_laadt_niets_voor_het_getoond_wordt_en_dan_eenmaal():
    o = opzet(lambda url: pagina(feature("a", "A"), feature("b", "B")))
    QCoreApplication.processEvents()
    assert o.transport.calls == []
    o.ouder.show()
    o.klaar()
    o.ouder.hide()
    o.ouder.show()
    o.klaar()
    assert len(o.transport.calls) == 1
    assert o.titels() == ["A", "B"]


def test_typen_wacht_400_ms_en_stuurt_dan_een_zoekopdracht():
    o = Opzet(lambda url: pagina(feature("pand", "Pand")))
    assert RegisterTab(o.tab._client, print).tijdklok.interval() == 400
    o.tab.zoek.setText("p")
    o.tab.zoek.setText("pa")
    o.tab.zoek.setText("pand")
    o.klaar()
    pomp(lambda: len(o.transport.calls) == 1)
    time.sleep(0.15)
    QCoreApplication.processEvents()
    assert len(o.transport.calls) == 1
    assert "q=pand" in o.transport.calls[0][0]


def test_rij_toont_titel_en_verversing_en_opent_de_webpagina():
    o = opzet(lambda url: pagina(feature("pand", "Pand", "P1M")))
    o.tab.zoek.setText("x")
    o.klaar()
    rij = o.tab.lijst.itemWidget(o.tab.lijst.item(0))
    assert rij.titel.text() == "Pand"
    assert "maandelijks" in rij.verversing.text()
    rij.bekijk.click()
    assert o.geopend == ["https://motomo.nl/data/pand"]


def test_keuze_bronnen_en_vinkje_kaartbeeld_gaan_in_de_url():
    o = opzet(lambda url: pagina(feature("bag", "BAG")), bbox=(4.1, 52.0, 4.2, 52.1))
    o.tab.soort.setCurrentIndex(1)
    o.klaar()
    pomp(lambda: len(o.transport.calls) >= 1)
    assert "/bronnen/items" in o.transport.calls[-1][0] and "bbox" not in o.transport.calls[-1][0]
    o.tab.alleen_kaartbeeld.setChecked(True)
    pomp(lambda: len(o.transport.calls) == 2)
    o.klaar()
    assert "bbox=4.1,52.0,4.2,52.1" in o.transport.calls[-1][0]


def test_meer_laden_voegt_toe_zolang_er_een_volgende_pagina_is():
    def antwoord(url):
        if "offset=0" in url:
            return pagina(feature("a", "A"), matched=3, volgende=1)
        return pagina(feature("b", "B"), feature("c", "C"), matched=3)

    o = opzet(antwoord)
    o.tab.zoek.setText("x")
    o.klaar()
    assert not o.tab.meer.isHidden()
    o.tab.meer.click()
    o.klaar()
    assert o.titels() == ["A", "B", "C"]
    assert "offset=1" in o.transport.calls[-1][0]
    assert o.tab.meer.isHidden()


def test_api_fout_komt_in_de_berichtenbalk_en_laat_de_lijst_staan():
    antwoorden = [pagina(feature("a", "A")), json_response(503, {"statusCode": 503, "message": "Even geduld."})]
    o = opzet(lambda url: antwoorden.pop(0))
    o.tab.zoek.setText("a")
    o.klaar()
    o.tab.zoek.setText("b")
    o.klaar()
    pomp(lambda: o.meldingen)
    assert o.meldingen == ["Even geduld."]
    assert o.titels() == ["A"]
    assert not o.tab.bezig


def test_geen_verbinding_geeft_een_melding_geen_traceback():
    o = opzet(lambda url: ConnectionError("boem"))
    o.tab.zoek.setText("a")
    o.klaar()
    assert o.meldingen == ["Geen verbinding met motomo."]


def test_een_onverwachte_fout_in_de_taak_geeft_een_algemene_melding(monkeypatch):
    def stuk(*a, **k):
        raise ValueError("kapot")

    monkeypatch.setattr(register_tab, "search", stuk)
    o = opzet(lambda url: pagina())
    o.tab.zoek.setText("a")
    o.klaar()
    assert o.meldingen == [register_tab.ONVERWACHT]


def test_het_antwoord_van_een_oudere_zoekopdracht_overschrijft_de_lijst_niet():
    poort = threading.Event()

    def antwoord(url):
        if "q=oud" in url:
            poort.wait(5)
            return pagina(feature("oud", "Oud resultaat"))
        return pagina(feature("nieuw", "Nieuw resultaat"))

    o = opzet(antwoord)
    o.tab.zoek.setText("oud")
    pomp(lambda: len(o.transport.calls) == 1)  # de oude hangt nu in het netwerk
    o.tab.zoek.setText("nieuw")
    pomp(lambda: o.titels() == ["Nieuw resultaat"])
    poort.set()
    time.sleep(0.2)
    pomp(lambda: not o.tab._taken)
    assert o.titels() == ["Nieuw resultaat"]
    assert not o.tab.bezig


def test_een_fout_van_een_oudere_zoekopdracht_geeft_geen_melding():
    poort = threading.Event()

    def antwoord(url):
        if "q=oud" in url:
            poort.wait(5)
            return json_response(503, {"statusCode": 503, "message": "Even geduld."})
        return pagina(feature("nieuw", "Nieuw"))

    o = opzet(antwoord)
    o.tab.zoek.setText("oud")
    pomp(lambda: len(o.transport.calls) == 1)
    o.tab.zoek.setText("nieuw")
    pomp(lambda: o.titels() == ["Nieuw"])
    poort.set()
    pomp(lambda: not o.tab._taken)
    assert o.meldingen == []


def test_zonder_sessie_gaat_er_geen_token_mee():
    o = opzet(lambda url: pagina(feature("a", "A")), token=None)
    o.tab.zoek.setText("a")
    o.klaar()
    assert "Authorization" not in o.transport.calls[0][1]


def test_geen_resultaten_zegt_dat():
    o = opzet(lambda url: pagina())
    o.tab.zoek.setText("zzz")
    o.klaar()
    assert "Geen resultaten" in o.tab.status.text()


def test_markeer_in_catalogus_zet_het_label_per_id_ook_op_latere_rijen():
    def antwoord(url):
        if "offset=0" in url:
            return pagina(feature("a", "A"), matched=3, volgende=1)
        return pagina(feature("b", "B"), feature("c", "C"), matched=3)

    o = opzet(antwoord)
    o.tab.zoek.setText("x")
    o.klaar()
    rij = lambda i: o.tab.lijst.itemWidget(o.tab.lijst.item(i))  # noqa: E731
    assert rij(0).in_catalogus.isHidden()  # tot Task 6 blijft het label weg
    o.tab.markeer_in_catalogus({"a", "c"})
    assert not rij(0).in_catalogus.isHidden()
    assert rij(0).in_catalogus.text() == "in je catalogus"
    o.tab.meer.click()
    o.klaar()
    assert [not rij(i).in_catalogus.isHidden() for i in range(3)] == [True, False, True]
