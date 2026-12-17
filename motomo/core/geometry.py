# SPDX-License-Identifier: GPL-2.0-or-later
"""GeoJSON naar WKT voor het gebied van een project. Importeert bewust niets uit qgis."""

from __future__ import annotations

import math
from typing import Any


def _ring(punten: Any) -> str | None:
    if not isinstance(punten, list) or len(punten) < 4:
        return None
    delen = []
    for punt in punten:
        if not (isinstance(punt, list) and len(punt) >= 2):
            return None
        x, y = punt[0], punt[1]
        if any(isinstance(w, bool) or not isinstance(w, (int, float)) for w in (x, y)):
            return None
        if not (math.isfinite(x) and math.isfinite(y)):
            return None
        delen.append(f"{x:.15g} {y:.15g}")
    return "(" + ",".join(delen) + ")"


def _polygoon(ringen: Any) -> str | None:
    if not isinstance(ringen, list) or not ringen:
        return None
    delen = [_ring(r) for r in ringen]
    if any(d is None for d in delen):
        return None
    return "(" + ",".join(delen) + ")"  # type: ignore[arg-type]


def geojson_to_wkt(geometrie: Any) -> str | None:
    """Een Polygon of MultiPolygon als MULTIPOLYGON-WKT; None bij alles wat daar niet op lijkt."""
    if not isinstance(geometrie, dict):
        return None
    soort, coordinaten = geometrie.get("type"), geometrie.get("coordinates")
    if soort == "Polygon":
        polygonen = [coordinaten]
    elif soort == "MultiPolygon" and isinstance(coordinaten, list) and coordinaten:
        polygonen = coordinaten
    else:
        return None
    delen = [_polygoon(p) for p in polygonen]
    if any(d is None for d in delen):
        return None
    return "MULTIPOLYGON(" + ",".join(delen) + ")"  # type: ignore[arg-type]
