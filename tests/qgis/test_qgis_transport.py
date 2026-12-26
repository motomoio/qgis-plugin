# SPDX-License-Identifier: GPL-2.0-or-later
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from motomo.api.errors import ApiError
from motomo.api.transport import QgisTransport


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/stil":
            time.sleep(5)
            return
        if self.path == "/omleiding":
            self._antwoord(302, b"", Location="/elders")
            return
        if self.path == "/weg":
            self._antwoord(404, b'{"code":"NO_DB_LOGIN","message":"weg"}')
            return
        self._antwoord(200, b"hallo", **{"X-Eigen": "waarde", "Retry-After": "7"})

    def do_POST(self):
        lengte = int(self.headers.get("Content-Length", 0))
        self._antwoord(201, self.rfile.read(lengte) + b"|" + self.headers.get("Authorization", "").encode())

    def do_PUT(self):
        if self.path == "/omleiding":
            self._antwoord(307, b"", Location="/elders")
            return
        if self.path == "/stil":
            time.sleep(5)
            return
        lengte = int(self.headers.get("Content-Length", 0))
        self._antwoord(200, b"PUT:" + self.rfile.read(lengte) + b"|" + self.headers.get("Authorization", "").encode())

    def do_PATCH(self):
        if self.path == "/omleiding":
            self._antwoord(307, b"", Location="/elders")
            return
        lengte = int(self.headers.get("Content-Length", 0))
        lichaam = self.rfile.read(lengte)
        soort = self.headers.get("Content-Type", "").encode()
        self._antwoord(200, b"PATCH:" + lichaam + b"|" + soort + b"|" + self.headers.get("Authorization", "").encode())

    def do_DELETE(self):
        if self.path == "/omleiding":
            self._antwoord(307, b"", Location="/elders")
            return
        if self.path == "/stil":
            time.sleep(5)
            return
        lengte = int(self.headers.get("Content-Length", 0) or 0)
        if lengte:
            self.rfile.read(lengte)
            self._antwoord(400, b"lichaam")
            return
        self.send_response(204)
        self.send_header("X-Pad", self.path)
        self.send_header("X-Auth", self.headers.get("Authorization", ""))
        self.end_headers()

    def _antwoord(self, status, body, **headers):
        self.send_response(status)
        for naam, waarde in headers.items():
            self.send_header(naam, waarde)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    httpd.daemon_threads = True
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def test_get_geeft_status_headers_en_lichaam(server):
    antwoord = QgisTransport().request("GET", server + "/ding", {"Accept": "text/plain"}, None)
    assert antwoord.status == 200
    assert antwoord.body == b"hallo"
    assert antwoord.headers["x-eigen"] == "waarde"
    assert antwoord.headers["retry-after"] == "7"


def test_post_stuurt_lichaam_en_headers(server):
    antwoord = QgisTransport().request("POST", server + "/ding", {"Authorization": "Bearer t"}, b'{"a":1}')
    assert antwoord.status == 201
    assert antwoord.body == b'{"a":1}|Bearer t'


def test_http_fout_is_een_gewone_response(server):
    antwoord = QgisTransport().request("GET", server + "/weg", {}, None)
    assert antwoord.status == 404
    assert b"NO_DB_LOGIN" in antwoord.body


def test_server_die_niet_antwoordt_geeft_apierror_binnen_de_tijdslimiet(server):
    begin = time.monotonic()
    with pytest.raises(ApiError) as fout:
        QgisTransport().request("GET", server + "/stil", {}, None, timeout_s=1)
    assert time.monotonic() - begin < 4
    assert fout.value.status == 0
    assert fout.value.message == "Geen verbinding met motomo."


def test_poort_zonder_server_geeft_apierror():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        poort = s.getsockname()[1]
    with pytest.raises(ApiError) as fout:
        QgisTransport().request("GET", f"http://127.0.0.1:{poort}/", {}, None, timeout_s=5)
    assert fout.value.status == 0
    assert fout.value.message == "Geen verbinding met motomo."


def test_request_volgt_geen_omleiding(server):
    """Zoals met QgsBlockingNetworkRequest: geen omleiding volgen, dus het token gaat nooit mee naar een andere plek."""
    antwoord = QgisTransport().request("GET", server + "/omleiding", {"Authorization": "Bearer t"}, None)
    assert antwoord.status == 302


def test_put_stuurt_lichaam_en_headers(server):
    antwoord = QgisTransport().request("PUT", server + "/ding", {"Authorization": "Bearer t"}, b'{"a":1}')
    assert antwoord.status == 200
    assert antwoord.body == b'PUT:{"a":1}|Bearer t'


def test_put_zonder_lichaam(server):
    antwoord = QgisTransport().request("PUT", server + "/ding", {}, None)
    assert antwoord.status == 200
    assert antwoord.body == b"PUT:|"


def test_put_volgt_geen_omleiding(server):
    antwoord = QgisTransport().request("PUT", server + "/omleiding", {"Authorization": "Bearer t"}, None)
    assert antwoord.status == 307


def test_put_die_niet_antwoordt_geeft_apierror_binnen_de_tijdslimiet(server):
    begin = time.monotonic()
    with pytest.raises(ApiError) as fout:
        QgisTransport().request("PUT", server + "/stil", {}, None, timeout_s=1)
    assert time.monotonic() - begin < 4
    assert fout.value.status == 0


def test_delete_zonder_lichaam_met_query_en_headers(server):
    antwoord = QgisTransport().request("DELETE", server + "/ding?confirmed=true", {"Authorization": "Bearer t"}, None)
    assert antwoord.status == 204
    assert antwoord.body == b""
    assert antwoord.headers["x-pad"] == "/ding?confirmed=true"
    assert antwoord.headers["x-auth"] == "Bearer t"


def test_delete_volgt_geen_omleiding(server):
    antwoord = QgisTransport().request("DELETE", server + "/omleiding", {"Authorization": "Bearer t"}, None)
    assert antwoord.status == 307


def test_delete_die_niet_antwoordt_geeft_apierror_binnen_de_tijdslimiet(server):
    begin = time.monotonic()
    with pytest.raises(ApiError) as fout:
        QgisTransport().request("DELETE", server + "/stil", {}, None, timeout_s=1)
    assert time.monotonic() - begin < 4
    assert fout.value.status == 0


def test_delete_met_lichaam_wordt_niet_verstuurd(server):
    with pytest.raises(ValueError):
        QgisTransport().request("DELETE", server + "/ding", {}, b"x")


def test_patch_stuurt_precies_het_lichaam_en_de_headers(server):
    """Qt heeft geen eigen PATCH (sendCustomRequest): het lichaam moet toch byte voor byte aankomen (#4427)."""
    lichaam = '{"area":{"kind":"areas","areas":[{"type":"buurt","ref":"BU1","label":"Één"}]}}'.encode()
    kop = {"Authorization": "Bearer t", "Content-Type": "application/json"}
    antwoord = QgisTransport().request("PATCH", server + "/ding", kop, lichaam)
    assert antwoord.status == 200
    assert antwoord.body == b"PATCH:" + lichaam + b"|application/json|Bearer t"


def test_patch_volgt_geen_omleiding(server):
    antwoord = QgisTransport().request("PATCH", server + "/omleiding", {"Authorization": "Bearer t"}, b"{}")
    assert antwoord.status == 307


def test_andere_methoden_blijven_geweigerd(server):
    for methode in ("HEAD", "OPTIONS"):
        with pytest.raises(ValueError):
            QgisTransport().request(methode, server + "/ding", {}, None)
