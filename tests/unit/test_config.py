# SPDX-License-Identifier: GPL-2.0-or-later
import importlib

import motomo.config as config


def laad(monkeypatch, **omgeving):
    for naam in ("MOTOMO_API_URL", "MOTOMO_RASTER_URL"):
        monkeypatch.delenv(naam, raising=False)
    for naam, waarde in omgeving.items():
        monkeypatch.setenv(naam, waarde)
    return importlib.reload(config)


def test_standaardwaarden(monkeypatch):
    c = laad(monkeypatch)
    assert c.API_URL == "https://api.motomo.nl"
    assert c.RASTER_URL == "https://raster.motomo.nl"
    assert c.PRM_URL == "https://api.motomo.nl/.well-known/oauth-protected-resource"
    assert c.RESOURCE == "https://api.motomo.nl/"
    assert c.SCOPES == "catalog:read data:read databases:credentials offline_access"
    assert c.REQUEST_MAILTO == "mailto:info@motomo.nl?subject=Toegang%20tot%20motomo%20via%20QGIS"


def test_omgevingsvariabelen_overschrijven(monkeypatch):
    c = laad(monkeypatch, MOTOMO_API_URL="http://127.0.0.1:9000", MOTOMO_RASTER_URL="http://127.0.0.1:9001")
    assert c.API_URL == "http://127.0.0.1:9000"
    assert c.RASTER_URL == "http://127.0.0.1:9001"
    assert c.PRM_URL == "http://127.0.0.1:9000/.well-known/oauth-protected-resource"


def test_resource_blijft_vast_bij_overschrijving(monkeypatch):
    c = laad(monkeypatch, MOTOMO_API_URL="http://127.0.0.1:9000")
    assert c.RESOURCE == "https://api.motomo.nl/"
    laad(monkeypatch)


def test_afsluitende_slash_geeft_geen_dubbele_slash(monkeypatch):
    c = laad(monkeypatch, MOTOMO_API_URL="http://127.0.0.1:9000/", MOTOMO_RASTER_URL="http://127.0.0.1:9001/")
    assert c.API_URL == "http://127.0.0.1:9000"
    assert c.RASTER_URL == "http://127.0.0.1:9001"
    assert c.PRM_URL == "http://127.0.0.1:9000/.well-known/oauth-protected-resource"
    assert c.RESOURCE == "https://api.motomo.nl/"
    laad(monkeypatch)
