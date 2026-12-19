# SPDX-License-Identifier: GPL-2.0-or-later
"""Inloggen bij motomo: OAuth 2.1 met PKCE, loopback-redirect en dynamische clientregistratie.
Importeert bewust niets uit qgis; het refresh token gaat via een SessionStore naar QgsAuthManager (store.py).

Het inloggen vraagt alleen de leesscopes. Het recht om te schrijven (`config.SCHRIJFSCOPE`) vraagt `vraag_scope` pas
als een schrijfactie het nodig heeft (stapsgewijze toestemming, zie schrijfrecht.py)."""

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
from ..api.errors import ApiError, NotLoggedIn, error_from, onverwacht_antwoord
from ..api.transport import GEEN_VERBINDING, TIJDSLIMIET_S, Response, Transport
from .loopback import LoginCancelled, LoginTimedOut, LoopbackServer  # noqa: F401 - doorgegeven aan de UI
from .pkce import new_pkce

CLIENT_NAME = "motomo QGIS-plugin"
# Een token dat binnen deze marge verloopt, wordt vernieuwd vóór het gebruikt wordt.
MARGE_S = 60
STANDAARD_GELDIGHEID_S = 3600
SESSIE_VERLOPEN = "Je sessie bij motomo is verlopen. Log opnieuw in."
GEEN_REGISTRATIE = "Dit motomo-adres biedt geen registratie voor de plugin aan."
# Zo lang wacht de plugin op de browser (inloggen of toestemming).
WACHTTIJD_S = 300
# Tijdslimiet voor het intrekken van een token: best effort, het mag een schrijfactie niet lang ophouden.
INTREKKEN_S = 5


# Registratie als publieke client (RFC 7591): er is geen clientgeheim. Los van de aanroep gehouden, omdat
# scanners een tekst naast een veldnaam met "token" voor een vast wachtwoord aanzien.
AUTHMETHODE_VELD = "token_endpoint_auth_method"
PUBLIEKE_CLIENT = "none"
# Bij intrekken (RFC 7009): welk soort token het is. Zelfde reden voor de losse namen.
SOORTHINT_VELD = "token_type_hint"
SOORT_VERVERSING = "refresh_token"


class OpslagFout(Exception):
    """De sessie kon niet worden bewaard; de tekst is voor de gebruiker (store.py maakt de echte)."""


class ScopeNietToegestaan(LoginCancelled):
    """De dienst stuurde `invalid_scope` terug: deze registratie mag de gevraagde scope niet aanvragen."""


class AndereOrganisatie(Exception):
    """De toestemming kwam voor een andere organisatie dan die van de sessie; er is niets bewaard."""


class AndereGebruiker(Exception):
    """De toestemming kwam van een andere gebruiker dan die van de sessie, of het nieuwe token zegt niet wie of welke
    organisatie; er is niets bewaard."""


class IdentiteitOnbekend(Exception):
    """De huidige sessie zegt niet welke gebruiker en organisatie hij is; zonder die vergelijking geen toestemming."""


class SessieGewijzigd(Exception):
    """Tijdens de toestemming werd er uitgelogd of opnieuw ingelogd; de toestemming is afgebroken of niet bewaard."""


@dataclass(frozen=True)
class Session:
    # repr=False: een token hoort nooit in een log of foutmelding.
    access_token: str = field(repr=False)
    expires_at: float
    org_name: str | None
    user_name: str | None
    # Wat de dienst toekende (`scope` in het tokenantwoord), niet wat er gevraagd is. Leeg = onbekend: alleen lezen.
    scopes: frozenset[str] = frozenset()
    # De claim `org`: de organisatie waarvoor het token geldt. Alleen om twee sessies te vergelijken.
    org_id: str | None = None
    # De claim `sub`: het gebruikers-id (better-auth: user.id). Alleen om twee sessies te vergelijken.
    user_id: str | None = None


class SessionStore(Protocol):
    """Bewaart {client_id, port, refresh_token, scopes, client_scopes}; de uitvoering voor QgsAuthManager staat in
    store.py. `scopes` is wat de dienst aan het refresh token toekende, `client_scopes` wat de registratie mag vragen;
    beide lijsten ontbreken in een sessie van vóór 0.1.5 en tellen dan als onbekend."""

    def load(self) -> dict | None: ...

    def save(self, data: dict) -> None: ...

    def clear(self) -> None: ...


@dataclass
class _Vraag:
    """Een lopende of afgeronde toestemmingsvraag; wie tegelijk vraagt, wacht op deze en krijgt dezelfde uitkomst."""

    klaar: threading.Event = field(default_factory=threading.Event)
    # Gezet door uitloggen of inloggen: de browser-ronde stopt, en een uitkomst wordt niet meer bewaard.
    afbreken: threading.Event = field(default_factory=threading.Event)
    sessie: Session | None = None
    fout: BaseException | None = None


@dataclass(frozen=True)
class _Endpoints:
    authorization: str
    token: str
    registration: str | None
    revocation: str | None = None


class OAuthSession:
    """Sessie van de plugin. Is ook de TokenSource van de ApiClient; `refresh()` gooit nooit een uitzondering."""

    def __init__(self, transport: Transport, store: SessionStore, open_browser: Callable[[str], None]):
        self._transport = transport
        self._store = store
        self._open_browser = open_browser
        self._session: Session | None = None
        self._endpoints: _Endpoints | None = None
        self._lock = threading.RLock()
        # Hoogstens één toestemmingsvraag tegelijk (één browservenster), los van het slot hierboven: dat mag niet vast
        # blijven zitten terwijl de gebruiker in de browser is.
        self._vraag_lock = threading.Lock()
        self._lopende_vraag: _Vraag | None = None
        self._laatste_vraag: _Vraag | None = None
        self._vraag_stand = 0
        # Telt inloggen, uitloggen en het wissen van de sessie (niet het verversen): zo ziet een toestemming dat er
        # intussen een andere sessie kwam.
        self._sessie_stand = 0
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

    def heeft_scope(self, scope: str) -> bool:
        """Heeft de sessie deze scope gekregen? Uit het huidige token, anders uit de opslag. Geen netwerk."""
        huidig = self._session
        if huidig is not None:
            return scope in huidig.scopes
        return scope in (_bewaarde_scopes((self._store.load() or {}).get("scopes")) or frozenset())

    def toestemming_stand(self) -> int:
        """Telt de afgeronde toestemmingsvragen; zie `vraag_scope(sinds=...)`."""
        return self._vraag_stand

    def login(self, cancelled: Callable[[], bool] = lambda: False) -> Session:
        self._breek_vraag_af()
        endpoints = self._discover()
        data = self._store.load() or {}
        try:
            antwoord, nieuw = self._autoriseer(endpoints, data, config.SCOPES, cancelled, registreren=False)
        except ApiError as fout:
            if fout.code != "invalid_client":
                raise
            with self._lock:
                self._vergeet_alles()
            self._changed()
            raise ApiError(fout.status, fout.code, SESSIE_VERLOPEN) from None
        # Kenmerk van deze aanmelding, geen geheim: zo ziet een toestemming in een ander QGIS-proces op dezelfde
        # opslag dat hier intussen opnieuw is ingelogd, ook met dezelfde client_id.
        nieuw["aanmelding"] = secrets.token_urlsafe(16)
        sessie = _session_from(antwoord)
        with self._lock:
            self._store.save(nieuw)
            self._session = sessie
            self._sessie_stand += 1
        self._changed()
        return sessie

    def vraag_scope(
        self, scope: str, cancelled: Callable[[], bool] = lambda: False, sinds: int | None = None
    ) -> Session:
        """Vraagt de gebruiker in de browser om `scope` erbij (met de leesscopes), via dezelfde weg als het inloggen.
        Registreert eerst opnieuw als de bewaarde registratie de scope niet mag vragen of dat niet bekend is.

        Geeft de nieuwe sessie (met de scopes die de dienst toekende, misschien zonder `scope`). Bij annuleren,
        weigeren, verlopen of een fout volgt een uitzondering en blijven sessie en opslag zoals ze waren.

        Hoogstens één vraag tegelijk: wie vraagt terwijl er een loopt, wacht en krijgt dezelfde uitkomst. Met `sinds`
        (een eerdere `toestemming_stand()`) krijgt ook wie vraagt nadat een vraag van ná dat moment al klaar is die
        uitkomst, zonder nieuw browservenster: twee schrijfacties die tegelijk de scope misten, vragen één keer."""
        with self._vraag_lock:
            if self._lopende_vraag is not None:
                vraag, eigenaar = self._lopende_vraag, False
            elif sinds is not None and self._vraag_stand > sinds and self._laatste_vraag is not None:
                vraag, eigenaar = self._laatste_vraag, False
            else:
                vraag, eigenaar = _Vraag(), True
                self._lopende_vraag = vraag
        if not eigenaar:
            while not vraag.klaar.wait(0.05):
                if cancelled():
                    raise LoginCancelled()
            if vraag.fout is not None:
                raise vraag.fout
            gedeeld = vraag.sessie
            if gedeeld is None:
                raise LoginCancelled()
            return gedeeld
        try:
            vraag.sessie = self._vraag_scope(scope, cancelled, vraag.afbreken)
            return vraag.sessie
        except BaseException as fout:
            vraag.fout = fout
            raise
        finally:
            with self._vraag_lock:
                self._vraag_stand += 1
                self._laatste_vraag = vraag
                self._lopende_vraag = None
            vraag.klaar.set()

    def refresh(self) -> bool:
        """Ververst het access token. Gooit nooit: elke fout is False. `invalid_grant` wist de sessie en het refresh
        token; `invalid_client` (de registratie bestaat niet meer) wist ook de registratie."""
        try:
            with self._lock:
                return self._refresh()
        except Exception:
            return False

    def logout(self) -> None:
        self._breek_vraag_af()
        with self._lock:
            self._session = None
            self._sessie_stand += 1
            self._forget_refresh_token()
        self._changed()

    def _breek_vraag_af(self) -> None:
        """Een lopende toestemming stopt (de loopback gaat dicht) en wordt niet meer bewaard."""
        with self._vraag_lock:
            if self._lopende_vraag is not None:
                self._lopende_vraag.afbreken.set()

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
                    self._sessie_stand += 1
                    self._forget_refresh_token()
                if self.on_logged_out is not None:
                    self.on_logged_out(SESSIE_VERLOPEN)
                self._changed()
            return False
        # Verversen geeft nooit meer scopes dan het oorspronkelijke token; noemt het antwoord ze niet, dan gelden de
        # bewaarde (RFC 6749 §5.1: dan zijn ze gelijk aan wat er al was).
        toegekend = _scopes_uit_antwoord(antwoord.get("scope"))
        scopes = toegekend if toegekend is not None else _bewaarde_scopes(data.get("scopes"))
        sessie = _session_from(antwoord, scopes)
        nieuw = dict(data)
        nieuw_token = antwoord.get("refresh_token")
        if isinstance(nieuw_token, str) and nieuw_token and nieuw_token != refresh_token:
            nieuw["refresh_token"] = nieuw_token
        if scopes is not None:
            nieuw["scopes"] = sorted(scopes)
        if nieuw != data:
            self._store.save(nieuw)
        self._session = sessie
        self._changed()
        return True

    def _autoriseer(
        self, endpoints: _Endpoints, data: dict, scope: str, cancelled: Callable[[], bool], *, registreren: bool
    ) -> tuple[dict[str, Any], dict]:
        """Eén ronde in de browser: (opnieuw) registreren als dat moet, PKCE, state, wachten op de loopback en de code
        inwisselen. Geeft het tokenantwoord en wat er bewaard moet worden; bewaart zelf niets."""
        client_id = data.get("client_id") if not registreren else None
        if not (isinstance(client_id, str) and client_id):
            client_id = None
        client_scopes = _bewaarde_scopes(data.get("client_scopes")) if client_id is not None else None
        poort = data.get("port")
        server = None
        if isinstance(poort, int) and not isinstance(poort, bool) and poort > 0 and (client_id or registreren):
            try:
                server = LoopbackServer(poort)
            except OSError:
                server = None  # poort bezet: de registratie hoort bij die poort, dus opnieuw registreren
        if server is None:
            server = LoopbackServer(0)
            client_id = None
        try:
            if client_id is None:
                client_id, client_scopes = self._register(
                    endpoints, server.redirect_uri, alleen_met_schrijven=registreren
                )
            verifier, challenge = new_pkce()
            state = secrets.token_urlsafe(32)
            server.expect(state)
            self._open_browser(self._authorize_url(endpoints, client_id, server.redirect_uri, state, challenge, scope))
            try:
                code = server.wait(state, WACHTTIJD_S, cancelled)
            except LoginCancelled as fout:
                if fout.fout == "invalid_scope":
                    raise ScopeNietToegestaan(fout.fout) from None
                raise
        finally:
            server.close()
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
        nieuw: dict[str, Any] = {"client_id": client_id, "port": server.port}
        refresh_token = antwoord.get("refresh_token")
        if isinstance(refresh_token, str) and refresh_token:
            nieuw["refresh_token"] = refresh_token
        toegekend = _scopes_uit_antwoord(antwoord.get("scope"))
        if toegekend is not None:
            nieuw["scopes"] = sorted(toegekend)
        if client_scopes is not None:
            nieuw["client_scopes"] = sorted(client_scopes)
        return antwoord, nieuw

    def _vraag_scope(self, scope: str, cancelled: Callable[[], bool], afbreken: threading.Event) -> Session:
        with self._lock:
            data = self._store.load() or {}
            huidig = self._session
            stand = self._sessie_stand
        if huidig is None and not data.get("refresh_token"):
            raise NotLoggedIn()
        # Zonder gebruiker en organisatie van de huidige sessie valt niet na te gaan of de toestemming van dezelfde
        # komt; dan niet vragen (Schrijfrecht ververst eerst, dus `huidig` komt uit een vers token).
        if huidig is None or not (huidig.user_id and huidig.org_id):
            raise IdentiteitOnbekend()
        endpoints = self._discover()
        client_scopes = _bewaarde_scopes(data.get("client_scopes"))
        registreren = client_scopes is None or scope not in client_scopes
        gevraagd = " ".join(dict.fromkeys([*config.SCOPES.split(), scope]))
        try:
            antwoord, nieuw = self._autoriseer(
                endpoints, data, gevraagd, lambda: cancelled() or afbreken.is_set(), registreren=registreren
            )
        except ScopeNietToegestaan:
            # De registratie mag de scope toch niet vragen: de volgende keer opnieuw registreren. De leessessie blijft.
            with self._lock:
                actueel = self._store.load() or {}
                if actueel and actueel.get("client_id") == data.get("client_id") and self._sessie_stand == stand:
                    actueel["client_scopes"] = sorted((client_scopes or frozenset()) - {scope})
                    self._store.save(actueel)
            raise
        except LoginCancelled:
            if afbreken.is_set():
                raise SessieGewijzigd() from None
            raise
        sessie = _session_from(antwoord, _scopes_uit_antwoord(antwoord.get("scope")))

        def verwerp(fout: Exception) -> Exception:
            self._trek_in(endpoints, nieuw["client_id"], nieuw.get("refresh_token"))
            return fout

        if not (sessie.user_id and sessie.org_id):
            raise verwerp(AndereGebruiker())
        if sessie.org_id != huidig.org_id:
            raise verwerp(AndereOrganisatie())
        if sessie.user_id != huidig.user_id:
            raise verwerp(AndereGebruiker())
        with self._lock:
            actueel = self._store.load() or {}
            ongewijzigd = (
                not afbreken.is_set()
                and self._sessie_stand == stand
                and self._session is not None
                and actueel.get("client_id") == data.get("client_id")
                # een ander QGIS-proces op dezelfde opslag logde intussen opnieuw in (ontbreekt aan beide kanten in
                # een opslag van vóór deze versie: dan gelijk)
                and actueel.get("aanmelding") == data.get("aanmelding")
                # zonder offline_access is er nooit een refresh token; dat is geen wijziging
                and bool(actueel.get("refresh_token")) == bool(data.get("refresh_token"))
            )
            if ongewijzigd:
                if "aanmelding" in data:
                    nieuw["aanmelding"] = data["aanmelding"]
                self._store.save(nieuw)  # eerst bewaren: lukt dat niet, dan blijft de oude sessie staan
                self._session = sessie
                self._sessie_stand += 1
        if not ongewijzigd:
            raise verwerp(SessieGewijzigd())
        self._changed()
        # Het oude refresh token is nu overbodig. Alleen bij een andere registratie: bij dezelfde client wist
        # better-auth bij een al ingetrokken token alle tokens van de gebruiker bij die client, ook de nieuwe.
        if actueel.get("client_id") != nieuw["client_id"]:
            self._trek_in(endpoints, actueel.get("client_id"), actueel.get("refresh_token"))
        return sessie

    def _trek_in(self, endpoints: _Endpoints, client_id: Any, refresh_token: Any) -> None:
        """Trekt een refresh token in bij de dienst (RFC 7009), als die dat aanbiedt. Best effort: een fout of een
        trage dienst verandert niets aan de uitkomst (korte tijdslimiet, in de werkthread van de taak)."""
        if endpoints.revocation is None or not (isinstance(client_id, str) and isinstance(refresh_token, str)):
            return
        velden = {"token": refresh_token, "client_id": client_id}
        velden[SOORTHINT_VELD] = SOORT_VERVERSING
        headers = {"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"}
        with contextlib.suppress(Exception):
            self._transport.request(
                "POST", endpoints.revocation, headers, urlencode(velden).encode("utf-8"), INTREKKEN_S
            )

    def _changed(self) -> None:
        if self.on_session_changed is not None:
            # een luisteraar mag een login of verversing nooit laten mislukken
            with contextlib.suppress(Exception):
                self.on_session_changed()

    def _vergeet_alles(self) -> None:
        """Sessie, refresh token, client_id en poort weg: de volgende login registreert opnieuw."""
        self._session = None
        self._sessie_stand += 1
        self._store.clear()

    def _forget_refresh_token(self) -> None:
        """Refresh token en de scopes die erbij hoorden weg; registratie en poort blijven."""
        data = self._store.load() or {}
        data.pop("refresh_token", None)
        data.pop("scopes", None)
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
        autorisatie, token, registratie, intrekken = (
            meta.get("authorization_endpoint"),
            meta.get("token_endpoint"),
            meta.get("registration_endpoint"),
            meta.get("revocation_endpoint"),
        )
        if not (isinstance(autorisatie, str) and isinstance(token, str)):
            raise ApiError(0, None, onverwacht_antwoord(200))
        # Een refresh token gaat alleen naar dezelfde dienst als het token-endpoint, nooit naar een andere host.
        if not (isinstance(intrekken, str) and _zelfde_dienst(intrekken, token)):
            intrekken = None
        self._endpoints = _Endpoints(
            autorisatie, token, registratie if isinstance(registratie, str) else None, intrekken
        )
        return self._endpoints

    def _register(
        self, endpoints: _Endpoints, redirect_uri: str, *, alleen_met_schrijven: bool
    ) -> tuple[str, frozenset[str] | None]:
        """Registreert de plugin met de lees- en schrijfscopes. Weigert de dienst de schrijfscope (`invalid_scope`, een
        dienst van vóór catalog:write), dan bij een gewone login opnieuw met alleen de leesscopes; bij een vraag om te
        schrijven heeft dat geen zin en blijft het een fout. Geeft client_id en de scopes uit het antwoord (of None)."""
        if endpoints.registration is None:
            raise ApiError(0, None, GEEN_REGISTRATIE)
        pogingen = [config.REGISTRATIE_SCOPES] if alleen_met_schrijven else [config.REGISTRATIE_SCOPES, config.SCOPES]
        for i, scopes in enumerate(pogingen):
            body = {
                "client_name": CLIENT_NAME,
                "redirect_uris": [redirect_uri],
                AUTHMETHODE_VELD: PUBLIEKE_CLIENT,
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "scope": scopes,
            }
            try:
                _, antwoord = ApiClient(self._transport, None).post_json(endpoints.registration, body, auth=False)
            except ApiError as fout:
                if fout.code == "invalid_scope" and i + 1 < len(pogingen):
                    continue
                raise
            client_id = antwoord.get("client_id") if isinstance(antwoord, dict) else None
            if not (isinstance(client_id, str) and client_id):
                raise ApiError(0, None, onverwacht_antwoord(201))
            return client_id, _scopes_uit_antwoord(antwoord.get("scope"))
        raise ApiError(0, None, onverwacht_antwoord(400))  # niet bereikbaar: de laatste poging gooit zelf

    @staticmethod
    def _authorize_url(
        endpoints: _Endpoints, client_id: str, redirect_uri: str, state: str, challenge: str, scope: str
    ) -> str:
        query = urlencode(
            {
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "scope": scope,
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


def _session_from(antwoord: dict[str, Any], scopes: frozenset[str] | None = None) -> Session:
    """`scopes` wint; zonder komen ze uit `scope` in het antwoord, en ontbreekt dat ook, dan zijn ze onbekend (leeg)."""
    geldig = antwoord.get("expires_in")
    seconden = geldig if isinstance(geldig, (int, float)) and not isinstance(geldig, bool) else STANDAARD_GELDIGHEID_S
    claims = _claims(antwoord["access_token"])
    if scopes is None:
        scopes = _scopes_uit_antwoord(antwoord.get("scope"))
    return Session(
        access_token=antwoord["access_token"],
        expires_at=time.time() + seconden,
        org_name=_tekst(claims.get("org_name")),
        user_name=_tekst(claims.get("user_name")),
        scopes=scopes or frozenset(),
        org_id=_tekst(claims.get("org")),
        user_id=_tekst(claims.get("sub")),
    )


def _zelfde_dienst(url: str, ander: str) -> bool:
    a, b = urlsplit(url), urlsplit(ander)
    return (a.scheme, a.netloc) == (b.scheme, b.netloc)


def _scopes_uit_antwoord(waarde: Any) -> frozenset[str] | None:
    """`scope` uit een antwoord van de dienst: een tekst met spaties (RFC 6749 §3.3). None als het er niet staat."""
    if not isinstance(waarde, str):
        return None
    return frozenset(waarde.split())


def _bewaarde_scopes(waarde: Any) -> frozenset[str] | None:
    """Een lijst scopes uit de opslag. None (onbekend) als hij ontbreekt of iets anders dan een lijst teksten is."""
    if not (isinstance(waarde, list) and all(isinstance(s, str) for s in waarde)):
        return None
    return frozenset(waarde)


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
