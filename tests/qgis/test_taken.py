# SPDX-License-Identifier: GPL-2.0-or-later
"""Een taak die `TaakBeheer` start, is door een draad opgepakt voordat de hoofdthread verder gaat.

De taakbeheerder van QGIS haalt een taak die nog in de rij van zijn draadpool staat soms zelf uit die rij: hij roept
`QThreadPool::tryTake` aan met het adres van een runnable die al is weggegooid, en de runnable van een nieuwe taak kan
dat adres hebben gekregen. De taak start dan nooit (docs/METING.md, "Een taak die in de wachtrij blijft staan").
`tryTake` loopt alleen op de hoofdthread, en een taak die al door een draad is opgepakt staat niet meer in de rij.
"""

import threading
import time

import pytest
from qgis.core import QgsApplication, QgsTask
from qgis.PyQt.QtCore import QCoreApplication

from motomo.ui import taken
from motomo.ui.taken import TaakBeheer

QUEUED, RUNNING = QgsTask.TaskStatus.Queued, QgsTask.TaskStatus.Running


def pomp(voorwaarde, seconden=60):
    einde = time.monotonic() + seconden
    while time.monotonic() < einde:
        QCoreApplication.processEvents()
        if voorwaarde():
            return
        time.sleep(0.005)
    raise AssertionError("voorwaarde niet bereikt")


@pytest.fixture
def door():
    """De taken van een test wachten hierop; na de test lopen ze uit."""
    signaal = threading.Event()
    yield signaal
    signaal.set()
    pomp(lambda: QgsApplication.taskManager().countActiveTasks() == 0)


class EigenTaak(QgsTask):
    def __init__(self, door):
        super().__init__("eigen taak")
        self.door = door

    def run(self):
        self.door.wait(60)
        return True

    def finished(self, gelukt):
        self.klaar(None, gelukt)


def test_start_keert_terug_met_een_opgepakte_taak(door):
    """Zonder dat de hoofdthread events verwerkt: daarin zou QGIS de taak uit de rij kunnen halen."""
    beheer, uit = TaakBeheer(), []
    for _ in range(20):  # één keer kan toeval zijn
        door.clear()
        taak = beheer.start("wacht", lambda _taak: door.wait(60) and (1,), lambda fout, r: uit.append(r))
        assert taak.status() == RUNNING
        door.set()
        pomp(lambda: not beheer.taken)
    assert uit == [(1,)] * 20


def test_een_taak_uit_de_afronding_van_de_vorige_is_opgepakt(door):
    """De plek waar het misging: `klaar` van de ene taak start de volgende."""
    beheer, standen, uit = TaakBeheer(), [], []

    def volgende(_fout, _resultaat):
        taak = beheer.start("tweede", lambda _taak: door.wait(60) and (2,), lambda fout, r: uit.append(r))
        standen.append(taak.status())

    for _ in range(20):
        door.clear()
        beheer.start("eerste", lambda _taak: (1,), volgende)
        pomp(lambda: len(standen) > len(uit))
        door.set()
        pomp(lambda: not beheer.taken)
    assert standen == [RUNNING] * 20 and uit == [(2,)] * 20


def test_start_taak_keert_terug_met_een_opgepakte_taak(door):
    beheer, uit = TaakBeheer(), []
    taak = EigenTaak(door)
    beheer.start_taak(taak, lambda fout, r: uit.append(r))
    assert taak.status() == RUNNING
    door.set()
    pomp(lambda: uit == [True])


def test_een_taak_in_de_wacht_houdt_de_hoofdthread_niet_op(door):
    beheer, taak = TaakBeheer(), EigenTaak(door)
    taak.hold()
    begin = time.monotonic()
    beheer.start_taak(taak, lambda fout, r: None)
    duur = time.monotonic() - begin
    taak.cancel()
    assert duur < taken.OPPAKKEN / 2


def test_een_volle_draadpool_houdt_de_hoofdthread_kort_op(door):
    """Is er geen draad vrij, dan blijft de taak terecht in de rij; het wachten heeft een grens."""
    beheer, uit = TaakBeheer(), []
    pool = QgsApplication.taskManager().threadPool()
    for _ in range(pool.maxThreadCount()):
        beheer.start("bezet", lambda _taak: door.wait(60) and (0,), lambda fout, r: None)
    begin = time.monotonic()
    taak = beheer.start("erbij", lambda _taak: (3,), lambda fout, r: uit.append(r))
    duur = time.monotonic() - begin
    assert taak.status() == QUEUED and taken.OPPAKKEN <= duur < taken.OPPAKKEN + 0.5
    door.set()
    pomp(lambda: uit == [(3,)])
