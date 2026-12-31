# SPDX-License-Identifier: GPL-2.0-or-later
"""De stand van een offline kopie (#4839): vergelijken met de catalogus, zonder QGIS."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta, timezone

import pytest

from motomo.api.catalog import Aspect, Entity, TableState
from motomo.core.offline_stand import (
    ACTUEEL,
    MOMENTOPNAME,
    NIET_BESCHIKBAAR,
    ONBEKEND,
    VEROUDERD,
    BronNu,
    Kopie,
    OfflineLaag,
    bronnen_nu,
    oudste,
    standen,
    tijd_tekst,
    vergelijk,
)

T1, T2 = "2026-12-29T10:00:00.000Z", "2026-12-30T10:00:00.000Z"


def kopie(bijgewerkt=T1, tabel="pand", kolom="geometrie"):
    return Kopie(tabel, kolom, "2026-12-30T12:00:00Z", bijgewerkt, 5)


def nu(bijgewerkt=T1, direct=False, uitsnedes=False):
    return BronNu(bijgewerkt, direct, uitsnedes)


def test_vergelijk():
    assert vergelijk(kopie(), nu(T1)) == ACTUEEL
    assert vergelijk(kopie(), nu("2026-12-29T11:00:00+01:00")) == ACTUEEL  # hetzelfde moment, anders geschreven
    assert vergelijk(kopie(), nu(T2)) == VEROUDERD


@pytest.mark.parametrize(
    "in_kopie, van_nu",
    [
        (None, T2),
        (T1, None),
        (T2, T1),
        ("gisteren", T2),
        (T1, "straks"),
        ("2026-12-29T10:00:00", T2),
        ("2026-12-29T10:00:00", "2026-12-29T10:00:00"),  # twee tijden zonder zone zeggen ook niets
    ],
)
def test_zonder_twee_bruikbare_tijdstempels_is_het_onbekend(in_kopie, van_nu):
    assert vergelijk(kopie(in_kopie), nu(van_nu)) == ONBEKEND


def test_direct_is_een_momentopname_en_nooit_verouderd():
    for in_kopie, van_nu in ((T1, T2), (T1, T1), (None, T2), (T1, None)):
        assert vergelijk(kopie(in_kopie), nu(van_nu, direct=True)) == MOMENTOPNAME


def test_met_uitsnedes_nooit_actueel():
    """Een uitsnede laadt op haar eigen ritme in de tabel van de entiteit; `updatedAt` telt dat niet mee."""
    assert vergelijk(kopie(), nu(T1, uitsnedes=True)) == ONBEKEND
    assert vergelijk(kopie(), nu(T2, uitsnedes=True)) == VEROUDERD
    assert vergelijk(kopie(), nu(T1, direct=True, uitsnedes=True)) == MOMENTOPNAME
    assert vergelijk(kopie(), nu(T1, uitsnedes=True), leesbaar=False) == NIET_BESCHIKBAAR


def test_uitsnedes_gelden_voor_de_tabel_van_de_entiteit_en_niet_voor_haar_aspecten():
    stand = TableState(filled=True, updated_at=T1, rows=1, failed=False)
    gebruik = Aspect("gebruik", None, "pand__gebruik", stand, refresh="monthly")
    pand = Entity("pand", None, None, "pand", stand, (gebruik,), (), refresh="monthly", uitsnedes=True)
    lagen = [OfflineLaag("a", "A", kopie()), OfflineLaag("b", "B", kopie(tabel="pand__gebruik"))]
    assert standen(lagen, bronnen_nu([pand])) == {"a": ONBEKEND, "b": ACTUEEL}


def test_weg_of_onleesbaar_gaat_voor_alles():
    assert vergelijk(kopie(), None) == NIET_BESCHIKBAAR
    assert vergelijk(kopie(), nu(direct=True), leesbaar=False) == NIET_BESCHIKBAAR
    assert vergelijk(None, nu()) == ONBEKEND


def test_standen_per_laag():
    lagen = [
        OfflineLaag("a", "A", kopie()),
        OfflineLaag("b", "B", kopie(tabel="weg")),
        OfflineLaag("c", "C", kopie(kolom="hulplijn")),
        OfflineLaag("d", "D", None),
    ]
    assert standen(lagen, {"pand": nu(T2)}, {("pand", "hulplijn")}) == {
        "a": VEROUDERD,
        "b": NIET_BESCHIKBAAR,
        "c": NIET_BESCHIKBAAR,
        "d": ONBEKEND,
    }


def test_bronnen_nu():
    def stand(bijgewerkt):
        return TableState(filled=True, updated_at=bijgewerkt, rows=1, failed=False)

    def entiteit(table, state, refresh, aspects=()):
        return Entity("pand", None, None, table, state, aspects, (), refresh=refresh)

    gebruik = Aspect("gebruik", None, "pand__gebruik", stand(T2), refresh="direct")
    zonder_tabel = Aspect("kaal", None, None, None)
    bronnen = bronnen_nu(
        [
            entiteit("pand", stand(T1), "monthly", (gebruik, zonder_tabel)),
            entiteit(None, stand(T1), "daily"),
            entiteit("perceel", None, None),
        ]
    )
    assert bronnen == {
        "pand": BronNu(T1, False),
        "pand__gebruik": BronNu(T2, True),
        "perceel": BronNu(None, False),
    }


def test_tijd_tekst():
    assert tijd_tekst("2026-12-30T12:05:00Z", timezone(timedelta(hours=1))) == "30-12-2026 13:05"
    assert tijd_tekst("geen tijd") == "onbekend"
    assert tijd_tekst("2026-12-30T12:05:00") == "onbekend"
    assert tijd_tekst("9999-12-31T23:59:00Z", timezone(timedelta(hours=1))) == "onbekend"


def test_oudste():
    vroeg = replace(kopie(), gekopieerd_op="2026-12-01T00:00:00Z")
    kapot = replace(kopie(), gekopieerd_op="x")
    zonder_zone = replace(kopie(), gekopieerd_op="2026-11-01T00:00:00")
    lagen = [OfflineLaag(str(i), "L", k) for i, k in enumerate((kopie(), vroeg, kapot, zonder_zone, None))]
    assert oudste(lagen) == vroeg.gekopieerd_op
    assert oudste([]) is None
