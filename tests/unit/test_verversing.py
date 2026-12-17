# SPDX-License-Identifier: GPL-2.0-or-later
import pytest

from motomo.core.verversing import verversing_label


@pytest.mark.parametrize(
    "iso, tekst",
    [
        ("P1D", "dagelijks"),
        ("P7D", "wekelijks"),
        ("P3D", "elke 3 dagen"),
        ("P1W", "wekelijks"),
        ("P2W", "elke 2 weken"),
        ("P1M", "maandelijks"),
        ("P3M", "per kwartaal"),
        ("P6M", "halfjaarlijks"),
        ("P2M", "elke 2 maanden"),
        ("P12M", "jaarlijks"),
        ("P1Y", "jaarlijks"),
        ("P5Y", "elke 5 jaar"),
        ("never", "eenmalig"),
    ],
)
def test_iso_duren_en_never_worden_nederlands(iso, tekst):
    assert verversing_label(iso) == tekst


@pytest.mark.parametrize("iso", ["P1Y6M", "PT1H", "P0D", "wekelijks", "P", ""])
def test_wat_niet_te_lezen_is_komt_letterlijk(iso):
    assert verversing_label(iso) == iso
