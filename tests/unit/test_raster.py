# SPDX-License-Identifier: GPL-2.0-or-later
import json

import pytest
from fakes import FakeTokens, FakeTransport, json_response

from motomo import config
from motomo.api import raster
from motomo.api.client import ApiClient
from motomo.api.errors import ApiError, NotLoggedIn
from motomo.api.transport import Response

URL = f"{config.RASTER_URL}/v1/ahn/uitsnede"
LINK = f"{URL}/0123456789abcdef"
POLYGOON = {"type": "Polygon", "coordinates": [[[5.0, 52.0], [5.2, 52.0], [5.2, 52.2], [5.0, 52.0]]]}
BBOX = (5.0, 52.0, 5.2, 52.2)
# De vorm van raster/src/routes/uitsnede.ts (handleUitsnede): url, status, geschat_gb, verloopt.
ACCEPTEERD = {"url": LINK, "status": "bezig", "geschat_gb": 0.12, "verloopt": "2026-12-16T12:20:00.000Z"}
TE_GROOT = {
    "error": {
        "code": "TE_GROOT",
        "message": "De uitsnede is te groot (maximaal 0,5 GB).",
        "geschat_gb": 2.5,
        "max_gb": 0.5,
        "uitwegen": ["grotere stap_m (bv. 5)"],
    }
}
BEZET = {"error": {"code": "BEZET", "message": "Er lopen al te veel uitsneden; probeer het over 10 seconden opnieuw."}}


def client(*antwoorden, token="t"):
    transport = FakeTransport(*antwoorden)
    return ApiClient(transport, FakeTokens(token)), transport


def test_request_met_geometry():
    c, t = client(json_response(202, ACCEPTEERD))
    uitkomst = raster.request_cutout(c, variant="dtm", step_m=0.5, geometry=POLYGOON)
    assert uitkomst == raster.Cutout(url=LINK, estimated_gb=0.12, expires="2026-12-16T12:20:00.000Z")
    aanroep = t.calls[0]
    assert (aanroep.method, aanroep.url) == ("POST", URL)
    assert json.loads(aanroep.body) == {"variant": "dtm", "stap_m": 0.5, "geometry": POLYGOON}
    assert aanroep.headers["Authorization"] == "Bearer t"  # de raster-dienst neemt het OAuth-token aan
    assert aanroep.timeout_s == 30


def test_request_met_bbox_is_lon_lat_lijst():
    c, t = client(json_response(202, ACCEPTEERD))
    raster.request_cutout(c, variant="dsm", step_m=2, bbox=BBOX)
    assert json.loads(t.calls[0].body) == {"variant": "dsm", "stap_m": 2, "bbox": [5.0, 52.0, 5.2, 52.2]}


@pytest.mark.parametrize("extra", [{}, {"geometry": POLYGOON, "bbox": BBOX}])
def test_request_precies_een_van_geometry_en_bbox(extra):
    c, t = client()
    with pytest.raises(ValueError):
        raster.request_cutout(c, variant="dtm", step_m=1, **extra)
    assert t.calls == []


def test_request_zonder_sessie():
    transport = FakeTransport()
    with pytest.raises(NotLoggedIn):
        raster.request_cutout(ApiClient(transport, FakeTokens(None)), variant="dtm", step_m=1, bbox=BBOX)
    assert transport.calls == []


@pytest.mark.parametrize("antwoord", [json_response(200, ACCEPTEERD), json_response(202, {"status": "bezig"})])
def test_request_onverwacht_antwoord(antwoord):
    c, _ = client(antwoord)
    with pytest.raises(ApiError) as fout:
        raster.request_cutout(c, variant="dtm", step_m=1, bbox=BBOX)
    assert "onverwacht antwoord" in fout.value.message


def test_te_groot_levert_schatting_en_maximum():
    c, _ = client(json_response(413, TE_GROOT))
    with pytest.raises(ApiError) as fout:
        raster.request_cutout(c, variant="dtm", step_m=0.5, bbox=BBOX)
    assert (fout.value.status, fout.value.code) == (413, "TE_GROOT")
    assert fout.value.details["geschat_gb"] == 2.5
    assert fout.value.details["max_gb"] == 0.5


def test_bezet_geeft_wachttijd():
    c, _ = client(json_response(503, BEZET, **{"Retry-After": "10"}))
    with pytest.raises(ApiError) as fout:
        raster.request_cutout(c, variant="dtm", step_m=0.5, bbox=BBOX)
    assert (fout.value.status, fout.value.code, fout.value.retry_after_s) == (503, "BEZET", 10)


@pytest.mark.parametrize("code", ["BUITEN_NEDERLAND", "ONGELDIG"])
def test_weigering_houdt_code_en_tekst_van_de_dienst(code):
    c, _ = client(json_response(422, {"error": {"code": code, "message": "Tekst van de dienst."}}))
    with pytest.raises(ApiError) as fout:
        raster.request_cutout(c, variant="dtm", step_m=1, bbox=BBOX)
    assert (fout.value.code, fout.value.message) == (code, "Tekst van de dienst.")


def test_poll_stuurt_geen_bearer():
    c, t = client(json_response(202, {"status": "bezig"}, **{"Retry-After": "5"}))
    raster.poll_cutout(c, LINK)
    aanroep = t.calls[0]
    assert (aanroep.method, aanroep.url) == ("GET", LINK)
    assert not any(naam.lower() == "authorization" for naam in aanroep.headers)


def test_poll_stuurt_ook_naar_een_andere_host_geen_bearer():
    c, t = client(json_response(202, {"status": "bezig"}))
    raster.poll_cutout(c, "https://ergens-anders.example/v1/ahn/uitsnede/abc")
    assert not any(naam.lower() == "authorization" for naam in t.calls[0].headers)


def test_poll_zonder_sessie_werkt_toch():
    # Het token in de link is de autorisatie; een verlopen sessie mag de download niet breken.
    transport = FakeTransport(Response(200, {}, b"II*\x00"))
    assert raster.poll_cutout(ApiClient(transport, FakeTokens(None)), LINK) == b"II*\x00"


def test_poll_bezig_geeft_seconden():
    c, _ = client(json_response(202, {"status": "bezig"}, **{"Retry-After": "5"}))
    assert raster.poll_cutout(c, LINK) == 5


@pytest.mark.parametrize(
    ("kop", "verwacht"),
    [
        ({}, 5),
        ({"Retry-After": "abc"}, 5),
        ({"Retry-After": "0"}, 1),
        ({"Retry-After": "7"}, 7),
        ({"Retry-After": "9999"}, 60),
    ],
)
def test_poll_wachttijd_standaard_en_grenzen(kop, verwacht):
    c, _ = client(json_response(202, {"status": "bezig"}, **kop))
    assert raster.poll_cutout(c, LINK) == verwacht


def test_poll_klaar_geeft_de_bytes():
    c, _ = client(Response(200, {"content-type": "image/tiff"}, b"II*\x00geotiff"))
    assert raster.poll_cutout(c, LINK) == b"II*\x00geotiff"


def test_poll_200_zonder_lichaam_is_onverwacht():
    c, _ = client(Response(200, {}, b""))
    with pytest.raises(ApiError):
        raster.poll_cutout(c, LINK)


def test_poll_404_is_een_fout():
    c, _ = client(json_response(404, {"error": {"code": "NOT_FOUND", "message": "Niet gevonden."}}))
    with pytest.raises(ApiError) as fout:
        raster.poll_cutout(c, LINK)
    assert (fout.value.status, fout.value.code) == (404, "NOT_FOUND")


def test_poll_mislukte_warp_is_een_fout():
    c, _ = client(
        json_response(500, {"error": {"code": "WARP_MISLUKT", "message": "Het maken van de uitsnede is mislukt."}})
    )
    with pytest.raises(ApiError) as fout:
        raster.poll_cutout(c, LINK)
    assert fout.value.code == "WARP_MISLUKT"


def test_poll_naar_bestand_stuurt_geen_bearer_ook_niet_naar_een_andere_host(tmp_path):
    c, t = client(Response(200, {}, b"II*\x00geotiff"))
    assert raster.poll_cutout_to_file(c, "https://ergens-anders.example/x", tmp_path / "f") is None
    assert not any(naam.lower() == "authorization" for naam in t.calls[0].headers)
    assert (tmp_path / "f").read_bytes() == b"II*\x00geotiff"


def test_poll_naar_bestand_202_geeft_seconden_en_laat_het_bestand_met_rust(tmp_path):
    c, t = client(json_response(202, {"status": "bezig"}, **{"Retry-After": "7"}))
    assert raster.poll_cutout_to_file(c, LINK, tmp_path / "f") == 7
    assert not (tmp_path / "f").exists() and len(t.calls) == 1


def test_poll_naar_bestand_404_is_een_fout_zonder_bestand(tmp_path):
    c, _ = client(json_response(404, {"error": {"code": "NOT_FOUND", "message": "Niet gevonden."}}))
    with pytest.raises(ApiError):
        raster.poll_cutout_to_file(c, LINK, tmp_path / "f")
    assert not (tmp_path / "f").exists()


def test_poll_naar_bestand_leeg_lichaam_is_onverwacht(tmp_path):
    c, _ = client(Response(200, {}, b""))
    with pytest.raises(ApiError):
        raster.poll_cutout_to_file(c, LINK, tmp_path / "f")
    assert not (tmp_path / "f").exists()


@pytest.mark.parametrize(
    "link", ["http://raster.motomo.nl/v1/ahn/uitsnede/abc", "ftp://raster.motomo.nl/x", "file:///etc/passwd", "abc"]
)
def test_een_link_die_geen_https_is_wordt_geweigerd(link):
    c, _ = client(json_response(202, {**ACCEPTEERD, "url": link}))
    with pytest.raises(ApiError) as fout:
        raster.request_cutout(c, variant="dtm", step_m=0.5, bbox=BBOX)
    assert fout.value.status == 202
    assert link not in fout.value.message


@pytest.mark.parametrize("link", ["http://127.0.0.1:8123/v1/ahn/uitsnede/abc", "http://localhost:8123/x"])
def test_een_lokale_http_link_mag_voor_tests(link):
    c, _ = client(json_response(202, {**ACCEPTEERD, "url": link}))
    assert raster.request_cutout(c, variant="dtm", step_m=0.5, bbox=BBOX).url == link
