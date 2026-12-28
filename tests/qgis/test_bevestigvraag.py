# SPDX-License-Identifier: GPL-2.0-or-later
"""De vraag vóór loskoppelen en vóór een gebied opslaan waarbij data verdwijnt: als hij verschijnt heeft Annuleren de
focus. Gemeten in QGIS 3.44 op macOS (2026-12-28): daar kreeg de uitvoerende knop de focus bij het tonen; spatie sloeg
dan het gebied op, en bij loskoppelen koppelden ook Return en Enter los. Offscreen op Linux geeft Qt de focus uit
zichzelf al aan Annuleren, in elke knoppenvolgorde. Daarom zetten de tests de focus vóór het tonen zelf op de
uitvoerende knop, zoals macOS dat doet: de vraag moet hem bij het verschijnen naar Annuleren halen."""

from __future__ import annotations

import time

import pytest
from qgis.PyQt.QtCore import QCoreApplication, QEvent, Qt
from qgis.PyQt.QtGui import QKeyEvent
from qgis.PyQt.QtWidgets import QApplication, QDialogButtonBox, QProxyStyle, QStyle, QWidget

from motomo.core.loskoppelen import Bevestiging
from motomo.ui.gebied_aanpassen_venster import ANNULEREN, TOCH_OPSLAAN, bevestig_venster
from motomo.ui.projects_tab import ANNULEER_LOS, BEVESTIG_LOS, los_venster

VOLGORDES = ["MacLayout", "WinLayout", "KdeLayout", "GnomeLayout"]
TOETSEN = [Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter]


def _getal(waarde) -> int:
    return int(getattr(waarde, "value", waarde))


class _Volgorde(QProxyStyle):
    """De stijl van het platform, met de knoppenvolgorde van een ander platform."""

    def __init__(self, volgorde: str):
        super().__init__()
        self._volgorde = _getal(getattr(QDialogButtonBox.ButtonLayout, volgorde))

    def styleHint(self, hint, option=None, widget=None, returnData=None):
        if hint == QStyle.StyleHint.SH_DialogButtonLayout:
            return self._volgorde
        return super().styleHint(hint, option, widget, returnData)


def _gebied(ouder):
    box, doen = bevestig_venster(ouder, "Gebied van Alpha aanpassen?")
    return box, doen, TOCH_OPSLAAN, ANNULEREN


def _los(ouder):
    box, doen = los_venster(ouder, Bevestiging("Pand loskoppelen van Alpha?", "Pand (pand) verdwijnt.", True))
    return box, doen, BEVESTIG_LOS, ANNULEER_LOS


def pomp(voorwaarde, seconden=10):
    einde = time.monotonic() + seconden
    while time.monotonic() < einde:
        QCoreApplication.processEvents()
        if voorwaarde():
            return
        time.sleep(0.01)
    raise AssertionError("voorwaarde niet bereikt")


def druk(widget, toets):
    for soort in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
        QCoreApplication.sendEvent(widget, QKeyEvent(soort, toets, Qt.KeyboardModifier.NoModifier))


def knop(box, tekst):
    [gevonden] = [k for k in box.buttons() if k.text() == tekst]
    return gevonden


@pytest.fixture
def ouder():
    venster = QWidget()
    venster.show()
    yield venster
    venster.close()
    venster.deleteLater()


def _open(maak, ouder, volgorde):
    box, doen, doen_tekst, annuleer_tekst = maak(ouder)
    rij = box.findChild(QDialogButtonBox)
    stijl = _Volgorde(volgorde)
    stijl.setParent(box)  # setStyle neemt de stijl niet over: zonder ouder ruimt Python hem op
    rij.setStyle(stijl)
    gekozen = []
    box.buttonClicked.connect(gekozen.append)
    doen.setFocus()  # wat macOS bij het tonen doet
    box.open()
    box.activateWindow()
    pomp(lambda: QApplication.focusWidget() is not None and box.isAncestorOf(QApplication.focusWidget()))
    assert doen is knop(box, doen_tekst)
    return box, doen, knop(box, annuleer_tekst), gekozen


@pytest.mark.parametrize("maak", [_gebied, _los])
@pytest.mark.parametrize("volgorde", VOLGORDES)
def test_annuleren_heeft_de_focus_als_de_vraag_verschijnt(maak, volgorde, ouder):
    box, doen, annuleren, _ = _open(maak, ouder, volgorde)
    assert QApplication.focusWidget() is annuleren
    assert box.defaultButton() is annuleren and box.escapeButton() is annuleren
    assert not doen.isDefault() and not doen.autoDefault()
    box.reject()


@pytest.mark.parametrize("maak", [_gebied, _los])
@pytest.mark.parametrize("volgorde", VOLGORDES)
@pytest.mark.parametrize("toets", TOETSEN)
def test_een_toets_op_de_vraag_zoals_hij_verschijnt_kiest_annuleren(maak, volgorde, toets, ouder):
    box, _, annuleren, gekozen = _open(maak, ouder, volgorde)
    druk(QApplication.focusWidget(), toets)
    pomp(lambda: not box.isVisible())
    assert gekozen == [annuleren]


@pytest.mark.parametrize("maak", [_gebied, _los])
@pytest.mark.parametrize("toets", [Qt.Key.Key_Return, Qt.Key.Key_Enter])
def test_enter_met_de_focus_op_de_uitvoerende_knop_kiest_annuleren(maak, toets, ouder):
    box, doen, annuleren, gekozen = _open(maak, ouder, "MacLayout")
    doen.setFocus()
    pomp(lambda: QApplication.focusWidget() is doen)
    druk(doen, toets)
    pomp(lambda: not box.isVisible())
    assert gekozen == [annuleren]


@pytest.mark.parametrize("maak", [_gebied, _los])
def test_spatie_op_de_uitvoerende_knop_voert_uit_als_je_er_zelf_heen_gaat(maak, ouder):
    box, doen, _, gekozen = _open(maak, ouder, "MacLayout")
    doen.setFocus()
    pomp(lambda: QApplication.focusWidget() is doen)
    druk(doen, Qt.Key.Key_Space)
    pomp(lambda: not box.isVisible())
    assert gekozen == [doen]
