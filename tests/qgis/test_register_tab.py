# SPDX-License-Identifier: GPL-2.0-or-later
import threading
import time

import pytest
from fakes import FakeTokens, json_response
from qgis.PyQt.QtCore import QCoreApplication, QEvent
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


OPZETTEN = []


@pytest.fixture(autouse=True)
def ruim_widgets_op():
    """Elke test ruimt zijn widgets op: taken sluiten, `ouder` met deleteLater weg, uitgestelde events verwerken.
    Anders leven widgets en terugroepen van eerdere tests door tot het proces stopt."""
    yield
    from qgis.PyQt import sip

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
    def __init__(self, antwoord, token="t", bbox=None):
        OPZETTEN.append(self)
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
    pomp(lambda: not o.tab._beheer.taken)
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
    pomp(lambda: not o.tab._beheer.taken)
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


def test_annuleren_laat_de_late_terugroep_van_een_lopende_zoekopdracht_vervallen():
    poort = threading.Event()

    def antwoord(url):
        poort.wait(5)
        return pagina(feature("a", "A"))

    o = opzet(antwoord)
    o.tab.zoek.setText("a")
    pomp(lambda: len(o.transport.calls) == 1)
    o.tab.annuleer()
    assert not o.tab.bezig
    poort.set()
    pomp(lambda: not o.tab._beheer.taken)
    QCoreApplication.processEvents()
    assert o.titels() == []
    assert o.meldingen == []


def test_na_annuleren_zonder_resultaat_laadt_het_tabblad_opnieuw_bij_tonen():
    poort = threading.Event()

    def antwoord(url):
        poort.wait(5)
        return pagina(feature("a", "A"))

    o = opzet(antwoord)
    o.ouder.show()
    pomp(lambda: len(o.transport.calls) == 1)
    o.tab.annuleer()
    poort.set()
    pomp(lambda: not o.tab._beheer.taken)
    o.ouder.hide()
    o.ouder.show()
    o.klaar()
    assert o.titels() == ["A"]
    assert len(o.transport.calls) == 2


def test_na_sluiten_raakt_een_late_terugroep_het_tabblad_niet_meer():
    poort = threading.Event()

    def antwoord(url):
        poort.wait(5)
        return json_response(503, {"statusCode": 503, "message": "Even geduld."})

    o = opzet(antwoord)
    o.tab.zoek.setText("a")
    pomp(lambda: len(o.transport.calls) == 1)
    o.tab.sluit()
    o.tab.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    poort.set()
    pomp(lambda: not o.tab._beheer.taken)
    assert o.meldingen == []  # ook geen RuntimeError over een verwijderde widget


def test_het_verwijderen_van_het_tabblad_sluit_het_beheer():
    o = opzet(lambda url: pagina())
    beheer = o.tab._beheer
    o.tab.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert beheer.gesloten


def test_kaartbeeld_wordt_begrensd_op_de_wereld():
    assert register_tab.begrens_wgs84(-250.0, -95.0, 250.0, 95.0) == (-180.0, -90.0, 180.0, 90.0)
    assert register_tab.begrens_wgs84(4.1, 52.0, 4.2, 52.1) == (4.1, 52.0, 4.2, 52.1)
    assert register_tab.begrens_wgs84(190.0, 0.0, 200.0, 10.0) is None  # helemaal buiten de wereld
    assert register_tab.begrens_wgs84(float("nan"), 0.0, 1.0, 1.0) is None
    assert register_tab.begrens_wgs84(float("inf"), 0.0, 1.0, 1.0) is None


def test_kaartbeeld_wgs84_geeft_een_gebegrensde_bbox_voor_de_hele_webmercator_wereld():
    from qgis.core import QgsCoordinateReferenceSystem, QgsRectangle

    class Instellingen:
        def destinationCrs(self):
            return QgsCoordinateReferenceSystem("EPSG:3857")

    class Kaart:
        def mapSettings(self):
            return Instellingen()

        def extent(self):
            return QgsRectangle(-30_000_000, -30_000_000, 30_000_000, 30_000_000)

    bbox = register_tab.kaartbeeld_wgs84(Kaart())
    assert bbox is not None
    west, zuid, oost, noord = bbox
    assert -180.0 <= west < oost <= 180.0 and -90.0 <= zuid < noord <= 90.0


def test_kaartbeeld_aan_maar_niet_te_bepalen_zoekt_niet_en_meldt_dat():
    o = opzet(lambda url: pagina(feature("a", "A")), bbox=None)
    o.tab.alleen_kaartbeeld.setChecked(True)
    pomp(lambda: o.meldingen)
    o.klaar()
    assert o.meldingen == [register_tab.KAARTBEELD_ONBEKEND]
    assert o.transport.calls == []  # niet stil zonder bbox gezocht
    assert not o.tab.bezig


@pytest.mark.parametrize("iso, tekst", [("P7D", "Verversing: wekelijks"), ("never", "Verversing: eenmalig")])
def test_de_verversing_van_een_rij_is_vertaald(iso, tekst):
    from motomo.ui.register_tab import verversing_tekst

    assert verversing_tekst(iso) == tekst


# --- details bij een item: metadata uit hetzelfde zoekantwoord ---

API = "https://api.motomo.example/records/collections"


def met_metadata(id="pand", titel="Pand", **eigenschappen):
    kaal = feature(id, titel)
    kaal["links"] = [{"rel": "alternate", "type": "text/html", "href": f"https://motomo.example/data/{id}"}]
    kaal["properties"].update(eigenschappen)
    return kaal


VOLLEDIG = dict(
    license="CC-BY-4.0",
    contacts=[{"organization": "Kadaster", "roles": ["custodian"]}, {"organization": "PDOK", "roles": ["distributor"]}],
    themes=[{"scheme": "https://motomo.example/data", "concepts": [{"id": "gebouwen", "title": "Gebouwen"}]}],
    actuality="wekelijks",
    history="voorkomens",
    historySince="2020",
    coverage="zes provincies",
)


def als_platte_tekst(label):
    from qgis.PyQt.QtGui import QTextDocument

    document = QTextDocument()
    document.setHtml(label.text())
    return document.toPlainText()


def eerste_rij(o):
    return o.tab.lijst.itemWidget(o.tab.lijst.item(0))


def gezocht(o, *features):
    o.transport.antwoord = lambda url: pagina(*features)
    o.tab.zoek.setText("x")
    o.klaar()
    return eerste_rij(o)


def test_details_staan_dicht_en_tonen_uitgeklapt_de_velden_zonder_extra_verzoek():
    o = opzet(lambda url: pagina())
    verwant = {"rel": "related", "href": f"{API}/bronnen/items/bag", "title": "BAG"}
    f = met_metadata(**VOLLEDIG)
    f["links"].append(verwant)
    rij = gezocht(o, f)
    item = o.tab.lijst.item(0)
    hoogte = item.sizeHint().height()
    assert rij.detail is None or rij.detail.isHidden()
    aanroepen = len(o.transport.calls)
    rij.uitklap.click()
    QCoreApplication.processEvents()
    assert not rij.detail.isHidden()
    assert len(o.transport.calls) == aanroepen  # alles stond al in het zoekantwoord
    teksten = [als_platte_tekst(label) for label in rij.detail_labels]
    assert teksten == [
        "Over Pand",
        "Licentie: Creative Commons Naamsvermelding 4.0 (CC-BY-4.0)",
        "Bronhouder: Kadaster",
        "Verstrekker: PDOK",
        "Thema's: Gebouwen",
        "Verversing bij de bron: maandelijks",
        "Actualiteit bij motomo: wekelijks",
        "Historie: voorkomens sinds 2020",
        "Dekking: zes provincies",
        "Bronnen: BAG",
    ]
    assert item.sizeHint().height() > hoogte
    rij.uitklap.click()
    QCoreApplication.processEvents()
    assert rij.detail.isHidden()
    assert item.sizeHint().height() == hoogte


def test_details_laten_lege_velden_weg():
    o = opzet(lambda url: pagina())
    f = met_metadata(license="", contacts=[], coverage=None, history="   ")
    f["properties"]["updateFrequency"] = None
    rij = gezocht(o, f)
    rij.uitklap.click()
    teksten = [als_platte_tekst(label) for label in rij.detail_labels]
    assert teksten == ["Over Pand"]
    assert not any("onbekend" in t for t in teksten)


def test_zonder_details_geen_uitklapknop():
    o = opzet(lambda url: pagina())
    f = met_metadata()
    f["properties"].update(description="", updateFrequency=None)
    rij = gezocht(o, f)
    assert rij.uitklap.isHidden()


def test_html_uit_de_dienst_wordt_niet_uitgevoerd():
    o = opzet(lambda url: pagina())
    rij = gezocht(
        o,
        met_metadata(
            description='<b>vet</b> <img src="https://x.example/a.png"> <a href="file:///etc">klik</a>',
            coverage="<i>schuin</i>",
        ),
    )
    rij.uitklap.click()
    omschrijving, *_, dekking = rij.detail_labels
    assert (
        als_platte_tekst(omschrijving)
        == '<b>vet</b> <img src="https://x.example/a.png"> <a href="file:///etc">klik</a>'
    )
    assert als_platte_tekst(dekking) == "Dekking: <i>schuin</i>"
    assert "<img" not in omschrijving.text() and 'href="file' not in omschrijving.text()
    assert not omschrijving.openExternalLinks()


def test_alleen_https_en_mailto_zijn_aanklikbaar():
    o = opzet(lambda url: pagina())
    rij = gezocht(
        o,
        met_metadata(
            description="Zie https://veilig.example/a, http://onveilig.example/b of mail vragen@motomo.example.",
        ),
    )
    rij.uitklap.click()
    omschrijving = rij.detail_labels[0]
    assert 'href="https://veilig.example/a"' in omschrijving.text()
    assert 'href="mailto:vragen@motomo.example"' in omschrijving.text()
    assert 'href="http:' not in omschrijving.text()
    for link in ("http://onveilig.example/b", "javascript:alert(1)", "file:///etc/passwd", "https://veilig.example/a"):
        omschrijving.linkActivated.emit(link)
    omschrijving.linkActivated.emit("mailto:vragen@motomo.example")
    assert o.geopend == ["https://veilig.example/a", "mailto:vragen@motomo.example"]


def test_lange_tekst_breekt_af_en_maakt_de_lijst_niet_breder():
    o = opzet(lambda url: pagina())
    o.ouder.resize(320, 600)
    rij = gezocht(o, met_metadata(coverage="x" * 400, description="woord " * 200))
    rij.uitklap.click()
    QCoreApplication.processEvents()
    assert all(label.wordWrap() for label in rij.detail_labels)
    assert rij.detail.minimumSizeHint().width() < 320  # de details maken de regel niet breder dan het dock


def test_klik_op_verwant_item_zoekt_dat_item():
    def antwoord(url):
        if "/bronnen/" in url:
            return pagina(met_metadata("bag", "BAG"))
        f = met_metadata()
        f["links"] += [
            {"rel": "related", "href": f"{API}/bronnen/items/bag", "title": "BAG <ok>"},
            {"rel": "related", "href": "https://api.motomo.example/elders/x", "title": "Elders"},
        ]
        return pagina(f)

    o = opzet(antwoord)
    o.tab.zoek.setText("pand")
    o.klaar()
    rij = eerste_rij(o)
    rij.uitklap.click()
    assert als_platte_tekst(rij.verwant_label) == "Bronnen: BAG <ok>, Elders"
    assert rij.verwant_label.text().count("<a ") == 1  # zonder verzameling geen link
    rij.verwant_label.linkActivated.emit("verwant:1")  # zonder verzameling: niets
    rij.verwant_label.linkActivated.emit("https://veilig.example")  # geen verwant item: niets
    QCoreApplication.processEvents()
    assert len(o.transport.calls) == 1 and o.geopend == []
    rij.verwant_label.linkActivated.emit("verwant:0")
    o.klaar()
    assert "/bronnen/items?" in o.transport.calls[-1][0] and "ids=bag" in o.transport.calls[-1][0]
    assert "q=" not in o.transport.calls[-1][0]
    assert o.tab.soort.currentIndex() == 1 and o.tab.zoek.text() == "bag"
    assert o.titels() == ["BAG"]
    time.sleep(0.05)
    QCoreApplication.processEvents()
    assert len(o.transport.calls) == 2  # het wijzigen van zoekveld en soort zoekt niet nog eens


# --- herstelronde 1 ---


def test_titel_verversing_en_tooltip_tonen_tekst_uit_de_dienst_als_platte_tekst():
    from qgis.PyQt.QtCore import Qt

    o = opzet(lambda url: pagina())
    f = met_metadata(titel="<b>x</b>", description='<img src="file:///etc/passwd"> & meer')
    f["properties"]["updateFrequency"] = "<i>P1M</i>"
    rij = gezocht(o, f)
    assert rij.titel.textFormat() == Qt.TextFormat.PlainText and rij.titel.text() == "<b>x</b>"
    assert rij.verversing.textFormat() == Qt.TextFormat.PlainText
    assert rij.toolTip() == "<p>&lt;img src=&quot;file:///etc/passwd&quot;&gt; &amp; meer</p>"


def test_een_lange_tooltip_wordt_afgekapt():
    o = opzet(lambda url: pagina())
    rij = gezocht(o, met_metadata(description="x" * 5_000))
    assert len(rij.toolTip()) <= 2_000 + len("<p></p>…")


def test_het_detail_breekt_af_op_de_zichtbare_breedte_van_de_lijst():
    o = opzet(lambda url: pagina())
    from qgis.PyQt.QtWidgets import QVBoxLayout

    QVBoxLayout(o.ouder).addWidget(o.tab)
    o.ouder.resize(340, 640)
    o.ouder.show()
    rij = gezocht(o, met_metadata(**VOLLEDIG, description="Een omschrijving van enige lengte. " * 6))
    rij.uitklap.click()
    for _ in range(10):
        QCoreApplication.processEvents()
    viewport = o.tab.lijst.viewport()
    for label in rij.detail_labels:
        rechts = label.mapTo(viewport, label.rect().topRight()).x()
        assert rechts <= viewport.width(), (rechts, viewport.width())
    onder = rij.detail.mapTo(viewport, rij.detail.rect().bottomLeft()).y()
    assert onder <= o.tab.lijst.visualItemRect(o.tab.lijst.item(0)).bottom() + 1  # niets valt onder de regel weg
    o.ouder.resize(520, 640)
    for _ in range(10):
        QCoreApplication.processEvents()
    assert rij.detail.width() > 340  # breder dock: het detail groeit mee


@pytest.mark.parametrize(
    "link",
    [
        "HTTPS://veilig.example/a",
        "https://slecht adres.example",
        "https://veilig.example/a b",
        " https://veilig.example",
    ],
)
def test_bij_het_klikken_alleen_een_strikt_geldige_https_of_mailto_link(link):
    o = opzet(lambda url: pagina())
    rij = gezocht(o, met_metadata())
    rij.uitklap.click()
    rij.detail_labels[0].linkActivated.emit(link)
    assert o.geopend == []


def test_het_eventfilter_overleeft_een_verwijderde_lijst():
    from qgis.PyQt import sip
    from qgis.PyQt.QtCore import QEvent as Ev
    from qgis.PyQt.QtWidgets import QWidget as W

    o = opzet(lambda url: pagina())
    ander = W()
    sip.delete(o.tab.lijst)
    assert o.tab.eventFilter(ander, Ev(Ev.Type.Paint)) is False
    assert o.tab.eventFilter(ander, Ev(Ev.Type.Resize)) is False


def test_duizenden_verwante_items_klappen_snel_uit():
    o = opzet(lambda url: pagina())
    f = met_metadata(description="woord " * 3_000)
    f["links"] += [
        {"rel": "related", "href": f"{API}/entiteiten/items/e{i}", "title": f"Entiteit {i}"} for i in range(3_000)
    ]
    rij = gezocht(o, f)
    begin = time.perf_counter()
    rij.uitklap.click()
    QCoreApplication.processEvents()
    assert time.perf_counter() - begin < 2
    assert rij.verwant_label.text().count("<a ") <= 100
    assert "en 2900 meer" in als_platte_tekst(rij.verwant_label)


# --- herstelronde 2 ---


def logboek():
    from qgis.core import QgsApplication

    berichten = []
    QgsApplication.messageLog().messageReceived.connect(lambda tekst, tab, niveau: berichten.append((tab, tekst)))
    return berichten


@pytest.mark.parametrize("fout", [ValueError("stuk"), RecursionError("diep")])
def test_een_fout_in_de_hoogteberekening_komt_in_het_logboek_niet_uit_het_filter(fout):
    from qgis.PyQt.QtCore import QEvent as Ev

    o = opzet(lambda url: pagina())
    rij = gezocht(o, met_metadata())
    rij.uitklap.click()

    def stuk(*a):
        raise fout

    o.tab._pas_hoogte_aan = stuk
    berichten = logboek()
    assert o.tab.eventFilter(o.tab.lijst.viewport(), Ev(Ev.Type.Resize)) is False
    QCoreApplication.processEvents()
    assert any(tab == "motomo" and type(fout).__name__ in tekst for tab, tekst in berichten)


def test_de_titel_van_een_verwant_item_breekt_af_en_wordt_afgekapt():
    from motomo.core.register_details import MAX_TEKST, ZACHT

    o = opzet(lambda url: pagina())
    f = met_metadata()
    f["links"] += [
        {"rel": "related", "href": f"{API}/bronnen/items/a", "title": "x" * 300},
        {"rel": "related", "href": f"{API}/bronnen/items/b", "title": "y" * 20_000},
    ]
    rij = gezocht(o, f)
    rij.uitklap.click()
    tekst = als_platte_tekst(rij.verwant_label)
    assert ZACHT in tekst
    assert tekst.count("y") <= MAX_TEKST and "y…" in tekst.replace(ZACHT, "")
