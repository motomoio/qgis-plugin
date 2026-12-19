# SPDX-License-Identifier: GPL-2.0-or-later
from fakes import json_response

from motomo.api.errors import ApiError, NotLoggedIn, error_from
from motomo.api.transport import Response


def test_backend_met_code():
    fout = error_from(json_response(404, {"statusCode": 404, "code": "NO_DB_LOGIN", "message": "Geen database-login."}))
    assert isinstance(fout, ApiError)
    assert fout.status == 404
    assert fout.code == "NO_DB_LOGIN"
    assert fout.message == "Geen database-login."
    assert fout.retry_after_s is None


def test_backend_zonder_code():
    fout = error_from(json_response(401, {"statusCode": 401, "message": "invalid access token"}))
    assert fout.status == 401
    assert fout.code is None
    assert fout.message == "invalid access token"


def test_raster_foutvorm_met_details():
    fout = error_from(
        json_response(
            413,
            {"error": {"code": "TE_GROOT", "message": "Te groot.", "geschat_gb": 1.2, "max_gb": 0.5}},
        )
    )
    assert fout.status == 413
    assert fout.code == "TE_GROOT"
    assert fout.message == "Te groot."
    assert fout.details["max_gb"] == 0.5
    assert fout.details["geschat_gb"] == 1.2
    assert "code" not in fout.details


def test_retry_after_in_seconden():
    antwoord = Response(503, {"retry-after": "10"}, b'{"message":"bezig"}')
    assert error_from(antwoord).retry_after_s == 10


def test_retry_after_als_datum_wordt_genegeerd():
    antwoord = Response(503, {"retry-after": "Wed, 21 Oct 2026 07:28:00 GMT"}, b"")
    assert error_from(antwoord).retry_after_s is None


def test_geen_json_geeft_vaste_nederlandse_zin():
    fout = error_from(Response(502, {"content-type": "text/html"}, b"<html>Bad gateway</html>"))
    assert fout.status == 502
    assert fout.code is None
    assert fout.message == "motomo gaf een onverwacht antwoord (status 502)."
    assert fout.details == {}


def test_json_die_geen_object_is_geeft_vaste_zin():
    fout = error_from(Response(500, {}, b"[1, 2]"))
    assert fout.message == "motomo gaf een onverwacht antwoord (status 500)."


def test_leeg_lichaam():
    fout = error_from(Response(500, {}, b""))
    assert fout.message == "motomo gaf een onverwacht antwoord (status 500)."


def test_apierror_str_is_het_bericht():
    assert str(ApiError(0, None, "Geen verbinding met motomo.")) == "Geen verbinding met motomo."


def test_notloggedin_heeft_nederlandse_standaardtekst():
    assert str(NotLoggedIn()) == "Niet ingelogd bij motomo."


def test_nestjs_error_veld_is_geen_code():
    fout = error_from(
        json_response(
            404, {"statusCode": 404, "code": "NO_DB_LOGIN", "message": "Geen database-login.", "error": "Not Found"}
        )
    )
    assert fout.code == "NO_DB_LOGIN"
    assert fout.message == "Geen database-login."
    assert "error" not in fout.details or fout.details["error"] == "Not Found"


def test_nestjs_standaarduitzondering_zonder_code():
    fout = error_from(json_response(404, {"statusCode": 404, "message": "Cannot GET /x", "error": "Not Found"}))
    assert fout.code is None
    assert fout.message == "Cannot GET /x"


def test_oauth_fout_blijft_werken():
    fout = error_from(json_response(400, {"error": "authorization_pending", "error_description": "wacht"}))
    assert fout.code == "authorization_pending"
    assert fout.message == "wacht"


def test_www_authenticate_insufficient_scope_geeft_de_code():
    # RFC 6750 §3: de vorm die een resource server in de kopregel kan zetten; motomo's REST doet dat nu niet.
    antwoord = Response(
        403,
        {"www-authenticate": 'Bearer error="insufficient_scope", scope="catalog:write"'},
        b'{"statusCode":403,"message":"Forbidden"}',
    )
    fout = error_from(antwoord)
    assert (fout.status, fout.code) == (403, "insufficient_scope")
    assert fout.details["scope"] == "catalog:write"


def test_www_authenticate_zonder_insufficient_scope_verandert_niets():
    antwoord = Response(401, {"www-authenticate": 'Bearer error="invalid_token"'}, b'{"statusCode":401,"message":"x"}')
    assert error_from(antwoord).code is None
