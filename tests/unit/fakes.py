# SPDX-License-Identifier: GPL-2.0-or-later
"""Testdubbels voor de API-laag: een transport met een wachtrij van antwoorden en een tokenbron."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from motomo.api.transport import Response


@dataclass
class Call:
    method: str
    url: str
    headers: dict[str, str]
    body: bytes | None
    timeout_s: int


class FakeTransport:
    """Geeft de Responses uit de wachtrij één voor één terug en legt elke aanroep vast.

    Een Exception in de wachtrij wordt opgegooid in plaats van teruggegeven. Een lege wachtrij is een
    testfout (AssertionError): een onverwachte extra aanroep mag nooit stil slagen.
    """

    def __init__(self, *antwoorden: Response | Exception):
        self.queue = list(antwoorden)
        self.calls: list[Call] = []

    def request(
        self, method: str, url: str, headers: dict[str, str], body: bytes | None, timeout_s: int = 30
    ) -> Response:
        self.calls.append(Call(method, url, dict(headers), body, timeout_s))
        if not self.queue:
            raise AssertionError(f"onverwachte aanroep {method} {url}: wachtrij is leeg")
        volgende = self.queue.pop(0)
        if isinstance(volgende, Exception):
            raise volgende
        return volgende

    def download(self, method, url, headers, path, *, stil_s=30, geannuleerd=None) -> Response:
        """Als `request`, met de regels van `Transport.download`: een 200 gaat naar `path`, het lichaam blijft leeg."""
        self.calls.append(Call(method, url, dict(headers), None, stil_s))
        if not self.queue:
            raise AssertionError(f"onverwachte aanroep {method} {url}: wachtrij is leeg")
        volgende = self.queue.pop(0)
        if isinstance(volgende, Exception):
            raise volgende
        if volgende.status == 200:
            Path(path).write_bytes(volgende.body)
            return Response(200, volgende.headers, b"")
        return volgende


class FakeTokens:
    """Tokenbron met vaste tokens: `access_token()` geeft het huidige token, `refresh()` het volgende."""

    def __init__(self, huidig: str | None = "oud", na_verversen: str | None = "nieuw"):
        self.huidig = huidig
        self.na_verversen = na_verversen
        self.refresh_calls = 0

    def access_token(self) -> str | None:
        return self.huidig

    def refresh(self) -> bool:
        self.refresh_calls += 1
        self.huidig = self.na_verversen
        return self.na_verversen is not None


def json_response(status: int, payload: Any, **headers: str) -> Response:
    import json

    return Response(status, {k.lower(): v for k, v in headers.items()}, json.dumps(payload).encode())
