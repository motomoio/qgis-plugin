# SPDX-License-Identifier: GPL-2.0-or-later
"""Fouten van de motomo-API. Importeert bewust niets uit qgis."""

from __future__ import annotations

import json
from typing import Any

from .transport import Response


class ApiError(Exception):
    """Een mislukte aanroep. `status` 0 betekent: er is geen antwoord van de server gekomen."""

    def __init__(
        self,
        status: int,
        code: str | None,
        message: str,
        retry_after_s: int | None = None,
        details: dict[str, Any] | None = None,
    ):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.retry_after_s = retry_after_s
        self.details = details if details is not None else {}

    def __str__(self) -> str:
        return self.message

    def __repr__(self) -> str:
        return f"ApiError(status={self.status!r}, code={self.code!r}, message={self.message!r})"


class OngeldigVerzoek(ValueError):
    """De plugin stuurt dit verzoek niet: een id of naam die de dienst nooit aanneemt. Er is niets verzonden; de tekst
    is voor de gebruiker."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message

    def __str__(self) -> str:
        return self.message


class NotLoggedIn(Exception):
    """Er is geen (bruikbare) sessie: de gebruiker moet opnieuw inloggen."""

    def __init__(self, message: str = "Niet ingelogd bij motomo."):
        super().__init__(message)
        self.message = message

    def __str__(self) -> str:
        return self.message


def onverwacht_antwoord(status: int) -> str:
    return f"motomo gaf een onverwacht antwoord (status {status})."


def _retry_after(headers: dict[str, str]) -> int | None:
    waarde = headers.get("retry-after", "").strip()
    # Alleen de vorm in seconden; een HTTP-datum negeren we.
    return int(waarde) if waarde.isdigit() else None


def _kopwaarde(headers: dict[str, str], naam: str) -> str | None:
    """Een parameter uit `WWW-Authenticate: Bearer error="...", scope="..."` (RFC 6750 §3), als die er staat."""
    kop = headers.get("www-authenticate", "")
    for deel in kop.replace("Bearer ", " ", 1).split(","):
        sleutel, _, waarde = deel.strip().partition("=")
        if sleutel.strip() == naam and len(waarde) >= 2 and waarde[0] == waarde[-1] == '"':
            return waarde[1:-1]
    return None


def _www_authenticate_fout(headers: dict[str, str]) -> str | None:
    return _kopwaarde(headers, "error")


def _json_object(body: bytes) -> dict[str, Any] | None:
    try:
        data = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def error_from(response: Response) -> ApiError:
    """Maakt een ApiError van een foutantwoord. Kent drie vormen en valt anders terug op een vaste zin.

    - backend: {"statusCode", "code"?, "message"}
    - raster:  {"error": {"code", "message", ...extra velden naar details}}
    - OAuth:   {"error": "<code>", "error_description"?} (zonder statusCode)
    """
    status = response.status
    retry = _retry_after(response.headers)
    data = _json_object(response.body)
    if data is None:
        kopcode = "insufficient_scope" if _www_authenticate_fout(response.headers) == "insufficient_scope" else None
        return ApiError(status, kopcode, onverwacht_antwoord(status), retry)

    fout = data.get("error")
    if isinstance(fout, dict):
        code = fout.get("code")
        bericht = fout.get("message")
        details = {k: v for k, v in fout.items() if k not in ("code", "message")}
    elif isinstance(fout, str) and "statusCode" not in data:
        # OAuth; een NestJS-antwoord heeft statusCode en een `error` met de statusnaam ("Not Found"), geen code.
        code = fout
        bericht = data.get("error_description")
        details = {k: v for k, v in data.items() if k not in ("error", "error_description")}
    else:
        code = data.get("code")
        bericht = data.get("message")
        details = {k: v for k, v in data.items() if k not in ("statusCode", "code", "message")}

    if not isinstance(code, str):
        code = None
    if code is None and _www_authenticate_fout(response.headers) == "insufficient_scope":
        code = "insufficient_scope"
        scope = _kopwaarde(response.headers, "scope")
        if scope is not None:
            details = {**details, "scope": scope}
    if not isinstance(bericht, str) or not bericht:
        bericht = onverwacht_antwoord(status)
    return ApiError(status, code, bericht, retry, details)
