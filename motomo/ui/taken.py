# SPDX-License-Identifier: GPL-2.0-or-later
"""Eén weg voor de taken van de tabbladen: elke aanroep loopt in een QgsTask, en een late terugroep raakt
nooit een widget aan nadat het tabblad is afgesloten of zijn taken heeft geannuleerd (`annuleer`)."""

from __future__ import annotations

import time
from typing import Any, Callable

from qgis.core import QgsApplication, QgsTask

# Zo lang wacht `voeg_toe` hooguit tot een draad de taak oppakt. Gewoonlijk duurt dat minder dan een milliseconde;
# de grens geldt als alle draden van de taakbeheerder bezet zijn en de taak terecht in de rij blijft.
OPPAKKEN = 0.05


def voeg_toe(taak: QgsTask) -> None:
    """Geeft de taak aan de taakbeheerder van QGIS en wacht tot een draad hem heeft opgepakt, zonder events te
    verwerken.

    De taakbeheerder bewaart per taak het adres van de runnable die hij aan zijn draadpool gaf, ook nadat de pool
    die heeft weggegooid, en roept bij elke statuswijziging en bij het opruimen `QThreadPool::tryTake` aan met dat
    adres. Krijgt de runnable van een nieuwe taak hetzelfde adres, dan haalt QGIS die nieuwe taak uit de rij en start
    hij nooit (docs/METING.md, "Een taak die in de wachtrij blijft staan"). Dat gebeurt alleen op de hoofdthread en
    alleen zolang de taak nog in de rij staat. Daarom blijft de hoofdthread hier tot de taak loopt.
    """
    QgsApplication.taskManager().addTask(taak)
    einde = time.monotonic() + OPPAKKEN
    while taak.status() == QgsTask.TaskStatus.Queued and time.monotonic() < einde:
        time.sleep(0.0002)  # geeft de GIL vrij; `processEvents` zou de taakbeheerder juist laten opruimen


class TaakBeheer:
    """Start taken, houdt ze in leven tot ze klaar zijn en schermt hun terugroep af.

    `annuleer()` annuleert wat loopt en laat hun terugroep vervallen (het tabblad blijft bruikbaar);
    `sluit()` doet hetzelfde en laat daarna elke nieuwe terugroep vervallen (voor unload en verwijderen).
    """

    def __init__(self) -> None:
        self.taken: set[QgsTask] = set()
        self._blijvend: set[QgsTask] = set()
        self._generatie = 0
        self._gesloten = False
        self._bij_annuleren: list[Callable[[], None]] = []

    @property
    def gesloten(self) -> bool:
        return self._gesloten

    @property
    def generatie(self) -> int:
        """Telt `annuleer()`; wie zelf een terugroep bewaart (een open venster), vergelijkt hiermee."""
        return self._generatie

    def start(
        self, naam: str, werk: Callable[[QgsTask], Any], klaar: Callable[[BaseException | None, Any], None]
    ) -> QgsTask:
        """`werk` draait in een werkthread; `klaar(fout, resultaat)` op de hoofdthread, tenzij `annuleer()` of
        `sluit()` van dit beheer intussen liep. Wordt de taak zelf geannuleerd (bijvoorbeeld in de taakbeheerder van
        QGIS), dan komt `klaar` wel, met een fout en `resultaat` None."""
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
        voeg_toe(taak)
        return taak

    def start_taak(
        self, taak: QgsTask, klaar: Callable[[BaseException | None, Any], None], *, blijft_bij_annuleer: bool = False
    ) -> QgsTask:
        """Start een eigen QgsTask-subklasse met een `klaar`-attribuut: die roept de taak zelf aan als hij klaar is,
        met `(fout, resultaat)`. Met `blijft_bij_annuleer` overleeft de taak `annuleer()` (een lange taak die de
        gebruiker zelf in de taakbeheerder stopt); `sluit()` breekt hem wel af."""
        if self._gesloten:
            raise RuntimeError("TaakBeheer is gesloten")
        generatie = self._generatie

        def afgerond(fout: BaseException | None, resultaat: Any = None) -> None:
            self.taken.discard(taak)
            self._blijvend.discard(taak)
            if self._gesloten or (generatie != self._generatie and not blijft_bij_annuleer):
                return
            klaar(fout, resultaat)

        taak.klaar = afgerond  # type: ignore[attr-defined]
        self.taken.add(taak)
        if blijft_bij_annuleer:
            self._blijvend.add(taak)
        voeg_toe(taak)
        return taak

    def bij_annuleren(self, terug: Callable[[], None]) -> None:
        """`terug()` loopt bij elke `annuleer()` en `sluit()`, bijvoorbeeld om een open venster te sluiten."""
        self._bij_annuleren.append(terug)

    def annuleer(self) -> None:
        self._generatie += 1
        for taak in list(self.taken):
            if taak not in self._blijvend:
                taak.cancel()
        for terug in list(self._bij_annuleren):
            afgeschermd(terug)

    def sluit(self) -> None:
        self._gesloten = True
        self.annuleer()
        for taak in list(self._blijvend):
            taak.cancel()


def afgeschermd(terug: Callable[..., Any], *args: Any) -> None:
    """Roept `terug` aan; een fout erin stopt de rest niet. Gelogd als typenaam: de tekst kan een token bevatten."""
    try:
        terug(*args)
    except Exception as fout:
        from qgis.core import Qgis, QgsMessageLog

        QgsMessageLog.logMessage(f"terugroep mislukt: {type(fout).__name__}", "motomo", Qgis.MessageLevel.Warning)
