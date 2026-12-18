# SPDX-License-Identifier: GPL-2.0-or-later
import pytest

from motomo.api.catalog import TableState
from motomo.core.fill_state import fill_label


def state(**kw):
    basis = dict(filled=False, updated_at=None, rows=None, failed=False, update=None, idle=None)
    return TableState(**{**basis, **kw})


def test_geen_state_is_nog_geen_tabel():
    assert fill_label(None) == ("nog geen tabel", "leeg")


def test_mislukt_is_een_fout():
    assert fill_label(state(failed=True)) == ("fout bij het vullen", "fout")


@pytest.mark.parametrize(
    "idle, uitleg",
    [
        ("database-stopped", "database staat uit"),
        ("database-not-ready", "database start op"),
        ("database-failed", "database heeft een storing"),
        ("no-layers", "geen lagen"),
        ("shape-missing", "gebied ontbreekt"),
        ("layer-invalid", "laag ongeldig"),
        ("password-missing", "wachtwoord ontbreekt"),
    ],
)
def test_stilstand_geeft_de_uitleg(idle, uitleg):
    assert fill_label(state(idle=idle, filled=True, rows=3)) == ("staat stil: " + uitleg, "stil")


def test_een_onbekende_stilstand_wordt_letterlijk_getoond():
    assert fill_label(state(idle="iets-nieuws")) == ("staat stil: iets-nieuws", "stil")


def test_fout_wint_van_stilstand():
    assert fill_label(state(failed=True, idle="no-layers")) == ("fout bij het vullen", "fout")


def test_stilstand_wint_van_bijwerken():
    assert fill_label(state(idle="database-stopped", update="running", filled=True))[1] == "stil"


def test_lege_stilstand_telt_niet():
    assert fill_label(state(idle="", filled=True, rows=2)) == ("gevuld, 2 rijen", "ok")


def test_bijwerken_is_bezig_ook_bij_een_gevulde_tabel():
    assert fill_label(state(filled=True, rows=10, update="running")) == ("werkt bij…", "bezig")


@pytest.mark.parametrize("update", ["pending", "waiting"])
def test_wachten_op_vulling(update):
    assert fill_label(state(update=update)) == ("wacht op vulling", "wacht")


def test_wachten_wint_van_gevuld():
    assert fill_label(state(filled=True, rows=5, update="waiting")) == ("wacht op vulling", "wacht")


def test_gevuld_met_rijen():
    assert fill_label(state(filled=True, rows=1234)) == ("gevuld, 1.234 rijen", "ok")


def test_gevuld_zonder_aantal():
    assert fill_label(state(filled=True)) == ("gevuld", "ok")


def test_anders_vult_het_nog():
    assert fill_label(state()) == ("vult nog", "bezig")


# -- klare tabellen: wat de knop "Toevoegen" van één entiteit mag neerzetten ---------------------------


def entiteit(table="pand", entity_state=None, aspects=()):
    from motomo.api.catalog import Entity

    return Entity("pand", "Pand", None, table, entity_state, tuple(aspects), ())


def aspect(table, aspect_state):
    from motomo.api.catalog import Aspect

    return Aspect("gebruik", "Gebruik", table, aspect_state)


def test_een_gevulde_entiteit_levert_haar_tabel_en_de_gevulde_aspecttabellen():
    from motomo.core.fill_state import klare_tabellen

    e = entiteit(
        entity_state=state(filled=True),
        aspects=[
            aspect("pand__gebruik", state(filled=True)),
            aspect("pand__fout", state(filled=True, failed=True)),
            aspect("pand__wacht", state(update="pending")),
            aspect(None, state(filled=True)),
        ],
    )
    assert klare_tabellen(e) == ("pand", "pand__gebruik")


@pytest.mark.parametrize(
    "entity_state",
    [None, state(update="pending"), state(update="running"), state(failed=True), state(), state(idle="no-layers")],
)
def test_een_entiteit_die_niet_gevuld_is_levert_niets_ook_niet_met_gevulde_aspecten(entity_state):
    from motomo.core.fill_state import klare_tabellen

    e = entiteit(entity_state=entity_state, aspects=[aspect("pand__gebruik", state(filled=True))])
    assert klare_tabellen(e) == ()


def test_zonder_entiteit_of_zonder_tabel_niets():
    from motomo.core.fill_state import klare_tabellen

    assert klare_tabellen(None) == ()
    assert klare_tabellen(entiteit(table=None, entity_state=state(filled=True))) == ()
