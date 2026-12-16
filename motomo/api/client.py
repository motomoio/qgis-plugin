# SPDX-License-Identifier: GPL-2.0-or-later
"""De API-client: voegt het token toe, ververst één keer stil bij een 401 en vertaalt fouten naar ApiError.
Importeert bewust niets uit qgis."""

from __future__ import annotations

import json
from typing import Any, Protocol

from .errors import ApiError, NotLoggedIn, error_from, onverwacht_antwoord
from .transport import GEEN_VERBINDING, TIJDSLIMIET_S, Response, Transport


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

    def get_bytes(self, url: str, *, auth: bool = True, headers: dict[str, str] | None = None) -> Response:
        return self._send("GET", url, dict(headers or {}), None, auth)

    def _send(self, method: str, url: str, headers: dict[str, str], body: bytes | None, auth: bool) -> Response:
        if auth:
            token = self._token_or_raise()
            antwoord = self._once(method, url, {**headers, "Authorization": f"Bearer {token}"}, body)
            if antwoord.status == 401:
                # Precies één stille poging met een ververst token; daarna is de 401 gewoon een fout.
                if self._tokens is None or not self._tokens.refresh():
                    raise NotLoggedIn()
                token = self._token_or_raise()
                antwoord = self._once(method, url, {**headers, "Authorization": f"Bearer {token}"}, body)
        else:
            antwoord = self._once(method, url, headers, body)
        if antwoord.status >= 400:
            raise error_from(antwoord)
        return antwoord

    def _token_or_raise(self) -> str:
        token = self._tokens.access_token() if self._tokens is not None else None
        if not token:
            raise NotLoggedIn()
        return token

    def _once(self, method: str, url: str, headers: dict[str, str], body: bytes | None) -> Response:
        try:
            return self._transport.request(method, url, headers, body, TIJDSLIMIET_S)
        except ApiError:
            raise
        except Exception:
            # Bewust zonder de oorspronkelijke tekst: die kan een header met token bevatten.
            raise ApiError(0, None, GEEN_VERBINDING) from None


def _parse(antwoord: Response) -> Any:
    if not antwoord.body:
        return None
    try:
        return json.loads(antwoord.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise ApiError(antwoord.status, None, onverwacht_antwoord(antwoord.status)) from None
