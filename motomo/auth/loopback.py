# SPDX-License-Identifier: GPL-2.0-or-later
"""De loopback-redirect van OAuth voor native apps (RFC 8252): een tijdelijke server op 127.0.0.1 die één
callback ontvangt. Importeert bewust niets uit qgis."""

from __future__ import annotations

import errno
import hmac
import os
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable
from urllib.parse import parse_qs, urlsplit

CALLBACK_PAD = "/callback"
ADRES = "127.0.0.1"
_POLL_S = 0.1

_PAGINA = (
    '<!doctype html><html lang="nl"><head><meta charset="utf-8"><title>motomo</title></head>'
    "<body><p>{tekst}</p></body></html>"
)
_KLAAR = "Je kunt dit tabblad sluiten."
_AFGEWEZEN = "Dit verzoek hoort niet bij een lopende login."


class LoginCancelled(Exception):
    """De gebruiker koos Annuleren of weigerde toegang in de browser. `fout` is de OAuth-foutcode uit de callback
    (`access_denied`, `invalid_scope`), of None als de gebruiker in QGIS annuleerde."""

    def __init__(self, fout: str | None = None):
        super().__init__(fout or "geannuleerd")
        self.fout = fout


class LoginTimedOut(Exception):
    """De browser kwam niet terug binnen de tijd."""


def _is_bezet(port: int) -> bool:
    """Luistert er een proces op deze poort (op 127.0.0.1 of op alle adressen)? Een poort in TIME_WAIT
    van een vorige login accepteert geen verbindingen en geldt dus als vrij."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(1)
        return probe.connect_ex((ADRES, port)) == 0


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    # Op POSIX laat dit een poort in TIME_WAIT hergebruiken (de volgende login). Op macOS laat het ook binden naast
    # een proces dat op *:poort luistert, dus de poort wordt eerst met een verbinding getoetst (_is_bezet).
    # Op Windows zou het dubbel binden toestaan.
    allow_reuse_address = os.name != "nt"

    def __init__(self, port: int):
        self.state: str | None = None
        self.uitkomst: tuple[str, str] | None = None  # ("code", waarde) of ("error", waarde)
        self.lock = threading.Lock()
        if port and _is_bezet(port):
            raise OSError(errno.EADDRINUSE, "poort is bezet")
        super().__init__((ADRES, port), _Handler)


class _Handler(BaseHTTPRequestHandler):
    server: _Server

    def log_message(self, *_args) -> None:
        # De callback-URL bevat de code; nooit loggen.
        return

    def do_GET(self) -> None:  # noqa: N802 - naam is vastgelegd door BaseHTTPRequestHandler
        url = urlsplit(self.path)
        if url.path != CALLBACK_PAD:
            self._antwoord(404, _AFGEWEZEN)
            return
        params = {k: v[0] for k, v in parse_qs(url.query).items() if v}
        state = params.get("state")
        verwacht = self.server.state
        state_klopt = state is not None and verwacht is not None and hmac.compare_digest(state, verwacht)
        with self.server.lock:
            if self.server.uitkomst is not None:
                self._antwoord(400, _AFGEWEZEN)
            elif "error" in params and (state is None or state_klopt):
                self.server.uitkomst = ("error", params["error"])
                self._antwoord(200, _KLAAR)
            elif state_klopt and params.get("code"):
                self.server.uitkomst = ("code", params["code"])
                self._antwoord(200, _KLAAR)
            else:
                self._antwoord(400, _AFGEWEZEN)

    def _antwoord(self, status: int, tekst: str) -> None:
        body = _PAGINA.format(tekst=tekst).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


class LoopbackServer:
    """Luistert op 127.0.0.1 vanaf de constructie; een bezette poort geeft OSError."""

    address = ADRES

    def __init__(self, port: int = 0):
        self._server = _Server(port)
        self.port: int = self._server.server_address[1]
        self.redirect_uri = f"http://{ADRES}:{self.port}{CALLBACK_PAD}"
        self._draad = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": _POLL_S}, daemon=True
        )
        self._draad.start()
        self._gesloten = False

    def expect(self, state: str) -> None:
        """Legt de state vast vóór de browser opent, zodat een snelle callback niet te vroeg komt."""
        self._server.state = state

    def wait(self, state: str, timeout_s: int = 300, cancelled: Callable[[], bool] = lambda: False) -> str:
        """Wacht op de callback en geeft de code. De server wordt daarna altijd gesloten."""
        self.expect(state)
        einde = time.monotonic() + timeout_s
        try:
            while True:
                uitkomst = self._server.uitkomst
                if uitkomst is not None:
                    soort, waarde = uitkomst
                    if soort == "code":
                        return waarde
                    # Alleen een gewone foutcode doorgeven; de callback komt van buiten de plugin.
                    gewoon = waarde.isascii() and waarde.replace("_", "").isalpha() and len(waarde) <= 64
                    raise LoginCancelled(waarde if gewoon else None)
                if cancelled():
                    raise LoginCancelled()
                if time.monotonic() >= einde:
                    raise LoginTimedOut()
                time.sleep(_POLL_S / 2)
        finally:
            self.close()

    def close(self) -> None:
        if self._gesloten:
            return
        self._gesloten = True
        self._server.shutdown()
        self._server.server_close()
        self._draad.join(2)
