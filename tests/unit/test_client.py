# SPDX-License-Identifier: GPL-2.0-or-later
import json

import pytest
from fakes import FakeTokens, FakeTransport, json_response

from motomo.api.client import ApiClient
from motomo.api.errors import ApiError, NotLoggedIn
from motomo.api.transport import Response

URL = "https://api.example/v1/ding"


def test_get_json_stuurt_bearer_en_geeft_json():
    transport = FakeTransport(json_response(200, {"a": 1}))
    client = ApiClient(transport, FakeTokens())
    assert client.get_json(URL) == {"a": 1}
    [aanroep] = transport.calls
    assert aanroep.method == "GET"
    assert aanroep.headers["Authorization"] == "Bearer oud"
    assert aanroep.headers["Accept"] == "application/json"
    assert aanroep.timeout_s == 30


def test_401_ververst_een_keer_en_herhaalt_met_nieuw_token():
    transport = FakeTransport(json_response(401, {"message": "invalid access token"}), json_response(200, {"ok": True}))
    tokens = FakeTokens()
    assert ApiClient(transport, tokens).get_json(URL) == {"ok": True}
    assert tokens.refresh_calls == 1
    assert [c.headers["Authorization"] for c in transport.calls] == ["Bearer oud", "Bearer nieuw"]


def test_401_na_verversen_is_apierror_zonder_derde_poging():
    transport = FakeTransport(json_response(401, {"message": "x"}), json_response(401, {"message": "nog steeds"}))
    tokens = FakeTokens()
    with pytest.raises(ApiError) as fout:
        ApiClient(transport, tokens).get_json(URL)
    assert fout.value.status == 401
    assert fout.value.message == "nog steeds"
    assert tokens.refresh_calls == 1
    assert len(transport.calls) == 2


def test_verversen_mislukt_is_notloggedin():
    transport = FakeTransport(json_response(401, {"message": "x"}))
    tokens = FakeTokens(na_verversen=None)
    with pytest.raises(NotLoggedIn):
        ApiClient(transport, tokens).get_json(URL)
    assert tokens.refresh_calls == 1
    assert len(transport.calls) == 1


def test_auth_false_stuurt_geen_authorization_ook_met_token():
    transport = FakeTransport(json_response(200, {}))
    ApiClient(transport, FakeTokens()).get_json(URL, auth=False)
    assert "Authorization" not in transport.calls[0].headers


def test_auth_false_met_401_ververst_niet():
    transport = FakeTransport(json_response(401, {"message": "nee"}))
    tokens = FakeTokens()
    with pytest.raises(ApiError):
        ApiClient(transport, tokens).get_json(URL, auth=False)
    assert tokens.refresh_calls == 0
    assert len(transport.calls) == 1


def test_auth_true_zonder_token_is_notloggedin_zonder_netwerk():
    transport = FakeTransport()
    with pytest.raises(NotLoggedIn):
        ApiClient(transport, FakeTokens(huidig=None)).get_json(URL)
    assert transport.calls == []


def test_auth_true_zonder_tokenbron_is_notloggedin_zonder_netwerk():
    transport = FakeTransport()
    with pytest.raises(NotLoggedIn):
        ApiClient(transport, None).get_json(URL)
    assert transport.calls == []


def test_zonder_tokenbron_werkt_auth_false():
    transport = FakeTransport(json_response(200, {"x": 1}))
    assert ApiClient(transport, None).get_json(URL, auth=False) == {"x": 1}


def test_post_json_stuurt_json_en_geeft_response_en_data():
    transport = FakeTransport(json_response(201, {"id": 7}, **{"Location": "/ding/7"}))
    antwoord, data = ApiClient(transport, FakeTokens()).post_json(URL, {"naam": "Ä"})
    assert antwoord.status == 201
    assert antwoord.headers["location"] == "/ding/7"
    assert data == {"id": 7}
    aanroep = transport.calls[0]
    assert aanroep.method == "POST"
    assert aanroep.headers["Content-Type"] == "application/json"
    assert json.loads(aanroep.body) == {"naam": "Ä"}


def test_post_json_herhaalt_na_401_met_hetzelfde_lichaam():
    transport = FakeTransport(json_response(401, {"message": "x"}), json_response(200, {}))
    ApiClient(transport, FakeTokens()).post_json(URL, {"a": 1})
    assert transport.calls[0].body == transport.calls[1].body


def test_get_bytes_geeft_response_en_extra_headers():
    transport = FakeTransport(Response(200, {"content-type": "image/tiff"}, b"\x00\x01"))
    antwoord = ApiClient(transport, FakeTokens()).get_bytes(URL, headers={"Range": "bytes=0-1"})
    assert antwoord.body == b"\x00\x01"
    assert transport.calls[0].headers["Range"] == "bytes=0-1"
    assert transport.calls[0].headers["Authorization"] == "Bearer oud"


def test_foutstatus_wordt_apierror_met_code():
    transport = FakeTransport(json_response(404, {"code": "NO_DB_LOGIN", "message": "weg"}))
    with pytest.raises(ApiError) as fout:
        ApiClient(transport, FakeTokens()).get_json(URL)
    assert (fout.value.status, fout.value.code) == (404, "NO_DB_LOGIN")


def test_503_met_retry_after_is_apierror_zonder_herhaling():
    transport = FakeTransport(Response(503, {"retry-after": "10"}, b""))
    with pytest.raises(ApiError) as fout:
        ApiClient(transport, FakeTokens()).get_json(URL)
    assert fout.value.status == 503
    assert fout.value.retry_after_s == 10
    assert len(transport.calls) == 1


def test_transportfout_wordt_apierror_status_0():
    transport = FakeTransport(ApiError(0, None, "Geen verbinding met motomo."))
    with pytest.raises(ApiError) as fout:
        ApiClient(transport, FakeTokens()).get_json(URL)
    assert fout.value.status == 0
    assert fout.value.message == "Geen verbinding met motomo."


def test_onverwachte_uitzondering_uit_transport_wordt_apierror():
    transport = FakeTransport(RuntimeError("Authorization: Bearer geheim"))
    with pytest.raises(ApiError) as fout:
        ApiClient(transport, FakeTokens()).get_json(URL)
    assert fout.value.status == 0
    assert "geheim" not in fout.value.message
    assert "geheim" not in repr(fout.value)


def test_kapotte_json_bij_succes_is_apierror():
    transport = FakeTransport(Response(200, {}, b"<html>"))
    with pytest.raises(ApiError) as fout:
        ApiClient(transport, FakeTokens()).get_json(URL)
    assert fout.value.status == 200
    assert fout.value.message == "motomo gaf een onverwacht antwoord (status 200)."


def test_leeg_lichaam_bij_succes_geeft_none():
    transport = FakeTransport(Response(204, {}, b""))
    assert ApiClient(transport, FakeTokens()).get_json(URL) is None


# -- download: een 200 gaat naar een bestand -----------------------------------------------------------------------


def test_download_zonder_auth_stuurt_geen_bearer_ook_niet_naar_een_andere_host(tmp_path):
    transport = FakeTransport(Response(200, {}, b"II*\x00"))
    antwoord = ApiClient(transport, FakeTokens("geheim")).download(
        "https://ergens-anders.example/x", tmp_path / "f", auth=False
    )
    assert antwoord.body == b"" and (tmp_path / "f").read_bytes() == b"II*\x00"
    assert not any(naam.lower() == "authorization" for naam in transport.calls[0].headers)
    assert transport.calls[0].timeout_s == 30  # de stiltegrens


def test_download_met_auth_stuurt_bearer_en_ververst_bij_401(tmp_path):
    transport = FakeTransport(json_response(401, {"statusCode": 401, "message": "x"}), Response(200, {}, b"abc"))
    ApiClient(transport, FakeTokens("oud", "nieuw")).download("https://x.example/f", tmp_path / "f")
    assert [c.headers["Authorization"] for c in transport.calls] == ["Bearer oud", "Bearer nieuw"]
    assert (tmp_path / "f").read_bytes() == b"abc"


def test_download_foutstatus_is_apierror_en_laat_geen_bestand_achter(tmp_path):
    pad = tmp_path / "f"
    pad.write_bytes(b"voorgemaakt")
    transport = FakeTransport(json_response(404, {"error": {"code": "NOT_FOUND", "message": "Niet gevonden."}}))
    with pytest.raises(ApiError) as fout:
        ApiClient(transport, FakeTokens("t")).download("https://x.example/f", pad, auth=False)
    assert (fout.value.status, fout.value.code) == (404, "NOT_FOUND")
    assert not pad.exists()


def test_download_202_raakt_het_bestand_niet_en_geeft_het_lichaam(tmp_path):
    pad = tmp_path / "f"
    antwoord = ApiClient(FakeTransport(json_response(202, {"status": "bezig"})), FakeTokens("t")).download(
        "https://x.example/f", pad, auth=False
    )
    assert antwoord.status == 202 and b"bezig" in antwoord.body and not pad.exists()
