# SPDX-License-Identifier: GPL-2.0-or-later
"""Het transport: één HTTP-aanroep, blokkerend. `Response` en `Transport` hebben geen qgis nodig;
`QgisTransport` haalt qgis pas binnen bij de eerste aanroep, zodat `tests/unit` dit bestand zonder QGIS laadt."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

TIJDSLIMIET_S = 30
GEEN_VERBINDING = "Geen verbinding met motomo."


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
