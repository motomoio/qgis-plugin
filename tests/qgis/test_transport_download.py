# SPDX-License-Identifier: GPL-2.0-or-later
"""QgisTransport.download en poll_cutout_to_file tegen een echte lokale HTTP-server."""

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fakes import FakeTokens
from test_projects_tab import pomp  # noqa: F401  (zelfde pad-opzet als de andere qgis-tests)

from motomo.api import raster
from motomo.api.client import ApiClient
from motomo.api.errors import ApiError
from motomo.api.transport import QgisTransport

BLOK = bytes(range(256)) * 1200  # ~300 kB
LICHAAM = b"".join(bytes([i]) + BLOK[1:] for i in range(10))  # 10 verschillende blokken, ~3 MB
STIL_S = 1


class Server:
    """Een kleine server met per pad een gedrag; telt de verzoeken per pad."""

    def __init__(self):
        self.verzoeken: list[str] = []
        self.stop = threading.Event()
        self.sluit_halverwege = threading.Event()
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_GET(self):
                server.verzoeken.append(self.path)
                getattr(server, "pad_" + self.path.strip("/").replace("-", "_"))(self)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.basis = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def sluit(self):
        self.stop.set()
        self.httpd.shutdown()
        self.httpd.server_close()

    def _kop(self, h, status, lengte, **extra):
        h.send_response(status)
        h.send_header("Content-Length", str(lengte))
        for naam, waarde in extra.items():
            h.send_header(naam.replace("_", "-"), waarde)
        h.end_headers()

    def pad_traag(self, h):  # 3 s in totaal, nooit langer dan 0,3 s stil
        self._kop(h, 200, len(LICHAAM), Content_Type="image/tiff")
        for i in range(10):
            h.wfile.write(LICHAAM[i * len(BLOK) : (i + 1) * len(BLOK)])
            h.wfile.flush()
            if self.stop.wait(0.3):
                return

    def pad_valt_stil(self, h):  # een blok, dan niets meer
        self._kop(h, 200, len(LICHAAM))
        h.wfile.write(BLOK)
        h.wfile.flush()
        self.stop.wait(10)

    def pad_valt_af(self, h):  # belooft meer dan hij stuurt en breekt de verbinding
        self._kop(h, 200, len(LICHAAM))
        h.wfile.write(BLOK)
        h.wfile.flush()
        h.close_connection = True

    def pad_bezig_dan_klaar(self, h):
        if self.verzoeken.count("/bezig-dan-klaar") == 1:
            body = b'{"status":"bezig"}'
            self._kop(h, 202, len(body), Retry_After="1", Content_Type="application/json")
            h.wfile.write(body)
        else:
            self._kop(h, 200, len(LICHAAM))
            h.wfile.write(LICHAAM)

    def pad_weg(self, h):
        body = b'{"error":{"code":"NOT_FOUND","message":"Niet gevonden."}}'
        self._kop(h, 404, len(body), Content_Type="application/json")
        h.wfile.write(body)

    def pad_zichtbaar(self, h):
        self.kopregels = dict(h.headers)
        self._kop(h, 200, 3)
        h.wfile.write(b"abc")


@pytest.fixture
def server():
    s = Server()
    yield s
    s.sluit()


def transport_download(transport, url, pad, **kw):
    return transport.download("GET", url, {}, pad, stil_s=kw.pop("stil_s", STIL_S), **kw)


def test_lang_antwoord_met_pauzes_slaagt_en_klopt_byte_voor_byte(server, tmp_path):
    pad = tmp_path / "uit.part"
    begin = time.monotonic()
    antwoord = transport_download(QgisTransport(), server.basis + "/traag", pad)
    assert time.monotonic() - begin > 2 * STIL_S  # langer dan de stiltegrens, toch geen limiet op de duur
    assert (antwoord.status, antwoord.body) == (200, b"")
    assert pad.read_bytes() == LICHAAM


def test_stilvallen_halverwege_is_status_nul_en_geen_bestand(server, tmp_path):
    pad = tmp_path / "uit.part"
    begin = time.monotonic()
    with pytest.raises(ApiError) as fout:
        transport_download(QgisTransport(), server.basis + "/valt-stil", pad)
    assert fout.value.status == 0 and fout.value.code is None
    assert time.monotonic() - begin < 4 * STIL_S
    assert not pad.exists()


def test_verbinding_die_afbreekt_voor_het_einde_is_een_fout(server, tmp_path):
    pad = tmp_path / "uit.part"
    with pytest.raises(ApiError) as fout:
        transport_download(QgisTransport(), server.basis + "/valt-af", pad)
    assert fout.value.status == 0
    assert not pad.exists()


def test_annuleren_halverwege_stopt_binnen_een_seconde_zonder_bestand(server, tmp_path):
    pad = tmp_path / "uit.part"
    stop = threading.Event()
    threading.Timer(0.7, stop.set).start()
    begin = time.monotonic()
    with pytest.raises(ApiError) as fout:
        transport_download(QgisTransport(), server.basis + "/traag", pad, geannuleerd=stop.is_set)
    assert fout.value.code == "GEANNULEERD"
    assert time.monotonic() - begin < 0.7 + 1.0
    assert not pad.exists()
    assert list(tmp_path.iterdir()) == []


def test_foutstatus_komt_als_antwoord_zonder_bestand(server, tmp_path):
    pad = tmp_path / "uit.part"
    antwoord = transport_download(QgisTransport(), server.basis + "/weg", pad)
    assert antwoord.status == 404 and b"NOT_FOUND" in antwoord.body
    assert not pad.exists()


def test_poll_eerst_202_dan_200_is_een_bestand_en_een_verzoek_per_aanroep(server, tmp_path):
    pad = tmp_path / "uit.part"
    client = ApiClient(QgisTransport(), FakeTokens("t"))
    url = server.basis + "/bezig-dan-klaar"
    assert raster.poll_cutout_to_file(client, url, pad) == 1
    assert not pad.exists() and server.verzoeken == ["/bezig-dan-klaar"]
    assert raster.poll_cutout_to_file(client, url, pad) is None
    assert pad.read_bytes() == LICHAAM
    assert server.verzoeken == ["/bezig-dan-klaar"] * 2  # de 200 is niet herhaald voor het lichaam


def test_client_download_zonder_auth_stuurt_geen_bearer_en_met_auth_wel(server, tmp_path):
    client = ApiClient(QgisTransport(), FakeTokens("geheim"))
    client.download(server.basis + "/zichtbaar", tmp_path / "a", auth=False)
    assert "Authorization" not in server.kopregels
    client.download(server.basis + "/zichtbaar", tmp_path / "b")
    assert server.kopregels["Authorization"] == "Bearer geheim"


def test_client_download_foutstatus_is_apierror_en_laat_niets_achter(server, tmp_path):
    pad = tmp_path / "uit.part"
    with pytest.raises(ApiError) as fout:
        ApiClient(QgisTransport(), FakeTokens("t")).download(server.basis + "/weg", pad, auth=False)
    assert (fout.value.status, fout.value.code) == (404, "NOT_FOUND")
    assert list(tmp_path.iterdir()) == []


def test_niet_kunnen_schrijven_is_een_schrijffout_en_geen_verbindingsfout(server, tmp_path):
    from motomo.api.transport import SchrijfFout

    pad = tmp_path / "bestaat-niet" / "uit.part"  # open() faalt: de map ontbreekt
    with pytest.raises(SchrijfFout):
        transport_download(QgisTransport(), server.basis + "/traag", pad)
    assert not pad.exists()


def test_client_laat_een_schrijffout_door(server, tmp_path):
    from motomo.api.transport import SchrijfFout

    client = ApiClient(QgisTransport(), FakeTokens("t"))
    with pytest.raises(SchrijfFout):
        client.download(server.basis + "/traag", tmp_path / "weg" / "uit.part", auth=False)
