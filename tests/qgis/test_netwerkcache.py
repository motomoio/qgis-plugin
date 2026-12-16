# SPDX-License-Identifier: GPL-2.0-or-later
"""Niets van de plugin komt in de netwerkcache van QGIS: geen wachtwoord in een antwoord, geen token in een verzoek.

De cache is die van een echte QGIS: `QgsNetworkAccessManager` krijgt bij de start een `QgsNetworkDiskCache` in
`cache/directory` of anders de CacheLocation van Qt. Elke thread heeft een eigen beheerder, maar die delen één
schijfcache; we kijken dus zowel via `cache().metaData()` als op schijf.
"""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from qgis.core import QgsBlockingNetworkRequest, QgsNetworkAccessManager
from qgis.PyQt.QtCore import QUrl
from qgis.PyQt.QtNetwork import QNetworkRequest

from motomo.api.transport import QgisTransport
from motomo.core.netwerkcache import cachemap, ruim_cache_op

LICHAAM = b'{"username":"u","password":"geheim-wachtwoord"}'


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        if "/maxage/" in self.path:
            self.send_header("Cache-Control", "max-age=3600")
        self.send_header("Content-Type", "application/json")
        self.send_header("Last-Modified", "Mon, 01 Jan 2024 00:00:00 GMT")
        self.send_header("Content-Length", str(len(LICHAAM)))
        self.end_headers()
        self.wfile.write(LICHAAM)

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.do_GET()


@pytest.fixture(scope="module")
def poort():
    httpd = ThreadingHTTPServer(("0.0.0.0", 0), Handler)  # ook 127.0.0.2: een tweede host op dezelfde server
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd.server_address[1]
    httpd.shutdown()
    httpd.server_close()


def in_cache(url: str) -> bool:
    """Staat `url` in de schijfcache? Via de beheerder van de hoofdthread en via de bestanden zelf."""
    cache = QgsNetworkAccessManager.instance().cache()
    assert cache is not None, "geen cache: de test zou het lek niet kunnen zien"
    if cache.metaData(QUrl(url)).isValid():
        return True
    pad = QUrl(url).path().encode()
    return any(pad in bestand.read_bytes() for bestand in Path(cachemap()).rglob("*") if bestand.is_file())


def in_thread(functie):
    """Zoals in een QgsTask: in een andere thread, met de beheerder van die thread."""
    fouten = []

    def draai():
        try:
            functie()
        except BaseException as fout:  # noqa: B036
            fouten.append(fout)

    thread = threading.Thread(target=draai)
    thread.start()
    thread.join(30)
    if fouten:
        raise fouten[0]


def oude_get(url: str) -> None:
    """Een GET zoals de plugin hem vóór deze herstelronde deed: zonder cache-attributen."""
    blokkerend = QgsBlockingNetworkRequest()
    blokkerend.get(QNetworkRequest(QUrl(url)), True)


def test_de_cache_is_er_en_ziet_een_gewoon_verzoek(poort):
    """De controle: zonder maatregel komt een antwoord wel in de cache. Anders bewijzen de tests hieronder niets."""
    url = f"http://127.0.0.1:{poort}/maxage/controle"
    oude_get(url)
    assert in_cache(url)


@pytest.mark.parametrize("soort", ["maxage", "zonder"])
@pytest.mark.parametrize("methode", ["GET", "POST"])
@pytest.mark.parametrize("waar", ["hoofdthread", "taak"])
def test_request_komt_niet_in_de_cache(poort, soort, methode, waar):
    url = f"http://127.0.0.1:{poort}/{soort}/request-{methode}-{waar}"

    def doe():
        antwoord = QgisTransport().request(methode, url, {"Authorization": "Bearer geheim-token"}, b"{}")
        assert antwoord.body == LICHAAM

    doe() if waar == "hoofdthread" else in_thread(doe)
    assert not in_cache(url)


@pytest.mark.parametrize("soort", ["maxage", "zonder"])
@pytest.mark.parametrize("waar", ["hoofdthread", "taak"])
def test_download_komt_niet_in_de_cache(poort, tmp_path, soort, waar):
    url = f"http://127.0.0.1:{poort}/{soort}/download-{waar}"

    def doe():
        QgisTransport().download("GET", url, {"Authorization": "Bearer geheim-token"}, tmp_path / "uit.tif")

    doe() if waar == "hoofdthread" else in_thread(doe)
    assert (tmp_path / "uit.tif").read_bytes() == LICHAAM
    assert not in_cache(url)


def test_request_leest_niet_uit_de_cache(poort):
    """Een antwoord dat al in de cache stond (van een oudere versie) wordt niet gebruikt: elk verzoek gaat naar de
    server."""
    url = f"http://127.0.0.1:{poort}/maxage/al-in-de-cache"
    oude_get(url)
    assert in_cache(url)
    gezien = []
    oud = Handler.do_GET

    def tel(self):
        gezien.append(self.path)
        oud(self)

    Handler.do_GET = tel
    try:
        QgisTransport().request("GET", url, {}, None)
    finally:
        Handler.do_GET = oud
    assert gezien == ["/maxage/al-in-de-cache"]


def test_opruimen_haalt_alleen_de_hosts_van_motomo_weg(poort):
    van_motomo = [f"http://127.0.0.1:{poort}/maxage/oud-{i}" for i in range(3)]
    van_een_ander = f"http://localhost:{poort}/maxage/van-de-gebruiker"
    for url in [*van_motomo, van_een_ander]:
        oude_get(url)
    assert all(in_cache(url) for url in [*van_motomo, van_een_ander])

    weg = ruim_cache_op([f"http://127.0.0.1:{poort}", "https://raster.voorbeeld.invalid"])

    assert weg >= 3
    assert not any(in_cache(url) for url in van_motomo)
    assert in_cache(van_een_ander)



def test_laden_van_de_plugin_ruimt_de_cache_van_api_en_raster_op(poort, iface, monkeypatch):
    from motomo import classFactory, config

    api, raster, ander = (f"http://{host}:{poort}" for host in ("127.0.0.1", "127.0.0.2", "localhost"))
    monkeypatch.setattr(config, "API_URL", api)
    monkeypatch.setattr(config, "RASTER_URL", raster)
    urls = [api + "/maxage/databases/1/credentials", raster + "/maxage/cutouts/1", ander + "/maxage/tegel"]
    for url in urls:
        oude_get(url)
    assert all(in_cache(url) for url in urls)

    plugin = classFactory(iface)
    plugin.initGui()
    plugin.unload()

    assert not in_cache(urls[0])
    assert not in_cache(urls[1])
    assert in_cache(urls[2])
