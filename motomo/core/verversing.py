# SPDX-License-Identifier: GPL-2.0-or-later
"""De verversing van een bron of entiteit (een ISO 8601-duur of `never`) als Nederlandse tekst.
Importeert bewust niets uit qgis."""

from __future__ import annotations

import re

_DUUR = re.compile(r"P([1-9][0-9]*)([DWMY])")
_VAST = {
    ("D", 1): "dagelijks",
    ("D", 7): "wekelijks",
    ("W", 1): "wekelijks",
    ("M", 1): "maandelijks",
    ("M", 3): "per kwartaal",
    ("M", 6): "halfjaarlijks",
    ("M", 12): "jaarlijks",
    ("Y", 1): "jaarlijks",
}
_EENHEID = {"D": "dagen", "W": "weken", "M": "maanden", "Y": "jaar"}


def verversing_label(waarde: str) -> str:
    """`P7D` → "wekelijks", `P3D` → "elke 3 dagen", `never` → "eenmalig"; wat niet te lezen is komt letterlijk terug."""
    if waarde == "never":
        return "eenmalig"
    treffer = _DUUR.fullmatch(waarde)
    if treffer is None:
        return waarde
    aantal, eenheid = int(treffer.group(1)), treffer.group(2)
    return _VAST.get((eenheid, aantal), f"elke {aantal} {_EENHEID[eenheid]}")
