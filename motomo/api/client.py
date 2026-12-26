# SPDX-License-Identifier: GPL-2.0-or-later
"""De API-client: voegt het token toe, ververst één keer stil bij een 401 en vertaalt fouten naar ApiError.
Importeert bewust niets uit qgis."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

from .. import config
from .errors import ApiError, NotLoggedIn, error_from, onverwacht_antwoord
from .transport import GEEN_VERBINDING, TIJDSLIMIET_S, Response, SchrijfFout, Transport


class TokenSource(Protocol):
    def access_token(self) -> str | None:
        """Het huidige toegangstoken; None betekent: niet ingelogd."""
        ...

    def refresh(self) -> bool:
        """Ververst de sessie. False: verversen mislukt en de sessie is gewist."""
        ...


class ApiClient:
    def __init__(self, transport: Transport, tokens: TokenSource | None):
        self._transport = transport
        self._tokens = tokens

    def get_json(self, url: str, *, auth: bool = True) -> Any:
        antwoord = self._send("GET", url, {"Accept": "application/json"}, None, auth)
        return _parse(antwoord)

    def post_json(self, url: str, body: dict, *, auth: bool = True) -> tuple[Response, Any]:
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        antwoord = self._send("POST", url, headers, json.dumps(body).encode("utf-8"), auth)
        return antwoord, _parse(antwoord)

    def put_json(self, url: str, body: dict | None = None) -> tuple[Response, Any]:
        """Een PUT naar de dienst, met token. Alleen naar de geconfigureerde dienst (`config.API_URL`): een schrijfactie
        gaat nooit met het token naar een andere host."""
        return self._schrijf("PUT", url, body)

    def post_naar_dienst(self, url: str, body: dict) -> tuple[Response, Any]:
        """Een POST die iets maakt, met token en compacte JSON; zoals `put_json` alleen naar de dienst. Een status vanaf
        400 is een ApiError; bij een omleiding komt het lichaam niet mee en beslist de aanroeper."""
        return self._schrijf("POST", url, body)

    def post_bytes_naar_dienst(self, url: str, lichaam: bytes) -> tuple[Response, Any]:
        """Als `post_naar_dienst`, met een lichaam dat de aanroeper al als JSON vastlegde: precies deze bytes gaan weg
        (de proefstand van een gebiedswijziging en het opslaan daarna sturen hetzelfde lichaam)."""
        return self._schrijf_bytes("POST", url, lichaam)

    def patch_bytes_naar_dienst(self, url: str, lichaam: bytes) -> tuple[Response, Any]:
        """Een PATCH met precies deze JSON-bytes, met token en alleen naar de dienst, zoals `put_json`."""
        return self._schrijf_bytes("PATCH", url, lichaam)

    def _schrijf(self, method: str, url: str, body: dict | None) -> tuple[Response, Any]:
        return self._schrijf_bytes(method, url, None if body is None else json_lichaam(body))

    def _schrijf_bytes(self, method: str, url: str, lichaam: bytes | None) -> tuple[Response, Any]:
        if not _op_de_dienst(url):
            raise ValueError(f"{method} alleen naar de dienst van motomo")
        headers = {"Accept": "application/json"}
        if lichaam is not None:
            headers["Content-Type"] = "application/json"
        antwoord = self._send(method, url, headers, lichaam, True)
        if not 200 <= antwoord.status < 300:
            return antwoord, None  # een omleiding: het lichaam is niet van de dienst; de aanroeper beslist
        return antwoord, _parse(antwoord)

    def delete(self, url: str) -> Response:
        """Een DELETE naar de dienst, met token en zonder lichaam; alleen naar de geconfigureerde dienst, zoals PUT. Een
        status vanaf 400 is een ApiError; elk ander antwoord (ook een omleiding, die het transport niet volgt) komt
        terug en de aanroeper beslist of het een bevestiging is."""
        if not _op_de_dienst(url):
            raise ValueError("DELETE alleen naar de dienst van motomo")
        return self._send("DELETE", url, {"Accept": "application/json"}, None, True)

    def get_bytes(self, url: str, *, auth: bool = True, headers: dict[str, str] | None = None) -> Response:
        return self._send("GET", url, dict(headers or {}), None, auth)

    def download(
        self,
        url: str,
        path: Path,
        *,
        auth: bool = True,
        headers: dict[str, str] | None = None,
        geannuleerd: Callable[[], bool] | None = None,
    ) -> Response:
        """Als `get_bytes`, maar een 200 gaat in stukken naar `path` (lichaam van de Response leeg) en de tijdslimiet
        is er een op stilte (30 s zonder bytes). Elk ander antwoord komt in `body`; een status >= 400 is een
        ApiError en laat geen bestand achter."""
        return self._send("GET", url, dict(headers or {}), None, auth, (path, geannuleerd))

    def _send(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body: bytes | None,
        auth: bool,
        naar_bestand: tuple[Path, Callable[[], bool] | None] | None = None,
    ) -> Response:
        if auth:
            token = self._token_or_raise()
            antwoord = self._once(method, url, {**headers, "Authorization": f"Bearer {token}"}, body, naar_bestand)
            if antwoord.status == 401:
                # Precies één stille poging met een ververst token; daarna is de 401 gewoon een fout.
                if self._tokens is None or not self._tokens.refresh():
                    raise NotLoggedIn()
                token = self._token_or_raise()
                antwoord = self._once(method, url, {**headers, "Authorization": f"Bearer {token}"}, body, naar_bestand)
        else:
            antwoord = self._once(method, url, headers, body, naar_bestand)
        if antwoord.status >= 400:
            if naar_bestand is not None:
                try:
                    os.unlink(naar_bestand[0])
                except OSError:
                    pass
            raise error_from(antwoord)
        return antwoord

    def _token_or_raise(self) -> str:
        token = self._tokens.access_token() if self._tokens is not None else None
        if not token:
            raise NotLoggedIn()
        return token

    def _once(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body: bytes | None,
        naar_bestand: tuple[Path, Callable[[], bool] | None] | None = None,
    ) -> Response:
        try:
            if naar_bestand is not None:
                pad, geannuleerd = naar_bestand
                return self._transport.download(
                    method, url, headers, pad, stil_s=TIJDSLIMIET_S, geannuleerd=geannuleerd
                )
            return self._transport.request(method, url, headers, body, TIJDSLIMIET_S)
        except (ApiError, SchrijfFout):
            raise
        except Exception:
            # Bewust zonder de oorspronkelijke tekst: die kan een header met token bevatten.
            raise ApiError(0, None, GEEN_VERBINDING) from None


def json_lichaam(body: dict) -> bytes:
    """Het lichaam van een schrijfactie: compacte JSON, zodat een grote vorm zo klein mogelijk de deur uitgaat. Ook
    core/nieuw_project.py meet hiermee de grootte."""
    return json.dumps(body, separators=(",", ":")).encode("utf-8")


def _op_de_dienst(url: str) -> bool:
    try:
        doel, dienst = urlsplit(url), urlsplit(config.API_URL)
    except ValueError:
        return False
    return (doel.scheme, doel.netloc) == (dienst.scheme, dienst.netloc) and bool(dienst.netloc)


def _parse(antwoord: Response) -> Any:
    if not antwoord.body:
        return None
    try:
        return json.loads(antwoord.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise ApiError(antwoord.status, None, onverwacht_antwoord(antwoord.status)) from None
