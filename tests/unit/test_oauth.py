# SPDX-License-Identifier: GPL-2.0-or-later
import base64
import json
import socket
import time
import urllib.request
from urllib.parse import parse_qs, urlsplit

import pytest
from fakes import FakeTransport, json_response

from motomo import config
from motomo.api.errors import ApiError
from motomo.auth.loopback import LoginCancelled
from motomo.auth.oauth import OAuthSession

AS = "https://api.example/api/auth"
PRM = {"resource": config.RESOURCE, "authorization_servers": [AS]}
META = {
    "issuer": AS,
    "authorization_endpoint": f"{AS}/oauth2/authorize",
    "token_endpoint": f"{AS}/oauth2/token",
    "registration_endpoint": f"{AS}/oauth2/register",
}


def jwt(**claims) -> str:
    def deel(data):
        return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")

    return f"{deel({'alg': 'RS256'})}.{deel(claims)}.handtekening"


def token_antwoord(access=None, refresh="refresh-1", **extra):
    access = access or jwt(user_name="Mila", org_name="Gemeente Utrecht")
    payload = {"access_token": access, "token_type": "Bearer", "expires_in": 3600, "refresh_token": refresh}
    payload.update(extra)
    return json_response(200, payload)


def discovery():
    return [json_response(200, PRM), json_response(200, META)]


class MemoryStore:
    def __init__(self, data=None):
        self.data = data

    def load(self):
        return dict(self.data) if self.data is not None else None

    def save(self, data):
        self.data = dict(data)

    def clear(self):
        self.data = None


class Browser:
    """Speelt de browser: leest de authorize-URL en roept de redirect zelf aan."""

    def __init__(self, code="abc", state=None, error=None):
        self.urls = []
        self.code = code
        self.state = state
        self.error = error

    def __call__(self, url):
        self.urls.append(url)
        q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        if self.error:
            doel = f"{q['redirect_uri']}?error={self.error}&state={q['state']}"
        else:
            doel = f"{q['redirect_uri']}?code={self.code}&state={self.state or q['state']}"
        urllib.request.urlopen(doel, timeout=5).read()


def form(body: bytes) -> dict:
    return {k: v[0] for k, v in parse_qs(body.decode()).items()}


def bezette_poort():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen()
    return s, s.getsockname()[1]


def test_eerste_login_doet_discovery_dcr_en_tokenuitwisseling():
    transport = FakeTransport(*discovery(), json_response(201, {"client_id": "cid-1"}), token_antwoord())
    store = MemoryStore()
    browser = Browser()
    sessie = OAuthSession(transport, store, browser).login()

    prm, meta, dcr, token = transport.calls
    assert (prm.method, prm.url) == ("GET", config.PRM_URL)
    assert (meta.method, meta.url) == ("GET", "https://api.example/.well-known/oauth-authorization-server/api/auth")
    assert (dcr.method, dcr.url) == ("POST", META["registration_endpoint"])

    poort = store.data["port"]
    redirect = f"http://127.0.0.1:{poort}/callback"
    assert json.loads(dcr.body) == {
        "client_name": "motomo QGIS-plugin",
        "redirect_uris": [redirect],
        "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        # De registratie mag ook schrijven, zodat een latere toestemming niet opnieuw hoeft te registreren; het
        # inloggen zelf vraagt alleen de leesscopes.
        "scope": "catalog:read data:read databases:credentials offline_access catalog:write",
    }

    [url] = browser.urls
    assert url.startswith(META["authorization_endpoint"] + "?")
    q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    assert q["response_type"] == "code"
    assert q["client_id"] == "cid-1"
    assert q["redirect_uri"] == redirect
    assert q["resource"] == "https://api.motomo.nl/"
    assert q["scope"] == "catalog:read data:read databases:credentials offline_access"
    assert q["code_challenge_method"] == "S256"
    assert q["state"] and q["code_challenge"]

    assert (token.method, token.url) == ("POST", META["token_endpoint"])
    assert token.headers["Content-Type"] == "application/x-www-form-urlencoded"
    velden = form(token.body)
    assert velden["grant_type"] == "authorization_code"
    assert velden["code"] == "abc"
    assert velden["client_id"] == "cid-1"
    assert velden["redirect_uri"] == redirect
    assert velden["resource"] == "https://api.motomo.nl/"
    assert len(velden["code_verifier"]) >= 43

    aanmelding = store.data.pop("aanmelding")
    assert isinstance(aanmelding, str) and len(aanmelding) >= 16  # elk inloggen een nieuw kenmerk
    assert store.data == {"client_id": "cid-1", "port": poort, "refresh_token": "refresh-1"}
    assert sessie.user_name == "Mila"
    assert sessie.org_name == "Gemeente Utrecht"
    assert sessie.expires_at > time.time() + 3000


def test_tweede_login_hergebruikt_registratie_en_poort():
    eerste = FakeTransport(*discovery(), json_response(201, {"client_id": "cid-1"}), token_antwoord())
    store = MemoryStore()
    OAuthSession(eerste, store, Browser()).login()
    poort = store.data["port"]

    tweede = FakeTransport(*discovery(), token_antwoord(refresh="refresh-2"))
    OAuthSession(tweede, store, Browser()).login()
    assert [c.method for c in tweede.calls] == ["GET", "GET", "POST"]
    assert all("register" not in c.url for c in tweede.calls)
    aanmelding = store.data.pop("aanmelding")
    assert isinstance(aanmelding, str) and len(aanmelding) >= 16  # elk inloggen een nieuw kenmerk
    assert store.data == {"client_id": "cid-1", "port": poort, "refresh_token": "refresh-2"}


def test_bezette_opgeslagen_poort_geeft_nieuwe_registratie_op_vrije_poort():
    slot, bezet = bezette_poort()
    try:
        store = MemoryStore({"client_id": "oud", "port": bezet})
        transport = FakeTransport(*discovery(), json_response(201, {"client_id": "cid-2"}), token_antwoord())
        OAuthSession(transport, store, Browser()).login()
        dcr = transport.calls[2]
        assert dcr.url == META["registration_endpoint"]
        nieuwe = store.data["port"]
        assert nieuwe != bezet
        assert json.loads(dcr.body)["redirect_uris"] == [f"http://127.0.0.1:{nieuwe}/callback"]
        assert store.data["client_id"] == "cid-2"
    finally:
        slot.close()


def test_geannuleerde_login_laat_geen_poort_open_en_bewaart_niets():
    transport = FakeTransport(*discovery(), json_response(201, {"client_id": "cid-1"}))
    store = MemoryStore()
    with pytest.raises(LoginCancelled):
        OAuthSession(transport, store, Browser(error="access_denied")).login()
    assert store.data is None
    assert len(transport.calls) == 3  # geen tokenuitwisseling


def test_cancelled_tijdens_het_wachten_stopt_de_login():
    transport = FakeTransport(*discovery(), json_response(201, {"client_id": "cid-1"}))
    begin = time.monotonic()
    with pytest.raises(LoginCancelled):
        OAuthSession(transport, MemoryStore(), lambda url: None).login(cancelled=lambda: True)
    assert time.monotonic() - begin < 2


def test_tokenfout_bij_uitwisseling_is_apierror_zonder_code_in_de_melding():
    fout = json_response(400, {"error": "invalid_grant", "error_description": "code ongeldig"})
    transport = FakeTransport(*discovery(), json_response(201, {"client_id": "c"}), fout)
    with pytest.raises(ApiError) as e:
        OAuthSession(transport, MemoryStore(), Browser(code="geheim-code")).login()
    assert e.value.code == "invalid_grant"
    assert "geheim-code" not in repr(e.value) + str(e.value)


def opgeslagen(**extra):
    return MemoryStore({"client_id": "cid-1", "port": 54321, "refresh_token": "refresh-1", **extra})


def test_refresh_wisselt_om_en_bewaart_geroteerd_refresh_token():
    store = opgeslagen()
    transport = FakeTransport(*discovery(), token_antwoord(access=jwt(user_name="Mila"), refresh="refresh-2"))
    sessie = OAuthSession(transport, store, Browser())
    assert sessie.refresh() is True
    velden = form(transport.calls[-1].body)
    assert velden["grant_type"] == "refresh_token"
    assert velden["refresh_token"] == "refresh-1"
    assert velden["client_id"] == "cid-1"
    assert velden["resource"] == "https://api.motomo.nl/"
    assert store.data["refresh_token"] == "refresh-2"
    assert sessie.access_token()
    assert sessie.session().user_name == "Mila"
    assert sessie.session().org_name is None


def test_refresh_zonder_nieuw_refresh_token_houdt_het_oude():
    store = opgeslagen()
    transport = FakeTransport(*discovery(), json_response(200, {"access_token": "a", "expires_in": 3600}))
    assert OAuthSession(transport, store, Browser()).refresh() is True
    assert store.data["refresh_token"] == "refresh-1"


def test_refresh_invalid_grant_wist_de_sessie_maar_niet_de_client():
    store = opgeslagen()
    melding = []
    transport = FakeTransport(*discovery(), json_response(400, {"error": "invalid_grant"}))
    sessie = OAuthSession(transport, store, Browser())
    sessie.on_logged_out = melding.append
    assert sessie.refresh() is False
    assert store.data == {"client_id": "cid-1", "port": 54321}
    assert sessie.session() is None
    assert sessie.access_token() is None
    assert len(melding) == 1 and "opnieuw" in melding[0]


def test_refresh_invalid_client_wist_sessie_refresh_token_en_registratie():
    """De registratie bestaat niet meer op de server: alles weg, zodat de volgende login opnieuw registreert."""
    store = opgeslagen()
    melding, wijzigingen = [], []
    transport = FakeTransport(*discovery(), token_antwoord(), json_response(401, {"error": "invalid_client"}))
    sessie = OAuthSession(transport, store, Browser())
    assert sessie.refresh() is True
    sessie.on_logged_out = melding.append
    sessie.on_session_changed = lambda: wijzigingen.append(sessie.session())
    assert sessie.refresh() is False
    assert store.data is None
    assert sessie.session() is None
    assert melding == ["Je sessie bij motomo is verlopen. Log opnieuw in."]
    assert wijzigingen == [None]


def test_login_met_dode_registratie_wist_alles_en_de_volgende_login_registreert_opnieuw():
    store = opgeslagen()
    transport = FakeTransport(*discovery(), json_response(401, {"error": "invalid_client"}))
    sessie = OAuthSession(transport, store, Browser())
    with pytest.raises(ApiError) as e:
        sessie.login()
    assert e.value.message == "Je sessie bij motomo is verlopen. Log opnieuw in."
    assert store.data is None
    assert sessie.session() is None

    opnieuw = FakeTransport(*discovery(), json_response(201, {"client_id": "cid-2"}), token_antwoord())
    OAuthSession(opnieuw, store, Browser()).login()
    assert any("register" in c.url for c in opnieuw.calls)
    assert store.data["client_id"] == "cid-2"


def test_refresh_gooit_nooit_bij_een_transportfout_en_laat_het_refresh_token_staan():
    store = opgeslagen()
    melding = []
    transport = FakeTransport(ConnectionError("Authorization: Bearer geheim"))
    sessie = OAuthSession(transport, store, Browser())
    sessie.on_logged_out = melding.append
    assert sessie.refresh() is False
    assert store.data["refresh_token"] == "refresh-1"
    assert melding == []


def test_refresh_gooit_nooit_bij_een_http_fout_of_kapot_antwoord():
    for antwoord in (
        json_response(503, {"message": "storing"}),
        json_response(200, ["geen", "object"]),
        json_response(200, {"geen": "token"}),
    ):
        store = opgeslagen()
        transport = FakeTransport(*discovery(), antwoord)
        assert OAuthSession(transport, store, Browser()).refresh() is False
        assert store.data["refresh_token"] == "refresh-1"


def test_refresh_zonder_opgeslagen_sessie_is_false():
    assert OAuthSession(FakeTransport(), MemoryStore(), Browser()).refresh() is False


def test_access_token_ververst_zelf_als_het_bijna_verlopen_is():
    store = opgeslagen()
    transport = FakeTransport(
        *discovery(), token_antwoord(access="eerste", expires_in=30), token_antwoord(access="tweede")
    )
    sessie = OAuthSession(transport, store, Browser())
    assert sessie.refresh() is True
    assert sessie.access_token() == "tweede"  # 30 s is binnen de marge, dus direct vernieuwd


def test_access_token_zonder_sessie_is_none():
    assert OAuthSession(FakeTransport(), MemoryStore(), Browser()).access_token() is None


def test_logout_wist_refresh_en_access_token():
    store = opgeslagen()
    transport = FakeTransport(*discovery(), token_antwoord(access="a"))
    sessie = OAuthSession(transport, store, Browser())
    sessie.refresh()
    sessie.logout()
    assert "refresh_token" not in store.data
    assert store.data["client_id"] == "cid-1"
    assert sessie.access_token() is None
    assert sessie.session() is None


def test_discovery_zonder_registration_endpoint_is_een_leesbare_fout():
    meta = {k: v for k, v in META.items() if k != "registration_endpoint"}
    transport = FakeTransport(json_response(200, PRM), json_response(200, meta))
    with pytest.raises(ApiError) as e:
        OAuthSession(transport, MemoryStore(), Browser()).login()
    assert "registratie" in e.value.message


def test_has_stored_session_kijkt_naar_het_refresh_token():
    assert OAuthSession(FakeTransport(), opgeslagen(), Browser()).has_stored_session() is True
    assert (
        OAuthSession(FakeTransport(), MemoryStore({"client_id": "c", "port": 1}), Browser()).has_stored_session()
        is False
    )
    assert OAuthSession(FakeTransport(), MemoryStore(), Browser()).has_stored_session() is False


def test_on_session_changed_bij_login_verversen_en_wissen():
    meldingen = []
    transport = FakeTransport(
        *discovery(), token_antwoord(), token_antwoord(), json_response(400, {"error": "invalid_grant"})
    )
    sessie = OAuthSession(transport, opgeslagen(), Browser())
    sessie.on_session_changed = lambda: meldingen.append(sessie.session())
    assert sessie.refresh() is True
    assert len(meldingen) == 1 and meldingen[0] is not None
    assert sessie.refresh() is True
    assert len(meldingen) == 2
    assert sessie.refresh() is False
    assert len(meldingen) == 3 and meldingen[2] is None


def test_on_session_changed_niet_bij_een_netwerkfout():
    meldingen = []
    sessie = OAuthSession(FakeTransport(ConnectionError("x")), opgeslagen(), Browser())
    sessie.on_session_changed = lambda: meldingen.append(1)
    assert sessie.refresh() is False
    assert meldingen == []


def test_dienst_zonder_schrijfscope_bij_registratie_valt_bij_inloggen_terug_op_alleen_lezen():
    weigering = json_response(
        400, {"error": "invalid_scope", "error_description": "cannot request scope catalog:write"}
    )
    transport = FakeTransport(*discovery(), weigering, json_response(201, {"client_id": "cid-1"}), token_antwoord())
    store = MemoryStore()
    OAuthSession(transport, store, Browser()).login()
    eerste, tweede = (json.loads(c.body)["scope"] for c in transport.calls[2:4])
    assert "catalog:write" in eerste.split()
    assert tweede == config.SCOPES
    assert store.data["client_id"] == "cid-1"


def test_login_bewaart_de_toegekende_scopes_en_die_van_de_registratie():
    dcr = json_response(201, {"client_id": "cid-1", "scope": "catalog:read catalog:write data:read"})
    transport = FakeTransport(*discovery(), dcr, token_antwoord(scope="catalog:read data:read"))
    store = MemoryStore()
    sessie = OAuthSession(transport, store, Browser()).login()
    assert store.data["scopes"] == ["catalog:read", "data:read"]
    assert store.data["client_scopes"] == ["catalog:read", "catalog:write", "data:read"]
    assert sessie.scopes == frozenset({"catalog:read", "data:read"})
