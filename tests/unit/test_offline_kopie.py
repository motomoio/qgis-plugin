# SPDX-License-Identifier: GPL-2.0-or-later
"""De offline map (#4838): tabelnamen, paden, tijdstempels en kolomsoorten."""

from __future__ import annotations

from motomo.core.offline_kopie import gpkg_tabel, paden, vroegste, wordt_tekst


def test_gpkg_tabel():
    assert gpkg_tabel("bgt_wegdeel", "geometrie") == "bgt_wegdeel"
    assert gpkg_tabel("bgt_wegdeel", "kruinlijn") == "bgt_wegdeel__kruinlijn"
    assert gpkg_tabel("perceel__eigendom", "") == "perceel__eigendom"


def test_paden_maakt_een_veilige_naam():
    p = paden("/thuis", "Wijk: Oost/West")
    assert p.map == "/thuis/Wijk_ Oost_West offline"
    assert p.qgz.endswith("/Wijk_ Oost_West.qgz") and p.gpkg.endswith("/Wijk_ Oost_West.gpkg")
    assert p.part == p.gpkg + ".part"
    assert paden("/thuis", "  ").map == "/thuis/motomo offline"


def test_vroegste():
    assert vroegste("2026-12-30T10:00:00.000Z", "2026-12-30T10:00:00.000Z") == "2026-12-30T10:00:00.000Z"
    assert vroegste("2026-12-30T10:00:00.000Z", "2026-12-30T11:00:00.000Z") == "2026-12-30T10:00:00.000Z"
    assert vroegste("2026-12-30T12:00:00+01:00", "2026-12-30T10:30:00Z") == "2026-12-30T10:30:00Z"
    assert vroegste(None, "2026-12-30T10:00:00Z") is None and vroegste("x", None) is None


def test_wordt_tekst():
    for t in ("text[]", "integer[]", "json", "jsonb", "uuid", "time without time zone", "interval"):
        assert wordt_tekst(t)
    for t in (
        "text",
        "integer",
        "bigint",
        "numeric",
        "boolean",
        "date",
        "timestamp with time zone",
        "double precision",
    ):
        assert not wordt_tekst(t)


def test_wordt_tekst_met_precisie():
    for t in ("time(3) without time zone", "time(0) with time zone", "interval(3)", "interval day to second"):
        assert wordt_tekst(t)
    for t in ("timestamp(3) with time zone", "numeric(10,2)", "character varying(20)"):
        assert not wordt_tekst(t)
