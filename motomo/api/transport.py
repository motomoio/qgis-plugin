# SPDX-License-Identifier: GPL-2.0-or-later
"""Het transport: één HTTP-aanroep (GET, POST, PUT of DELETE), blokkerend. `Response` en `Transport` hebben geen
qgis nodig; `QgisTransport` haalt qgis pas binnen bij de eerste aanroep, zodat `tests/unit` dit bestand zonder
QGIS laadt."""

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


class SchrijfFout(Exception):
    """Een download kon niet naar schijf (vol, geen schrijfrecht). Zonder tekst: de aanroeper kent de map."""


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
        duur. Bij een fout, stilte of `geannuleerd()` blijft er geen bestand achter en volgt een ApiError; kan er niet
        naar `path` geschreven worden, dan een SchrijfFout."""
        ...


def _buiten_de_cache(verzoek) -> None:
    """Het verzoek en zijn antwoord blijven buiten de netwerkcache van QGIS: een antwoord kan een wachtwoord bevatten,
    het verzoek een access token, en die horen alleen in QgsAuthManager. Ook lezen we nooit een oud antwoord uit de
    cache."""
    from qgis.PyQt.QtNetwork import QNetworkRequest

    verzoek.setAttribute(QNetworkRequest.Attribute.CacheSaveControlAttribute, False)
    verzoek.setAttribute(
        QNetworkRequest.Attribute.CacheLoadControlAttribute, QNetworkRequest.CacheLoadControl.AlwaysNetwork
    )


def _verzoek(url: str, headers: dict[str, str]):
    from qgis.PyQt.QtCore import QByteArray, QUrl
    from qgis.PyQt.QtNetwork import QNetworkRequest

    verzoek = QNetworkRequest(QUrl(url))
    for naam, waarde in headers.items():
        verzoek.setRawHeader(QByteArray(naam.encode("utf-8")), QByteArray(waarde.encode("utf-8")))
    _buiten_de_cache(verzoek)
    return verzoek


def _kopregels(antwoord) -> dict[str, str]:
    return {
        bytes(naam).decode("latin-1").lower(): bytes(antwoord.rawHeader(naam)).decode("latin-1")
        for naam in antwoord.rawHeaderList()
    }


def _waarde(enum) -> int:
    """Het getal achter een Qt-enum: in Qt5 is de enum zelf een int, in Qt6 een Python-enum met `.value`."""
    return int(getattr(enum, "value", enum))


class QgisTransport:
    """Transport over de netwerkbeheerder van QGIS (QgsNetworkAccessManager), dus met de proxy- en SSL-instellingen
    van QGIS, maar buiten de netwerkcache. Niet over QgsBlockingNetworkRequest: die zet het opslaan in de cache weer
    aan (gemeten op QGIS 3.44 en 4.4), en dan staan een wachtwoord en een token leesbaar op schijf.

    Blokkeert de aanroepende thread (met een eigen eventloop), dus alleen vanuit een taak aanroepen.
    """

    def request(
        self, method: str, url: str, headers: dict[str, str], body: bytes | None, timeout_s: int = TIJDSLIMIET_S
    ) -> Response:
        from qgis.core import QgsNetworkAccessManager
        from qgis.PyQt.QtCore import QByteArray, QEventLoop, QTimer
        from qgis.PyQt.QtNetwork import QNetworkReply, QNetworkRequest

        from .errors import ApiError  # hier, want errors importeert Response uit dit bestand

        if method not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
            raise ValueError(f"niet ondersteunde methode: {method}")
        verzoek = _verzoek(url, headers)
        # Inactiviteitslimiet van Qt; de timer hieronder begrenst de totale duur.
        verzoek.setTransferTimeout(timeout_s * 1000)
        # Geen omleiding volgen, zoals eerder met QgsBlockingNetworkRequest: het token gaat nergens anders heen.
        verzoek.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute, QNetworkRequest.RedirectPolicy.ManualRedirectPolicy
        )

        beheerder = QgsNetworkAccessManager.instance()
        if method == "GET":
            antwoord = beheerder.get(verzoek)
        elif method == "PUT":
            antwoord = beheerder.put(verzoek, QByteArray(body or b""))
        elif method == "PATCH":
            # Qt kent geen eigen PATCH; een eigen werkwoord met lichaam (QNetworkAccessManager::sendCustomRequest).
            antwoord = beheerder.sendCustomRequest(verzoek, QByteArray(b"PATCH"), QByteArray(body or b""))
        elif method == "DELETE":
            if body:
                raise ValueError("DELETE zonder lichaam")
            antwoord = beheerder.deleteResource(verzoek)
        else:
            antwoord = beheerder.post(verzoek, QByteArray(body or b""))
        lus = QEventLoop()
        timer = QTimer()
        timer.setSingleShot(True)
        verlopen: list[bool] = []

        def te_lang() -> None:
            verlopen.append(True)
            antwoord.abort()

        timer.timeout.connect(te_lang)
        antwoord.finished.connect(lus.quit)
        timer.start(timeout_s * 1000)
        try:
            if not antwoord.isFinished():
                lus.exec()
        finally:
            timer.stop()

        try:
            status = antwoord.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
            fout = antwoord.error()
            # Een HTTP-foutstatus is een gewoon antwoord (Qt meldt hem als fout vanaf 200); een fout onder de 200 is
            # er een van het transport (verbinding, proxy, SSL, tijdslimiet): dan is er geen bruikbaar antwoord.
            transportfout = fout != QNetworkReply.NetworkError.NoError and _waarde(fout) < 200
            if verlopen or transportfout or not isinstance(status, int) or status <= 0:
                raise ApiError(0, None, GEEN_VERBINDING)
            return Response(status, _kopregels(antwoord), bytes(antwoord.readAll()))
        finally:
            antwoord.deleteLater()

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
        from qgis.PyQt.QtCore import QEventLoop, QTimer
        from qgis.PyQt.QtNetwork import QNetworkReply, QNetworkRequest

        from .errors import ApiError

        if method != "GET":
            raise ValueError(f"niet ondersteunde methode: {method}")
        verzoek = _verzoek(url, headers)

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
        kopregels = _kopregels(antwoord)
        antwoord.deleteLater()
        lengte = kopregels.get("content-length", "")
        compleet = (
            code == 200
            and fout == QNetworkReply.NetworkError.NoError
            and not stand["afgebroken"]
            and not stand["mislukt"]
            and (not lengte.isdigit() or int(lengte) == stand["geschreven"])
        )
        if stand["mislukt"]:  # de link is verbruikt, maar het ligt aan de schijf, niet aan de verbinding
            try:
                os.unlink(path)
            except OSError:
                pass
            raise SchrijfFout()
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
