# SPDX-License-Identifier: GPL-2.0-or-later
"""Stapsgewijze toestemming voor `catalog:write`, tegen een nagebootste dienst (nepdienst.py)."""

from __future__ import annotations

import threading
import time

import pytest
from nepdienst import LEES_URL, LEESSCOPES, SCHRIJF_URL, ZONDER_SCOPES_URL, NepDienst, claims

from motomo import config
from motomo.api.client import ApiClient
from motomo.api.errors import ApiError, NotLoggedIn
from motomo.auth import oauth
from motomo.auth.oauth import OAuthSession
from motomo.auth.schrijfrecht import NietUitgevoerd, Schrijfrecht, ToestemmingNodig, mist_scope

SCHRIJF = "catalog:write"


@pytest.fixture(autouse=True)
def nep_host(monkeypatch):
    """Discovery wijst naar de nagebootste dienst onder .example, niet naar motomo."""
    import nepdienst

    monkeypatch.setattr(config, "PRM_URL", nepdienst.PRM_URL)


class MemoryStore:
    def __init__(self, data=None):
        self.data = data
        self.saves = 0

    def load(self):
        return dict(self.data) if self.data is not None else None

    def save(self, data):
        self.saves += 1
        self.data = dict(data)

    def clear(self):
        self.data = None


def bestaande_installatie(dienst: NepDienst, **extra):
    """Een sessie zoals versie 0.1.4 hem bewaarde: client_id, poort en refresh token, geen scopes."""
    cid = dienst.registreer_bestaand()
    rt = dienst.geef_refresh_token(cid)
    return MemoryStore({"client_id": cid, "port": dienst.poorten[cid], "refresh_token": rt, **extra})


def opzet(dienst=None, store=None):
    dienst = dienst or NepDienst()
    store = store if store is not None else bestaande_installatie(dienst)
    sessie = OAuthSession(dienst, store, dienst)
    client = ApiClient(dienst, sessie)
    return dienst, store, sessie, client, Schrijfrecht(sessie)


def schrijf(client):
    return lambda: client.post_json(SCHRIJF_URL, {"name": "Nieuw"})[1]


def volledig(recht, aanroep, cancelled=lambda: False):
    """Wat de UI doet: proberen; mist de scope, dan (na Doorgaan) met toestemming."""
    try:
        return recht.probeer(aanroep)
    except ToestemmingNodig as nodig:
        return recht.met_toestemming(aanroep, cancelled, stand=nodig.stand)


# -- bewaarde scopes ------------------------------------------------------------------------------------------


def test_oude_sessie_zonder_scopes_telt_als_alleen_lezen_zonder_netwerk():
    dienst, store, sessie, _, _ = opzet()
    assert sessie.has_stored_session() is True
    assert sessie.heeft_scope(SCHRIJF) is False
    assert sessie.heeft_scope("catalog:read") is False  # onbekend telt niet als toegekend
    assert dienst.browser_urls == []


def test_oude_sessie_blijft_lezen_zonder_opnieuw_in_te_loggen():
    dienst, store, sessie, client, _ = opzet()
    assert client.get_json(LEES_URL) == []
    assert dienst.browser_urls == []
    assert dienst.registraties == 0
    # het verversen bewaart wat de dienst toekende, niet wat er gevraagd is
    assert sorted(store.data["scopes"]) == sorted(LEESSCOPES.split())
    assert sessie.session().scopes == frozenset(LEESSCOPES.split())


def test_sessie_met_onleesbare_scopes_telt_als_alleen_lezen():
    dienst = NepDienst()
    store = bestaande_installatie(dienst, scopes="catalog:write", client_scopes={"x": 1})
    sessie = OAuthSession(dienst, store, dienst)
    assert sessie.heeft_scope(SCHRIJF) is False


def test_verversen_zonder_scope_in_het_antwoord_houdt_de_bewaarde_scopes():
    import nepdienst
    from fakes import FakeTransport, json_response

    antwoorden = [
        json_response(200, {"resource": config.RESOURCE, "authorization_servers": [nepdienst.AS]}),
        json_response(200, {"authorization_endpoint": nepdienst.AUTHORIZE, "token_endpoint": nepdienst.TOKEN}),
        json_response(200, {"access_token": nepdienst.jwt(org="org-1"), "expires_in": 3600}),
    ]
    store = MemoryStore({"client_id": "cid", "port": 0, "refresh_token": "rt", "scopes": ["catalog:read", SCHRIJF]})
    sessie = OAuthSession(FakeTransport(*antwoorden), store, lambda url: None)
    assert sessie.refresh() is True
    assert sessie.session().scopes == frozenset({"catalog:read", SCHRIJF})
    assert sorted(store.data["scopes"]) == ["catalog:read", SCHRIJF]


def test_login_registreert_met_schrijfscope_maar_vraagt_alleen_leesscopes():
    dienst = NepDienst()
    store = MemoryStore()
    sessie = OAuthSession(dienst, store, dienst)
    sessie.login()
    [url] = dienst.browser_urls
    assert "catalog%3Awrite" not in url and "catalog:write" not in url
    [client] = dienst.clients.values()
    assert SCHRIJF in client["scopes"]
    assert SCHRIJF in store.data["client_scopes"]
    assert sessie.heeft_scope(SCHRIJF) is False
    assert sessie.heeft_scope("data:read") is True


# -- de ingang voor schrijfacties -----------------------------------------------------------------------------


def test_schrijfaanroep_met_scope_gaat_direct_door():
    dienst = NepDienst()
    sessie = OAuthSession(dienst, MemoryStore(), dienst)
    sessie.login()
    Schrijfrecht(sessie).met_toestemming(lambda: None)  # nu heeft de sessie de scope
    urls = len(dienst.browser_urls)
    client = ApiClient(dienst, sessie)
    assert Schrijfrecht(sessie).probeer(schrijf(client)) == {"id": "project-1"}
    assert len(dienst.browser_urls) == urls
    assert dienst.schrijfaanroepen == 1


def test_zonder_scope_eerst_toestemming_dan_precies_een_herhaling():
    dienst, store, sessie, client, recht = opzet()
    aanroepen = []

    def aanroep():
        aanroepen.append(1)
        return schrijf(client)()

    with pytest.raises(ToestemmingNodig) as nodig:
        recht.probeer(aanroep)
    assert nodig.value.na_weigering is False
    assert aanroepen == []  # de bewaarde scopes zeiden al genoeg: geen schrijfpoging zonder toestemming
    assert recht.met_toestemming(aanroep) == {"id": "project-1"}
    assert len(aanroepen) == 1
    assert dienst.schrijfaanroepen == 1
    assert len(dienst.browser_urls) == 1
    assert SCHRIJF in store.data["scopes"]
    assert sessie.heeft_scope(SCHRIJF) is True


def test_toestemming_vraagt_de_leesscopes_mee():
    dienst, _, _, client, recht = opzet()
    volledig(recht, schrijf(client))
    [url] = dienst.browser_urls
    from urllib.parse import parse_qs, urlsplit

    q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    assert set(q["scope"].split()) == set(LEESSCOPES.split()) | {SCHRIJF}
    assert q["code_challenge_method"] == "S256" and q["state"] and q["code_challenge"]
    assert q["redirect_uri"].startswith("http://127.0.0.1:") and q["redirect_uri"].endswith("/callback")
    assert q["resource"] == config.RESOURCE


def test_oude_registratie_zonder_schrijfscope_registreert_opnieuw_en_bewaart_de_nieuwe():
    dienst, store, sessie, client, recht = opzet()
    oude_client = store.data["client_id"]
    volledig(recht, schrijf(client))
    assert dienst.registraties == 1
    assert store.data["client_id"] != oude_client
    assert SCHRIJF in dienst.clients[store.data["client_id"]]["scopes"]
    assert SCHRIJF in store.data["client_scopes"]
    assert len(dienst.browser_urls) == 1  # geen eerste poging met de oude client die op invalid_scope stuit


def test_registratie_met_schrijfscope_wordt_hergebruikt():
    dienst = NepDienst()
    sessie = OAuthSession(dienst, MemoryStore(), dienst)
    sessie.login()
    assert dienst.registraties == 1
    Schrijfrecht(sessie).met_toestemming(lambda: "klaar")
    assert dienst.registraties == 1


def test_weigeren_laat_de_leessessie_heel():
    dienst, store, sessie, client, recht = opzet()
    assert client.get_json(LEES_URL) == []
    voor = dict(store.data)
    token_voor = sessie.access_token()
    dienst.keuze = "weigeren"
    with pytest.raises(NietUitgevoerd) as fout:
        volledig(recht, schrijf(client))
    assert "niet" in str(fout.value).lower()
    assert store.data == voor
    assert sessie.access_token() == token_voor
    assert client.get_json(LEES_URL) == []
    assert dienst.schrijfaanroepen == 0
    assert len(dienst.browser_urls) == 1


def test_annuleren_tijdens_het_wachten_laat_de_leessessie_heel():
    dienst, store, sessie, client, recht = opzet()
    sessie.refresh()
    voor = dict(store.data)
    dienst.keuze = "niets"
    gestart = time.monotonic()
    with pytest.raises(NietUitgevoerd):
        volledig(recht, schrijf(client), cancelled=lambda: time.monotonic() - gestart > 0.3)
    assert store.data == voor
    assert sessie.session() is not None
    assert client.get_json(LEES_URL) == []


def test_verlopen_toestemming_laat_de_leessessie_heel(monkeypatch):
    monkeypatch.setattr(oauth, "WACHTTIJD_S", 0.3)
    dienst, store, sessie, client, recht = opzet()
    sessie.refresh()
    voor = dict(store.data)
    dienst.keuze = "niets"
    with pytest.raises(NietUitgevoerd) as fout:
        volledig(recht, schrijf(client))
    assert "te lang" in str(fout.value)
    assert store.data == voor
    assert client.get_json(LEES_URL) == []


def test_minder_scopes_toegekend_dan_gevraagd_wordt_verwerkt_zoals_het_is_en_schrijft_niet():
    dienst, store, sessie, client, recht = opzet()
    dienst.keuze = LEESSCOPES.split()  # de gebruiker vinkt catalog:write uit
    with pytest.raises(NietUitgevoerd):
        volledig(recht, schrijf(client))
    assert dienst.schrijfaanroepen == 0
    assert sessie.heeft_scope(SCHRIJF) is False
    assert sorted(store.data["scopes"]) == sorted(LEESSCOPES.split())
    assert client.get_json(LEES_URL) == []


def test_andere_organisatie_gekozen_schrijft_niet_en_houdt_de_oude_sessie():
    dienst, store, sessie, client, recht = opzet()
    sessie.refresh()
    voor = dict(store.data)
    org_voor = sessie.session().org_id
    dienst.org = "org-2"
    with pytest.raises(NietUitgevoerd) as fout:
        volledig(recht, schrijf(client))
    assert "organisatie" in str(fout.value)
    assert dienst.schrijfaanroepen == 0
    assert store.data == voor
    assert sessie.session().org_id == org_voor
    assert len(dienst.ingetrokken) == 1  # het verworpen nieuwe token
    assert dienst.ingetrokken[0][1] != voor["refresh_token"]


def test_403_insufficient_scope_ondanks_bewaarde_scope_geeft_een_vraag_en_geen_lus():
    dienst = NepDienst()
    sessie = OAuthSession(dienst, MemoryStore(), dienst)
    sessie.login()
    recht = Schrijfrecht(sessie)
    recht.met_toestemming(lambda: None)
    client = ApiClient(dienst, sessie)
    dienst.weiger_schrijven = True
    urls = len(dienst.browser_urls)
    with pytest.raises(ToestemmingNodig) as nodig:
        recht.probeer(schrijf(client))
    assert nodig.value.na_weigering is True
    with pytest.raises(NietUitgevoerd):
        recht.met_toestemming(schrijf(client))
    assert len(dienst.browser_urls) == urls + 1  # precies één toestemmingsvraag voor deze schrijfactie
    assert client.get_json(LEES_URL) == []


def test_403_zonder_insufficient_scope_is_een_gewone_fout_zonder_vraag():
    dienst, _, sessie, client, recht = opzet()
    sessie.login()
    Schrijfrecht(sessie).met_toestemming(lambda: None)
    urls = len(dienst.browser_urls)
    with pytest.raises(ApiError) as fout:
        recht.probeer(lambda: client.get_json(ZONDER_SCOPES_URL))
    assert not isinstance(fout.value, (ToestemmingNodig, NietUitgevoerd))
    assert fout.value.status == 403
    assert len(dienst.browser_urls) == urls


def test_invalid_scope_bij_een_hergebruikte_registratie_registreert_de_volgende_keer_opnieuw():
    dienst = NepDienst()
    cid = dienst.registreer_bestaand()
    rt = dienst.geef_refresh_token(cid)
    # De sessie dacht dat de registratie de scope had (bijvoorbeeld door een andere versie bewaard).
    store = MemoryStore(
        {"client_id": cid, "port": dienst.poorten[cid], "refresh_token": rt, "client_scopes": [SCHRIJF]}
    )
    sessie = OAuthSession(dienst, store, dienst)
    recht = Schrijfrecht(sessie)
    client = ApiClient(dienst, sessie)
    with pytest.raises(NietUitgevoerd):
        volledig(recht, schrijf(client))
    assert len(dienst.browser_urls) == 1
    assert dienst.registraties == 0
    assert store.data["client_id"] == cid and store.data["refresh_token"] != rt  # alleen het verversen roteerde hem
    assert client.get_json(LEES_URL) == []  # leessessie intact
    assert SCHRIJF not in store.data.get("client_scopes", [])
    # de volgende schrijfactie registreert opnieuw en slaagt
    assert volledig(recht, schrijf(client)) == {"id": "project-1"}
    assert dienst.registraties == 1
    assert len(dienst.browser_urls) == 2


def test_verversen_behoudt_de_schrijfscope():
    dienst, store, sessie, client, recht = opzet()
    volledig(recht, schrijf(client))
    sessie._session = None  # het access token is weg (QGIS herstart): verversen met het bewaarde refresh token
    assert sessie.refresh() is True
    assert sessie.heeft_scope(SCHRIJF) is True
    assert SCHRIJF in store.data["scopes"]
    assert recht.probeer(schrijf(client)) == {"id": "project-1"}
    assert len(dienst.browser_urls) == 1


def test_twee_schrijfacties_tegelijk_openen_een_browservenster():
    dienst, store, sessie, client, recht = opzet()
    dienst.browser_vertraging_s = 0.3
    uitkomsten = []

    def actie():
        try:
            uitkomsten.append(volledig(recht, schrijf(client)))
        except Exception as fout:  # noqa: BLE001 - de test toont wat er misging
            uitkomsten.append(fout)

    draden = [threading.Thread(target=actie) for _ in range(2)]
    for d in draden:
        d.start()
    for d in draden:
        d.join(10)
    assert uitkomsten == [{"id": "project-1"}, {"id": "project-1"}]
    assert len(dienst.browser_urls) == 1
    assert dienst.registraties == 1
    assert dienst.schrijfaanroepen == 2


def test_twee_schrijfacties_tegelijk_en_weigeren_geeft_beide_niet_uitgevoerd_met_een_venster():
    dienst, store, sessie, client, recht = opzet()
    dienst.browser_vertraging_s = 0.3
    dienst.keuze = "weigeren"
    uitkomsten = []

    def actie():
        try:
            uitkomsten.append(volledig(recht, schrijf(client)))
        except NietUitgevoerd as fout:
            uitkomsten.append(type(fout))

    draden = [threading.Thread(target=actie) for _ in range(2)]
    for d in draden:
        d.start()
    for d in draden:
        d.join(10)
    assert uitkomsten == [NietUitgevoerd, NietUitgevoerd]
    assert len(dienst.browser_urls) == 1


def test_niet_ingelogd_is_geen_toestemmingsvraag():
    dienst = NepDienst()
    sessie = OAuthSession(dienst, MemoryStore(), dienst)
    with pytest.raises(NotLoggedIn):
        Schrijfrecht(sessie).probeer(lambda: None)
    with pytest.raises(NotLoggedIn):
        Schrijfrecht(sessie).met_toestemming(lambda: None)
    assert dienst.browser_urls == []


def test_geen_token_of_code_in_een_melding():
    dienst, store, sessie, client, recht = opzet()
    dienst.keuze = "weigeren"
    with pytest.raises(NietUitgevoerd) as fout:
        volledig(recht, schrijf(client))
    tekst = str(fout.value) + repr(fout.value)
    sessie.refresh()
    for geheim in (store.data["refresh_token"], sessie.session().access_token, store.data["client_id"]):
        assert geheim not in tekst
    assert sessie.session().access_token not in repr(sessie.session())


def test_mist_scope_herkent_de_drie_vormen():
    assert mist_scope(ApiError(403, None, "insufficient_scope: catalog:write"))
    assert mist_scope(ApiError(403, "insufficient_scope", "Forbidden"))
    assert not mist_scope(ApiError(403, None, "bearer niet toegestaan op deze route"))
    assert not mist_scope(ApiError(401, "insufficient_scope", "x"))
    assert not mist_scope(ValueError("insufficient_scope"))


def test_het_access_token_draagt_de_gekozen_organisatie():
    dienst, _, sessie, _, _ = opzet()
    sessie.refresh()
    assert sessie.session().org_id == claims(sessie.session().access_token)["org"]


def test_dienst_die_de_schrijfscope_bij_registratie_weigert_geeft_niet_uitgevoerd(monkeypatch):
    import nepdienst

    monkeypatch.setattr(nepdienst, "DCR_SCOPES", set(LEESSCOPES.split()))
    dienst, store, sessie, client, recht = opzet()
    sessie.refresh()
    voor = dict(store.data)
    with pytest.raises(NietUitgevoerd) as fout:
        volledig(recht, schrijf(client))
    assert "mislukt" in str(fout.value)
    assert "cannot" not in str(fout.value) and "scope" not in str(fout.value)  # geen ruwe servertekst
    assert store.data == voor
    assert dienst.browser_urls == []


# -- herstelronde 1 -------------------------------------------------------------------------------------------


def nieuwe_installatie(dienst=None):
    dienst = dienst or NepDienst()
    store = MemoryStore()
    sessie = OAuthSession(dienst, store, dienst)
    sessie.login()
    return dienst, store, sessie, ApiClient(dienst, sessie), Schrijfrecht(sessie)


def test_uitloggen_tijdens_de_toestemming_breekt_hem_af_en_logt_niet_weer_in():
    dienst, store, sessie, client, recht = opzet()
    sessie.refresh()
    dienst.keuze = "niets"  # de gebruiker staat nog bij het toestemmingsscherm
    threading.Timer(0.3, sessie.logout).start()
    gestart = time.monotonic()
    with pytest.raises(NietUitgevoerd) as fout:
        volledig(recht, schrijf(client))
    assert time.monotonic() - gestart < 5  # de poort ging dicht: niet tot de time-out van vijf minuten
    assert "uit" in str(fout.value) and "niets gewijzigd" in str(fout.value)
    assert sessie.session() is None
    assert "refresh_token" not in (store.data or {})
    assert sessie.heeft_scope(SCHRIJF) is False
    assert dienst.schrijfaanroepen == 0


def test_uitloggen_terwijl_de_browser_al_toestemming_gaf_logt_niet_weer_in():
    dienst, store, sessie, client, recht = opzet()
    sessie.refresh()
    dienst.bij_code = sessie.logout  # uitloggen vlak voordat de code wordt ingewisseld
    with pytest.raises(NietUitgevoerd):
        volledig(recht, schrijf(client))
    assert sessie.session() is None
    assert "refresh_token" not in (store.data or {})
    assert dienst.schrijfaanroepen == 0
    assert len(dienst.ingetrokken) == 1  # het zojuist gekregen token


def test_inloggen_tijdens_de_toestemming_wint_en_de_toestemming_schrijft_niet():
    dienst, store, sessie, client, recht = opzet()
    sessie.refresh()
    ingelogd = []
    dienst.tijdens_browser = lambda url: ingelogd.append(sessie.login())  # "Wisselen": opnieuw inloggen
    with pytest.raises(NietUitgevoerd):
        volledig(recht, schrijf(client))
    einde = time.monotonic() + 10
    while not ingelogd and time.monotonic() < einde:
        time.sleep(0.05)
    assert ingelogd and sessie.session() is ingelogd[0]
    assert sessie.heeft_scope(SCHRIJF) is False
    assert dienst.schrijfaanroepen == 0
    assert client.get_json(LEES_URL) == []


def test_een_andere_opslag_bij_het_inwisselen_wordt_niet_overschreven():
    dienst, store, sessie, client, recht = opzet()
    sessie.refresh()
    anders = {"client_id": "cid-ander", "port": 1, "refresh_token": "rt-ander"}
    dienst.bij_code = lambda: store.save(anders)  # een andere login bewaarde intussen
    with pytest.raises(NietUitgevoerd):
        volledig(recht, schrijf(client))
    assert store.data == anders
    assert dienst.schrijfaanroepen == 0
    assert len(dienst.ingetrokken) == 1


def test_andere_gebruiker_in_dezelfde_organisatie_schrijft_niet_en_houdt_de_sessie():
    dienst, store, sessie, client, recht = opzet()
    sessie.refresh()
    voor = dict(store.data)
    assert sessie.session().user_id == "user-1"
    dienst.gebruiker = "user-2"  # in de browser is iemand anders ingelogd
    with pytest.raises(NietUitgevoerd) as fout:
        volledig(recht, schrijf(client))
    assert "iemand anders" in str(fout.value)
    assert store.data == voor
    assert sessie.session().user_id == "user-1"
    assert dienst.schrijfaanroepen == 0
    assert len(dienst.ingetrokken) == 1


@pytest.mark.parametrize("claim", ["sub", "org"])
def test_huidige_sessie_zonder_gebruiker_of_organisatie_vraagt_geen_toestemming(claim):
    dienst, store, sessie, client, recht = opzet()
    dienst.weglaten = {claim}
    sessie.refresh()
    with pytest.raises(NietUitgevoerd) as fout:
        volledig(recht, schrijf(client))
    assert "opnieuw in" in str(fout.value)
    assert dienst.browser_urls == []
    assert client.get_json(LEES_URL) == []


@pytest.mark.parametrize("claim", ["sub", "org"])
def test_nieuw_token_zonder_gebruiker_of_organisatie_wordt_niet_gebruikt(claim):
    dienst, store, sessie, client, recht = opzet()
    sessie.refresh()
    voor = dict(store.data)
    dienst.tijdens_browser = lambda url: dienst.weglaten.add(claim)
    with pytest.raises(NietUitgevoerd):
        volledig(recht, schrijf(client))
    assert store.data == voor
    assert dienst.schrijfaanroepen == 0
    assert len(dienst.ingetrokken) == 1


def test_na_een_wissel_wordt_het_oude_refresh_token_ingetrokken():
    dienst, store, sessie, client, recht = opzet()
    sessie.refresh()
    oud = (store.data["client_id"], store.data["refresh_token"])
    assert volledig(recht, schrijf(client)) == {"id": "project-1"}
    assert dienst.ingetrokken == [oud]
    assert store.data["client_id"] != oud[0]


def test_bij_dezelfde_registratie_blijft_het_oude_refresh_token_staan():
    # Intrekken van een token dat de dienst al als ingetrokken ziet, wist bij better-auth alle tokens van die
    # gebruiker bij die client (invalidateRefreshFamily); met dezelfde client dus ook de nieuwe sessie.
    dienst, store, sessie, client, recht = nieuwe_installatie()
    assert volledig(recht, schrijf(client)) == {"id": "project-1"}
    assert dienst.ingetrokken == []


@pytest.mark.parametrize("faalt", ["500", "verbinding"])
def test_mislukt_intrekken_breekt_niets(faalt):
    dienst, store, sessie, client, recht = opzet()
    dienst.intrekken_faalt = faalt
    assert volledig(recht, schrijf(client)) == {"id": "project-1"}
    assert sessie.heeft_scope(SCHRIJF) is True


def test_zonder_revocation_endpoint_wordt_niets_ingetrokken():
    dienst = NepDienst()
    dienst.revocation_endpoint = None
    dienst, store, sessie, client, recht = opzet(dienst)
    assert volledig(recht, schrijf(client)) == {"id": "project-1"}
    assert not [u for _, u in dienst.aanroepen if "revoke" in u]


def test_revocation_endpoint_op_een_andere_host_wordt_niet_gebruikt():
    dienst = NepDienst()
    dienst.revocation_endpoint = "https://elders.example/revoke"
    dienst, store, sessie, client, recht = opzet(dienst)
    assert volledig(recht, schrijf(client)) == {"id": "project-1"}
    assert not [u for _, u in dienst.aanroepen if "elders" in u]


def test_een_foutcallback_zonder_state_verandert_niets():
    import urllib.request
    from urllib.parse import parse_qs, urlsplit

    dienst, store, sessie, client, recht = nieuwe_installatie()

    def aanval(url):
        terug = parse_qs(urlsplit(url).query)["redirect_uri"][0]
        for staart in ("?error=invalid_scope", "?error=invalid_scope&state=verkeerd"):
            try:
                urllib.request.urlopen(terug + staart, timeout=5).read()  # noqa: S310 - 127.0.0.1
            except OSError:
                pass

    dienst.tijdens_browser = aanval
    assert volledig(recht, schrijf(client)) == {"id": "project-1"}
    assert SCHRIJF in store.data["client_scopes"]


def test_uitloggen_vergeet_ook_de_scopes():
    dienst, store, sessie, client, recht = nieuwe_installatie()
    volledig(recht, schrijf(client))
    sessie.logout()
    assert sessie.heeft_scope(SCHRIJF) is False
    assert "scopes" not in store.data


def test_403_voor_een_andere_scope_vraagt_geen_toestemming():
    from nepdienst import ANDERE_SCOPE_URL

    dienst, store, sessie, client, recht = nieuwe_installatie()
    volledig(recht, schrijf(client))
    urls = len(dienst.browser_urls)
    with pytest.raises(NietUitgevoerd) as fout:
        volledig(recht, lambda: client.get_json(ANDERE_SCOPE_URL))
    assert "niets gewijzigd" in str(fout.value)
    assert len(dienst.browser_urls) == urls


def test_mist_scope_leest_welke_scope_ontbreekt():
    from motomo.auth.schrijfrecht import ontbrekende_scopes

    assert ontbrekende_scopes(ApiError(403, None, "insufficient_scope: catalog:write")) == {"catalog:write"}
    assert ontbrekende_scopes(ApiError(403, None, "insufficient_scope: catalog:write data:read")) == {
        "catalog:write",
        "data:read",
    }
    assert ontbrekende_scopes(ApiError(403, "insufficient_scope", "x", details={"scope": "databases:write"})) == {
        "databases:write"
    }
    assert ontbrekende_scopes(ApiError(403, "insufficient_scope", "Forbidden")) is None  # onbekend


def test_tokenfout_tijdens_de_toestemming_geeft_een_nederlandse_zin():
    dienst, store, sessie, client, recht = opzet()
    sessie.refresh()

    def kapot():
        dienst.codes.clear()  # de code is ongeldig geworden: invalid_grant

    dienst.bij_code = kapot
    with pytest.raises(NietUitgevoerd) as fout:
        volledig(recht, schrijf(client))
    assert "invalid" not in str(fout.value)
    assert "niets gewijzigd" in str(fout.value)


# -- herstelronde 2 -------------------------------------------------------------------------------------------


def test_ander_qgis_proces_logt_in_als_een_ander_en_de_toestemming_overschrijft_dat_niet():
    dienst, store, sessie, client, recht = nieuwe_installatie()
    assert store.data.get("aanmelding")  # gezet door het inloggen
    proces2 = OAuthSession(dienst, store, dienst)  # een tweede QGIS met hetzelfde profiel
    ander = []

    def wissel():
        proces2.logout()
        dienst.gebruiker = "user-2"
        ander.append(proces2.login())  # hergebruikt dezelfde client_id en poort
        dienst.gebruiker = "user-1"

    dienst.bij_code = wissel
    with pytest.raises(NietUitgevoerd):
        volledig(recht, schrijf(client))
    assert ander and ander[0].user_id == "user-2"
    na = OAuthSession(dienst, store, dienst)
    na.refresh()
    assert na.session().user_id == "user-2"  # de wissel van proces 2 bleef staan
    assert SCHRIJF not in store.data.get("scopes", [])
    assert dienst.schrijfaanroepen == 0


def test_verversen_behoudt_de_aanmelding():
    dienst, store, sessie, client, recht = nieuwe_installatie()
    aanmelding = store.data["aanmelding"]
    sessie._session = None
    assert sessie.refresh() is True
    assert store.data["aanmelding"] == aanmelding
    volledig(recht, schrijf(client))
    assert store.data["aanmelding"] == aanmelding


def test_opslag_van_voor_deze_versie_zonder_aanmelding_telt_als_gelijk():
    dienst, store, sessie, client, recht = opzet()
    assert "aanmelding" not in store.data
    assert volledig(recht, schrijf(client)) == {"id": "project-1"}


def test_sessie_zonder_refresh_token_krijgt_toch_toestemming():
    dienst = NepDienst()
    dienst.zonder_refresh = True  # geen offline_access: de sessie leeft alleen in het geheugen
    dienst, store, sessie, client, recht = nieuwe_installatie(dienst)
    assert "refresh_token" not in store.data
    assert volledig(recht, schrijf(client)) == {"id": "project-1"}
    assert sessie.heeft_scope(SCHRIJF) is True


def test_geannuleerd_na_de_toestemming_schrijft_niet():
    dienst, store, sessie, client, recht = opzet()
    afgebroken = []
    dienst.bij_code = lambda: afgebroken.append(True)  # de gebruiker annuleert terwijl de code wordt ingewisseld
    with pytest.raises(NietUitgevoerd) as fout:
        volledig(recht, schrijf(client), cancelled=lambda: bool(afgebroken))
    assert "afgebroken" in str(fout.value)
    assert dienst.schrijfaanroepen == 0


def test_invalid_grant_bij_verversen_telt_als_andere_sessie():
    # Gedrag is al gedekt doordat de sessie dan weg is; dit bewaakt de teller zelf (_sessie_stand).
    dienst, store, sessie, client, recht = opzet()
    stand = sessie._sessie_stand
    dienst.refresh_tokens.clear()  # het refresh token is bij de dienst verlopen
    assert sessie.refresh() is False
    assert sessie._sessie_stand > stand
