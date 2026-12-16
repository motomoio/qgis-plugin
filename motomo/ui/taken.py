# SPDX-License-Identifier: GPL-2.0-or-later
"""Eén weg voor de taken van de tabbladen: elke aanroep loopt in een QgsTask, en een late terugroep raakt
nooit een widget aan nadat het tabblad is afgesloten of de taak is geannuleerd."""

from __future__ import annotations

from typing import Any, Callable

from qgis.core import QgsApplication, QgsTask


class TaakBeheer:
    """Start taken, houdt ze in leven tot ze klaar zijn en schermt hun terugroep af.

    `annuleer()` annuleert wat loopt en laat hun terugroep vervallen (het tabblad blijft bruikbaar);
    `sluit()` doet hetzelfde en laat daarna elke nieuwe terugroep vervallen (voor unload en verwijderen).
    """

    def __init__(self) -> None:
        self.taken: set[QgsTask] = set()
        self._generatie = 0
        self._gesloten = False

    @property
    def gesloten(self) -> bool:
        return self._gesloten

    def start(
        self, naam: str, werk: Callable[[QgsTask], Any], klaar: Callable[[BaseException | None, Any], None]
    ) -> QgsTask:
        """`werk` draait in een werkthread; `klaar(fout, resultaat)` op de hoofdthread, tenzij de taak is
        geannuleerd of het beheer is gesloten. `resultaat` is None bij een afgebroken taak."""
        if self._gesloten:
            raise RuntimeError("TaakBeheer is gesloten")
        generatie = self._generatie

        def afgerond(fout: BaseException | None, resultaat: Any = None) -> None:
            self.taken.discard(taak)
            if self._gesloten or generatie != self._generatie:
                return
            klaar(fout, resultaat)

        taak = QgsTask.fromFunction(naam, werk, on_finished=afgerond)
        self.taken.add(taak)
        QgsApplication.taskManager().addTask(taak)
        return taak

    def annuleer(self) -> None:
        self._generatie += 1
        for taak in list(self.taken):
            taak.cancel()

    def sluit(self) -> None:
        self._gesloten = True
        self.annuleer()
