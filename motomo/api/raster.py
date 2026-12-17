# SPDX-License-Identifier: GPL-2.0-or-later
"""De raster-dienst: een AHN-uitsnede aanvragen en de GeoTIFF ophalen. Importeert bewust niets uit qgis.

De dienst werkt in twee stappen: `POST /v1/ahn/uitsnede` (met het OAuth-token) start de uitsnede en geeft een
eenmalige link; die link geeft 202 zolang de uitsnede wordt gemaakt en daarna eenmalig de GeoTIFF."""

from __future__ import annotations

import math
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .. import config
from .client import ApiClient
from .errors import ApiError, onverwacht_antwoord
from .links import veilige_link

STANDAARD_WACHT_S = 5  # als de dienst bij 202 geen Retry-After meestuurt
MAX_WACHT_S = 60  # een Retry-After ver boven de poll-cadans van de dienst negeren we


@dataclass(frozen=True)
class Cutout:
    url: str  # de eenmalige link waar de GeoTIFF straks staat
    estimated_gb: float
    expires: str  # tijdstip (ISO 8601) waarop de link verloopt


def request_cutout(
    client: ApiClient,
    *,
    variant: Literal["dtm", "dsm"],
    step_m: float,
    geometry: dict | None = None,
    bbox: tuple[float, float, float, float] | None = None,
) -> Cutout:
    """Vraagt een uitsnede aan, met `geometry` (GeoJSON Polygon of MultiPolygon) of `bbox` (west, zuid, oost, noord),
    beide in lon/lat WGS84. Precies één van de twee. Een weigering komt als ApiError met `code` TE_GROOT (details
    `geschat_gb` en `max_gb`), BEZET (`retry_after_s`), BUITEN_NEDERLAND of ONGELDIG."""
    if (geometry is None) == (bbox is None):
        raise ValueError("geef precies één van geometry en bbox op")
    body: dict = {"variant": variant, "stap_m": step_m}
    if geometry is not None:
        body["geometry"] = geometry
    else:
        assert bbox is not None
        if len(bbox) != 4 or not all(math.isfinite(w) for w in bbox):
            raise ValueError("bbox is (west, zuid, oost, noord) in graden")
        body["bbox"] = list(bbox)
    antwoord, data = client.post_json(f"{config.RASTER_URL}/v1/ahn/uitsnede", body)
    if antwoord.status != 202 or not isinstance(data, dict) or not isinstance(data.get("url"), str) or not data["url"]:
        raise ApiError(antwoord.status, None, onverwacht_antwoord(antwoord.status))
    if not veilige_link(data["url"]):  # de link volgen we straks, dus alleen over https
        raise ApiError(antwoord.status, None, onverwacht_antwoord(antwoord.status))
    schatting = data.get("geschat_gb")
    verloopt = data.get("verloopt")
    return Cutout(
        url=data["url"],
        estimated_gb=float(schatting)
        if isinstance(schatting, (int, float)) and not isinstance(schatting, bool)
        else 0.0,
        expires=verloopt if isinstance(verloopt, str) else "",
    )


def poll_cutout(client: ApiClient, url: str) -> bytes | int:
    """Vraagt de link van een uitsnede om het resultaat. Geeft de GeoTIFF, of het aantal seconden tot de volgende
    poging (de uitsnede wordt nog gemaakt). De link is de autorisatie: er gaat nooit een `Authorization` mee, ook
    niet als de link naar een andere host wijst. 404 (verlopen of al opgehaald) en een mislukte uitsnede komen als
    ApiError."""
    antwoord = client.get_bytes(url, auth=False)
    if antwoord.status == 202:
        return _wacht(antwoord)
    if antwoord.status == 200 and antwoord.body:
        return antwoord.body
    raise ApiError(antwoord.status, None, onverwacht_antwoord(antwoord.status))


def poll_cutout_to_file(
    client: ApiClient, url: str, path: Path, *, geannuleerd: Callable[[], bool] | None = None
) -> int | None:
    """Als `poll_cutout`, maar de GeoTIFF gaat in stukken naar `path` en niet door het geheugen. Geeft het aantal
    seconden tot de volgende poging (202) of None (200: `path` is dan de volledige GeoTIFF).

    Een 200 verbruikt de link, dus er is maar één GET: het transport kijkt bij het binnenkomen van de kopregels naar
    de status en schrijft alleen bij 200 naar `path`; een 202 of een fout blijft klein in het lichaam van het
    antwoord en raakt `path` niet."""
    antwoord = client.download(url, path, auth=False, geannuleerd=geannuleerd)
    if antwoord.status == 202:
        return _wacht(antwoord)
    if antwoord.status == 200 and os.path.exists(path) and os.path.getsize(path) > 0:
        return None
    try:
        os.unlink(path)
    except OSError:
        pass
    raise ApiError(antwoord.status, None, onverwacht_antwoord(antwoord.status))


def _wacht(antwoord) -> int:
    wacht = antwoord.headers.get("retry-after", "").strip()
    seconden = int(wacht) if wacht.isdigit() else STANDAARD_WACHT_S
    return min(max(seconden, 1), MAX_WACHT_S)
