# SPDX-License-Identifier: GPL-2.0-or-later
"""AhnTask: aanvragen, pollen, wegschrijven en als rasterlaag laden, met een nepdienst en een nepklok."""

import json
import threading
from datetime import datetime

import pytest
from fakes import FakeTokens, FakeTransport, json_response
from qgis.core import QgsApplication, QgsProject, QgsRasterLayer
from test_projects_tab import pomp

from motomo import config
from motomo.api.client import ApiClient
from motomo.api.errors import ApiError
from motomo.api.transport import Response
from motomo.tasks.ahn import AhnTask

URL = f"{config.RASTER_URL}/v1/ahn/uitsnede"
LINK = f"{URL}/0123456789abcdef"
BBOX = (5.0, 52.0, 5.2, 52.2)
ACCEPTEERD = json_response(202, {"url": LINK, "status": "bezig", "geschat_gb": 0.1, "verloopt": "2026-12-16T12:20:00Z"})
BEZIG = json_response(202, {"status": "bezig"}, **{"Retry-After": "5"})
BEZET = json_response(503, {"error": {"code": "BEZET", "message": "Bezet."}}, **{"Retry-After": "10"})
NU = datetime(2026, 12, 16, 12, 0, 0)


def geotiff() -> bytes:
    from osgeo import gdal, osr

    gdal.UseExceptions()
    pad = "/vsimem/ahn-test.tif"
    ds = gdal.GetDriverByName("GTiff").Create(pad, 4, 4, 1, gdal.GDT_Float32)
    ds.SetGeoTransform((155000, 0.5, 0, 463000, 0, -0.5))
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(28992)
    ds.SetProjection(srs.ExportToWkt())
    ds.GetRasterBand(1).Fill(1.5)
    ds = None
    f = gdal.VSIFOpenL(pad, "rb")
    gdal.VSIFSeekL(f, 0, 2)
    n = gdal.VSIFTellL(f)
    gdal.VSIFSeekL(f, 0, 0)
    data = gdal.VSIFReadL(1, n, f)
    gdal.VSIFCloseL(f)
    gdal.Unlink(pad)
    return bytes(data)


class Klok:
    """Een klok die alleen verder gaat als er geslapen wordt: de tests wachten niet echt."""

    def __init__(self):
        self.nu = 0.0
        self.geslapen: list[float] = []

    def sleep(self, seconden):
        self.geslapen.append(seconden)
        self.nu += seconden

    def monotonic(self):
        return self.nu

    @property
    def totaal(self):
        return sum(self.geslapen)


@pytest.fixture(autouse=True)
def schoon_project():
    QgsProject.instance().clear()
    yield
    QgsProject.instance().clear()


def maak(transport, map, klok=None, **kw):
    klok = klok or Klok()
    taak = AhnTask(
        ApiClient(transport, FakeTokens("t")),
        variant=kw.pop("variant", "dtm"),
        step_m=kw.pop("step_m", 0.5),
        folder=map,
        bbox=kw.pop("bbox", BBOX),
        sleep=klok.sleep,
        monotonic=klok.monotonic,
        now=lambda: NU,
        **kw,
    )
    taak.uitkomst = []
    taak.klaar = lambda fout, pad: taak.uitkomst.append((fout, pad))
    return taak, klok


def draai(taak):
    QgsApplication.taskManager().addTask(taak)
    pomp(lambda: bool(taak.uitkomst), 10)
    return taak.uitkomst[0]


def test_aanvragen_pollen_schrijven_en_laag_laden(tmp_path):
    tiff = geotiff()
    transport = FakeTransport(ACCEPTEERD, BEZIG, BEZIG, Response(200, {"content-type": "image/tiff"}, tiff))
    taak, klok = maak(transport, tmp_path)
    fout, pad = draai(taak)

    assert fout is None
    assert [p.name for p in tmp_path.iterdir()] == ["ahn-dtm-0.5m-20261216-120000.tif"]
    assert pad == tmp_path / "ahn-dtm-0.5m-20261216-120000.tif"
    assert pad.read_bytes() == tiff
    lagen = QgsProject.instance().mapLayersByName("AHN dtm 0,5 m")
    assert len(lagen) == 1 and isinstance(lagen[0], QgsRasterLayer) and lagen[0].isValid()
    # Eerst het verzoek met token, daarna twee keer pollen zonder, en dan het bestand.
    assert [c.method for c in transport.calls] == ["POST", "GET", "GET", "GET"]
    assert "Authorization" in transport.calls[0].headers
    assert all("Authorization" not in c.headers for c in transport.calls[1:])
    assert json.loads(transport.calls[0].body)["bbox"] == [5.0, 52.0, 5.2, 52.2]
    assert klok.geslapen == [0.5] * 20  # 2 × 5 s wachten, in stukjes van een halve seconde


def test_aangevraagd_komt_op_de_hoofdthread_met_de_schatting(tmp_path):
    transport = FakeTransport(ACCEPTEERD, Response(200, {}, geotiff()))
    taak, _ = maak(transport, tmp_path)
    ontvangen = []
    taak.aangevraagd.connect(lambda cutout: ontvangen.append((cutout, threading.current_thread())))
    draai(taak)
    assert [c.estimated_gb for c, _ in ontvangen] == [0.1]
    assert ontvangen[0][1] is threading.main_thread()


def test_bestaande_bestandsnaam_wordt_niet_overschreven(tmp_path):
    bestaand = tmp_path / "ahn-dsm-1m-20261216-120000.tif"
    bestaand.write_bytes(b"van de gebruiker")
    transport = FakeTransport(ACCEPTEERD, Response(200, {}, geotiff()))
    taak, _ = maak(transport, tmp_path, variant="dsm", step_m=1.0)
    fout, pad = draai(taak)
    assert fout is None
    assert bestaand.read_bytes() == b"van de gebruiker"
    assert pad != bestaand and pad.exists() and pad.parent == tmp_path
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted([bestaand.name, "ahn-dsm-1m-20261216-120000-2.tif"])


def test_annuleren_tijdens_het_pollen_laat_geen_bestand_achter(tmp_path):
    class Annuleert(FakeTransport):
        taak = None

        def request(self, method, url, headers, body, timeout_s=30):
            antwoord = super().request(method, url, headers, body, timeout_s)
            if len(self.calls) == 3:  # de tweede poll
                self.taak.cancel()
            return antwoord

    transport = Annuleert(ACCEPTEERD, BEZIG, BEZIG, Response(200, {}, geotiff()))
    taak, klok = maak(transport, tmp_path)
    transport.taak = taak
    fout, pad = draai(taak)
    assert (fout, pad) == (None, None)
    assert list(tmp_path.iterdir()) == []
    assert QgsProject.instance().mapLayers() == {}
    assert len(transport.calls) == 3  # na het annuleren geen aanroep meer
    assert klok.totaal == 5  # alleen de wachttijd vóór de tweede poll; daarna niet nog eens 5 s


def test_annuleren_tijdens_het_slapen_stopt_binnen_een_halve_seconde(tmp_path):
    transport = FakeTransport(ACCEPTEERD, BEZIG, Response(200, {}, geotiff()))
    taak, klok = maak(transport, tmp_path)
    echte_sleep = klok.sleep

    def slaap(seconden):
        echte_sleep(seconden)
        taak.cancel()

    taak._sleep = slaap
    fout, pad = draai(taak)
    assert (fout, pad) == (None, None)
    assert klok.geslapen == [0.5]
    assert list(tmp_path.iterdir()) == []


def test_bezet_wordt_hoogstens_drie_keer_herhaald(tmp_path):
    transport = FakeTransport(BEZET, BEZET, BEZET, BEZET, ACCEPTEERD)
    taak, klok = maak(transport, tmp_path)
    fout, pad = draai(taak)
    assert isinstance(fout, ApiError) and fout.code == "BEZET"
    assert pad is None
    assert len(transport.calls) == 4  # de eerste poging en drie herhalingen
    assert klok.totaal == 30  # drie keer de Retry-After van 10 s
    assert list(tmp_path.iterdir()) == []


def test_bezet_en_dan_toch_gelukt(tmp_path):
    transport = FakeTransport(BEZET, BEZET, ACCEPTEERD, Response(200, {}, geotiff()))
    taak, klok = maak(transport, tmp_path)
    fout, pad = draai(taak)
    assert fout is None and pad is not None and pad.exists()
    assert klok.totaal == 20


def test_te_groot_wordt_niet_herhaald(tmp_path):
    te_groot = json_response(
        413, {"error": {"code": "TE_GROOT", "message": "Te groot.", "geschat_gb": 2.5, "max_gb": 0.5}}
    )
    transport = FakeTransport(te_groot)
    taak, klok = maak(transport, tmp_path)
    fout, _ = draai(taak)
    assert isinstance(fout, ApiError) and fout.details["geschat_gb"] == 2.5
    assert len(transport.calls) == 1 and klok.geslapen == []


def test_pollen_heeft_een_bovengrens(tmp_path):
    transport = FakeTransport(ACCEPTEERD, *[BEZIG] * 400)
    taak, klok = maak(transport, tmp_path, max_wacht_s=60)
    fout, pad = draai(taak)
    assert isinstance(fout, ApiError) and fout.code == "TIJDSLIMIET"
    assert pad is None and klok.totaal <= 60
    assert len(transport.calls) <= 14
    assert list(tmp_path.iterdir()) == []


def test_verlopen_link_is_een_melding_en_geen_bestand(tmp_path):
    weg = json_response(404, {"error": {"code": "NOT_FOUND", "message": "Niet gevonden."}})
    transport = FakeTransport(ACCEPTEERD, weg)
    taak, _ = maak(transport, tmp_path)
    fout, pad = draai(taak)
    assert isinstance(fout, ApiError) and fout.status == 404 and pad is None
    assert list(tmp_path.iterdir()) == []


def test_ontbrekende_map_is_een_fout(tmp_path):
    transport = FakeTransport(ACCEPTEERD, Response(200, {}, geotiff()))
    taak, _ = maak(transport, tmp_path / "bestaat-niet")
    fout, pad = draai(taak)
    assert fout is not None and pad is None
    assert "map" in str(fout).lower()


def test_kapotte_tiff_blijft_staan_maar_geeft_een_fout(tmp_path):
    transport = FakeTransport(ACCEPTEERD, Response(200, {}, b"dit is geen tiff"))
    taak, _ = maak(transport, tmp_path)
    fout, pad = draai(taak)
    assert fout is not None and "laag" in str(fout).lower()
    assert pad is not None and pad.exists()  # het bestand van de dienst gooien we niet weg
    assert QgsProject.instance().mapLayers() == {}


def test_geen_half_bestand_bij_een_schrijffout(tmp_path, monkeypatch):
    import os

    transport = FakeTransport(ACCEPTEERD, Response(200, {}, geotiff()))
    taak, _ = maak(transport, tmp_path)

    def stuk(*_):
        raise OSError("schijf vol")

    monkeypatch.setattr(os, "rename", stuk)
    fout, pad = draai(taak)
    assert fout is not None and pad is None
    assert list(tmp_path.iterdir()) == []


def test_project_zonder_gebied_vraagt_niets_aan(tmp_path):
    transport = FakeTransport(
        json_response(404, {"statusCode": 404, "code": "shape_not_found", "message": "Geen vorm."})
    )
    taak = AhnTask(ApiClient(transport, FakeTokens("t")), variant="dtm", step_m=1.0, folder=tmp_path, project_id="p1")
    taak.uitkomst = []
    taak.klaar = lambda fout, pad: taak.uitkomst.append((fout, pad))
    fout, pad = draai(taak)
    assert fout is not None and "gebied" in str(fout).lower()
    assert len(transport.calls) == 1 and transport.calls[0].url.endswith("/projects/p1/shape")


def test_project_gebied_gaat_als_geometry_mee(tmp_path):
    vorm = {"type": "Polygon", "coordinates": [[[5.0, 52.0], [5.2, 52.0], [5.2, 52.2], [5.0, 52.0]]]}
    transport = FakeTransport(
        json_response(200, {"key": "k", "geometry": vorm}), ACCEPTEERD, Response(200, {}, geotiff())
    )
    taak = AhnTask(
        ApiClient(transport, FakeTokens("t")),
        variant="dsm",
        step_m=2.0,
        folder=tmp_path,
        project_id="p1",
        sleep=lambda s: None,
        now=lambda: NU,
    )
    taak.uitkomst = []
    taak.klaar = lambda fout, pad: taak.uitkomst.append((fout, pad))
    fout, pad = draai(taak)
    assert fout is None
    assert json.loads(transport.calls[1].body) == {"variant": "dsm", "stap_m": 2.0, "geometry": vorm}
    assert QgsProject.instance().mapLayersByName("AHN dsm 2 m")


def test_precies_een_gebiedsbron(tmp_path):
    client = ApiClient(FakeTransport(), FakeTokens("t"))
    with pytest.raises(ValueError):
        AhnTask(client, variant="dtm", step_m=1.0, folder=tmp_path)
    with pytest.raises(ValueError):
        AhnTask(client, variant="dtm", step_m=1.0, folder=tmp_path, bbox=BBOX, project_id="p")
