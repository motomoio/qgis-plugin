# SPDX-License-Identifier: GPL-2.0-or-later
"""Het transport: één HTTP-aanroep, blokkerend. `Response` en `Transport` hebben geen qgis nodig;
`QgisTransport` haalt qgis pas binnen bij de eerste aanroep, zodat `tests/unit` dit bestand zonder QGIS laadt."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

TIJDSLIMIET_S = 30
GEEN_VERBINDING = "Geen verbinding met motomo."
MAX_KLEIN_BODY = 1024 * 1024  # een foutlichaam of statusregel; groter lezen we niet in
CONTROLE_MS = 200  # zo vaak kijkt een download of er is geannuleerd


@dataclass(frozen=True)
class Response:
    status: int
    headers: dict[str, str]  # namen met kleine letters
    body: bytes


class Transport(Protocol):
    def request(
        self, method: str, url: str, headers: dict[str, str], body: bytes | None, timeout_s: int = TIJDSLIMIET_S
    ) -> Response:
        """Voert de aanroep uit. Een HTTP-foutstatus is een gewone Response; geen antwoord een ApiError met status 0."""
        ...

    def download(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        path: Path,
        *,
        stil_s: int = TIJDSLIMIET_S,
        geannuleerd: Callable[[], bool] | None = None,
    ) -> Response:
        """Als `request`, maar een antwoord met status 200 gaat in stukken naar `path` en niet door het geheugen:
        de Response heeft dan een leeg lichaam. Elk ander antwoord (202, een fout) komt gewoon in `body` (klein) en
        raakt `path` niet. De limiet is er een op stilte: `stil_s` seconden zonder nieuwe bytes, niet op de totale
        duur. Bij een fout, stilte of `geannuleerd()` blijft er geen bestand achter en volgt een ApiError."""
        ...


class QgisTransport:
    """Transport over QgsBlockingNetworkRequest, dus met de proxy-, SSL- en timeout-instellingen van QGIS.

    Blokkeert de aanroepende thread (met een eigen eventloop), dus alleen vanuit een taak of een bewuste
    gebruikersactie aanroepen, nooit in een lus op de hoofdthread.
    """

    def request(
        self, method: str, url: str, headers: dict[str, str], body: bytes | None, timeout_s: int = TIJDSLIMIET_S
    ) -> Response:
        from qgis.core import QgsBlockingNetworkRequest
        from qgis.PyQt.QtCore import QByteArray, QTimer, QUrl
        from qgis.PyQt.QtNetwork import QNetworkRequest

        from .errors import ApiError  # hier, want errors importeert Response uit dit bestand

        verzoek = QNetworkRequest(QUrl(url))
        for naam, waarde in headers.items():
            verzoek.setRawHeader(QByteArray(naam.encode("utf-8")), QByteArray(waarde.encode("utf-8")))
        # Inactiviteitslimiet van Qt; de timer hieronder begrenst de totale duur.
        verzoek.setTransferTimeout(timeout_s * 1000)

        blokkerend = QgsBlockingNetworkRequest()
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(blokkerend.abort)
        timer.start(timeout_s * 1000)
        try:
            if method == "GET":
                fout = blokkerend.get(verzoek, True)
            elif method == "POST":
                fout = blokkerend.post(verzoek, QByteArray(body or b""), True)
            else:
                raise ValueError(f"niet ondersteunde methode: {method}")
        finally:
            timer.stop()

        antwoord = blokkerend.reply()
        status = antwoord.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        # Een HTTP-foutstatus komt als ServerExceptionError mét antwoord; alles zonder statuscode is geen antwoord.
        if not isinstance(status, int) or status <= 0:
            raise ApiError(0, None, GEEN_VERBINDING)
        codes = QgsBlockingNetworkRequest.ErrorCode
        if fout not in (codes.NoError, codes.ServerExceptionError):
            raise ApiError(0, None, GEEN_VERBINDING)
        kopregels = {
            bytes(naam).decode("latin-1").lower(): bytes(antwoord.rawHeader(naam)).decode("latin-1")
            for naam in antwoord.rawHeaderList()
        }
        return Response(status, kopregels, bytes(antwoord.content()))

    def download(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        path: Path,
        *,
        stil_s: int = TIJDSLIMIET_S,
        geannuleerd: Callable[[], bool] | None = None,
    ) -> Response:
        """Stroomt een 200-antwoord naar `path` via de netwerkbeheerder van QGIS (proxy en SSL zoals elders), met een
        eigen eventloop in de aanroepende thread. Zie `Transport.download`."""
        from qgis.core import QgsNetworkAccessManager
        from qgis.PyQt.QtCore import QByteArray, QEventLoop, QTimer, QUrl
        from qgis.PyQt.QtNetwork import QNetworkReply, QNetworkRequest

        from .errors import ApiError

        if method != "GET":
            raise ValueError(f"niet ondersteunde methode: {method}")
        verzoek = QNetworkRequest(QUrl(url))
        for naam, waarde in headers.items():
            verzoek.setRawHeader(QByteArray(naam.encode("utf-8")), QByteArray(waarde.encode("utf-8")))

        lus = QEventLoop()
        antwoord = QgsNetworkAccessManager.instance().get(verzoek)
        stilte, wacht = QTimer(), QTimer()
        stilte.setSingleShot(True)
        stand: dict = {"bestand": None, "geschreven": 0, "afgebroken": False, "mislukt": False}
        klein = bytearray()  # alles behalve een 200: een foutlichaam of {"status":"bezig"}, nooit groot

        def status() -> int | None:
            waarde = antwoord.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
            return waarde if isinstance(waarde, int) else None

        def lees() -> None:
            data = bytes(antwoord.readAll())
            if not data:
                return
            stilte.start(stil_s * 1000)
            if status() == 200:
                try:
                    if stand["bestand"] is None:
                        stand["bestand"] = open(path, "wb")
                    stand["bestand"].write(data)
                    stand["geschreven"] += len(data)
                except OSError:
                    stand["mislukt"] = True
                    antwoord.abort()
            elif len(klein) < MAX_KLEIN_BODY:
                klein.extend(data[: MAX_KLEIN_BODY - len(klein)])

        def stil() -> None:
            stand["afgebroken"] = True
            antwoord.abort()

        def let_op() -> None:
            if geannuleerd is not None and geannuleerd():
                stand["afgebroken"] = True
                antwoord.abort()

        def klaar() -> None:
            lees()
            lus.quit()

        stilte.timeout.connect(stil)
        wacht.timeout.connect(let_op)
        antwoord.readyRead.connect(lees)
        antwoord.finished.connect(klaar)
        stilte.start(stil_s * 1000)
        wacht.start(CONTROLE_MS)
        try:
            lus.exec()
        finally:
            stilte.stop()
            wacht.stop()
            if stand["bestand"] is not None:
                stand["bestand"].close()

        code = status()
        fout = antwoord.error()
        kopregels = {
            bytes(naam).decode("latin-1").lower(): bytes(antwoord.rawHeader(naam)).decode("latin-1")
            for naam in antwoord.rawHeaderList()
        }
        antwoord.deleteLater()
        lengte = kopregels.get("content-length", "")
        compleet = (
            code == 200
            and fout == QNetworkReply.NetworkError.NoError
            and not stand["afgebroken"]
            and not stand["mislukt"]
            and (not lengte.isdigit() or int(lengte) == stand["geschreven"])
        )
        if code == 200 and compleet:
            if stand["bestand"] is None:  # een leeg lichaam: het bestand bestaat dan toch
                open(path, "wb").close()
            return Response(code, kopregels, b"")
        # Alles hieronder laat geen (half) bestand achter.
        if code == 200 or code is None or code <= 0 or stand["afgebroken"]:
            try:
                os.unlink(path)
            except OSError:
                pass
            if stand["afgebroken"] and geannuleerd is not None and geannuleerd():
                raise ApiError(0, "GEANNULEERD", "Geannuleerd.")
            raise ApiError(0, None, GEEN_VERBINDING)
        return Response(code, kopregels, bytes(klein))
