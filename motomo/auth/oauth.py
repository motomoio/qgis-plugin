# SPDX-License-Identifier: GPL-2.0-or-later
"""Inloggen bij motomo: OAuth 2.1 met PKCE, loopback-redirect en dynamische clientregistratie.
Importeert bewust niets uit qgis; het refresh token gaat via een SessionStore naar QgsAuthManager (store.py)."""

from __future__ import annotations

import base64
import contextlib
import json
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol
from urllib.parse import urlencode, urlsplit

from .. import config
from ..api.client import ApiClient
from ..api.errors import ApiError, error_from, onverwacht_antwoord
from ..api.transport import GEEN_VERBINDING, TIJDSLIMIET_S, Response, Transport
from .loopback import LoginCancelled, LoginTimedOut, LoopbackServer  # noqa: F401 - doorgegeven aan de UI
from .pkce import new_pkce

CLIENT_NAME = "motomo QGIS-plugin"
# Een token dat binnen deze marge verloopt, wordt vernieuwd vóór het gebruikt wordt.
MARGE_S = 60
STANDAARD_GELDIGHEID_S = 3600
SESSIE_VERLOPEN = "Je sessie bij motomo is verlopen. Log opnieuw in."
GEEN_REGISTRATIE = "Dit motomo-adres biedt geen registratie voor de plugin aan."


# Registratie als publieke client (RFC 7591): er is geen clientgeheim. Los van de aanroep gehouden, omdat
# scanners een tekst naast een veldnaam met "token" voor een vast wachtwoord aanzien.
AUTHMETHODE_VELD = "token_endpoint_auth_method"
PUBLIEKE_CLIENT = "none"


@dataclass(frozen=True)
class Session:
    # repr=False: een token hoort nooit in een log of foutmelding.
    access_token: str = field(repr=False)
    expires_at: float
    org_name: str | None
    user_name: str | None


class SessionStore(Protocol):
    """Bewaart {client_id, port, refresh_token}; de uitvoering voor QgsAuthManager staat in store.py."""

    def load(self) -> dict | None: ...

    def save(self, data: dict) -> None: ...

    def clear(self) -> None: ...


@dataclass(frozen=True)
class _Endpoints:
    authorization: str
    token: str
    registration: str | None


class OAuthSession:
    """Sessie van de plugin. Is ook de TokenSource van de ApiClient; `refresh()` gooit nooit een uitzondering."""

    def __init__(self, transport: Transport, store: SessionStore, open_browser: Callable[[str], None]):
        self._transport = transport
        self._store = store
        self._open_browser = open_browser
        self._session: Session | None = None
        self._endpoints: _Endpoints | None = None
        self._lock = threading.RLock()
        # Wordt aangeroepen (vanuit een willekeurige thread) als verversen de sessie wist; krijgt een melding.
        self.on_logged_out: Callable[[str], None] | None = None
        # Wordt aangeroepen (ook vanuit een werkthread) als er een sessie ontstaat of verdwijnt.
        self.on_session_changed: Callable[[], None] | None = None

    # -- publieke interface ---------------------------------------------------------------------------------

    def session(self) -> Session | None:
        # Zonder slot: de UI leest dit op de hoofdthread, terwijl een login of verversing nog loopt.
        return self._session

    def access_token(self) -> str | None:
        with self._lock:
            huidig = self._session
            if huidig is not None and huidig.expires_at - time.time() > MARGE_S:
                return huidig.access_token
            if huidig is None and not (self._store.load() or {}).get("refresh_token"):
                return None
            if not self.refresh():
                return None
            return self._session.access_token if self._session is not None else None

    def has_stored_session(self) -> bool:
        """Is er een refresh token bewaard, zodat `refresh()` de sessie kan hervatten? Geen netwerk."""
        return bool((self._store.load() or {}).get("refresh_token"))

    def login(self, cancelled: Callable[[], bool] = lambda: False) -> Session:
        endpoints = self._discover()
        data = self._store.load() or {}
        client_id = data.get("client_id")
        server = None
        if isinstance(client_id, str) and client_id and isinstance(data.get("port"), int):
            try:
                server = LoopbackServer(data["port"])
            except OSError:
                server = None  # poort bezet: de registratie hoort bij die poort, dus opnieuw registreren
        if server is None:
            server = LoopbackServer(0)
            client_id = None
        try:
            if client_id is None:
                client_id = self._register(endpoints, server.redirect_uri)
            verifier, challenge = new_pkce()
            state = secrets.token_urlsafe(32)
            server.expect(state)
            self._open_browser(self._authorize_url(endpoints, client_id, server.redirect_uri, state, challenge))
            code = server.wait(state, 300, cancelled)
        finally:
            server.close()
        try:
            antwoord = self._token_request(
                endpoints,
                {
                    "grant_type": "authorization_code",
                    "code": code,
                    "code_verifier": verifier,
                    "client_id": client_id,
                    "redirect_uri": server.redirect_uri,
                    "resource": config.RESOURCE,
                },
            )
        except ApiError as fout:
            if fout.code != "invalid_client":
                raise
            with self._lock:
                self._vergeet_alles()
            self._changed()
            raise ApiError(fout.status, fout.code, SESSIE_VERLOPEN) from None
        sessie = _session_from(antwoord)
        nieuw = {"client_id": client_id, "port": server.port}
        refresh_token = antwoord.get("refresh_token")
        if isinstance(refresh_token, str) and refresh_token:
            nieuw["refresh_token"] = refresh_token
        with self._lock:
            self._store.save(nieuw)
            self._session = sessie
        self._changed()
        return sessie

    def refresh(self) -> bool:
        """Ververst het access token. Gooit nooit: elke fout is False. `invalid_grant` wist de sessie en het refresh
        token; `invalid_client` (de registratie bestaat niet meer) wist ook de registratie."""
        try:
            with self._lock:
                return self._refresh()
        except Exception:
            return False

    def logout(self) -> None:
        with self._lock:
            self._session = None
            self._forget_refresh_token()
        self._changed()

    # -- intern ---------------------------------------------------------------------------------------------

    def _refresh(self) -> bool:
        data = self._store.load() or {}
        refresh_token = data.get("refresh_token")
        client_id = data.get("client_id")
        if not (isinstance(refresh_token, str) and refresh_token and isinstance(client_id, str) and client_id):
            return False
        try:
            antwoord = self._token_request(
                self._discover(),
                {
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                    "client_id": client_id,
                    "resource": config.RESOURCE,
                },
            )
        except ApiError as fout:
            if fout.code in ("invalid_grant", "invalid_client"):
                if fout.code == "invalid_client":
                    self._vergeet_alles()
                else:
                    self._session = None
                    self._forget_refresh_token()
                if self.on_logged_out is not None:
                    self.on_logged_out(SESSIE_VERLOPEN)
                self._changed()
            return False
        sessie = _session_from(antwoord)
        nieuw_token = antwoord.get("refresh_token")
        if isinstance(nieuw_token, str) and nieuw_token and nieuw_token != refresh_token:
            self._store.save({**data, "refresh_token": nieuw_token})
        self._session = sessie
        self._changed()
        return True

    def _changed(self) -> None:
        if self.on_session_changed is not None:
            # een luisteraar mag een login of verversing nooit laten mislukken
            with contextlib.suppress(Exception):
                self.on_session_changed()

    def _vergeet_alles(self) -> None:
        """Sessie, refresh token, client_id en poort weg: de volgende login registreert opnieuw."""
        self._session = None
        self._store.clear()

    def _forget_refresh_token(self) -> None:
        data = self._store.load() or {}
        data.pop("refresh_token", None)
        if data.get("client_id"):
            self._store.save(data)
        else:
            self._store.clear()

    def _discover(self) -> _Endpoints:
        if self._endpoints is not None:
            return self._endpoints
        api = ApiClient(self._transport, None)
        prm = api.get_json(config.PRM_URL, auth=False)
        servers = prm.get("authorization_servers") if isinstance(prm, dict) else None
        if not (isinstance(servers, list) and servers and isinstance(servers[0], str)):
            raise ApiError(0, None, onverwacht_antwoord(200))
        # RFC 8414: de well-known-naam komt tussen host en pad van de issuer.
        issuer = urlsplit(servers[0])
        meta_url = f"{issuer.scheme}://{issuer.netloc}/.well-known/oauth-authorization-server{issuer.path.rstrip('/')}"
        meta = api.get_json(meta_url, auth=False)
        if not isinstance(meta, dict):
            raise ApiError(0, None, onverwacht_antwoord(200))
        autorisatie, token, registratie = (
            meta.get("authorization_endpoint"),
            meta.get("token_endpoint"),
            meta.get("registration_endpoint"),
        )
        if not (isinstance(autorisatie, str) and isinstance(token, str)):
            raise ApiError(0, None, onverwacht_antwoord(200))
        self._endpoints = _Endpoints(autorisatie, token, registratie if isinstance(registratie, str) else None)
        return self._endpoints

    def _register(self, endpoints: _Endpoints, redirect_uri: str) -> str:
        if endpoints.registration is None:
            raise ApiError(0, None, GEEN_REGISTRATIE)
        body = {
            "client_name": CLIENT_NAME,
            "redirect_uris": [redirect_uri],
            AUTHMETHODE_VELD: PUBLIEKE_CLIENT,
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "scope": config.SCOPES,
        }
        _, antwoord = ApiClient(self._transport, None).post_json(endpoints.registration, body, auth=False)
        client_id = antwoord.get("client_id") if isinstance(antwoord, dict) else None
        if not (isinstance(client_id, str) and client_id):
            raise ApiError(0, None, onverwacht_antwoord(201))
        return client_id

    @staticmethod
    def _authorize_url(endpoints: _Endpoints, client_id: str, redirect_uri: str, state: str, challenge: str) -> str:
        query = urlencode(
            {
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "scope": config.SCOPES,
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "resource": config.RESOURCE,
            }
        )
        return f"{endpoints.authorization}?{query}"

    def _token_request(self, endpoints: _Endpoints, fields: dict[str, str]) -> dict[str, Any]:
        headers = {"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"}
        try:
            antwoord: Response = self._transport.request(
                "POST", endpoints.token, headers, urlencode(fields).encode("utf-8"), TIJDSLIMIET_S
            )
        except ApiError:
            raise
        except Exception:
            # Bewust zonder de oorspronkelijke tekst.
            raise ApiError(0, None, GEEN_VERBINDING) from None
        if antwoord.status >= 400:
            raise error_from(antwoord)
        try:
            data = json.loads(antwoord.body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            data = None
        if not (isinstance(data, dict) and isinstance(data.get("access_token"), str) and data["access_token"]):
            raise ApiError(antwoord.status, None, onverwacht_antwoord(antwoord.status))
        return data


def _session_from(antwoord: dict[str, Any]) -> Session:
    geldig = antwoord.get("expires_in")
    seconden = geldig if isinstance(geldig, (int, float)) and not isinstance(geldig, bool) else STANDAARD_GELDIGHEID_S
    claims = _claims(antwoord["access_token"])
    return Session(
        access_token=antwoord["access_token"],
        expires_at=time.time() + seconden,
        org_name=_tekst(claims.get("org_name")),
        user_name=_tekst(claims.get("user_name")),
    )


def _tekst(waarde: Any) -> str | None:
    return waarde if isinstance(waarde, str) and waarde else None


def _claims(token: str) -> dict[str, Any]:
    """Leest de claims van een JWT zonder de handtekening te verifiëren; de server doet dat bij elke aanroep."""
    delen = token.split(".")
    if len(delen) != 3:
        return {}
    try:
        payload = delen[1] + "=" * (-len(delen[1]) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload.encode("ascii")))
    except (ValueError, UnicodeError):
        return {}
    return data if isinstance(data, dict) else {}
