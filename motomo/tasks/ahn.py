# SPDX-License-Identifier: GPL-2.0-or-later
"""De AHN-uitsnede als QGIS-taak: aanvragen, pollen, de GeoTIFF wegschrijven en als rasterlaag laden.

Het netwerk en het schrijven lopen in de werkthread; de laag komt in `finished()` aan het project, op de
hoofdthread. De taak voegt alleen toe: een bestaand bestand wordt nooit overschreven en een laag van de
gebruiker blijft staan."""

from __future__ import annotations

import os
import tempfile
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Literal, TypeVar

from qgis.core import QgsProject, QgsRasterLayer, QgsTask
from qgis.PyQt.QtCore import pyqtSignal

from ..api import catalog, raster
from ..api.client import ApiClient
from ..api.errors import ApiError
from ..api.transport import SchrijfFout

T = TypeVar("T")

MAX_BEZET_HERHALINGEN = 3  # na een 503 hoogstens drie keer opnieuw, met de Retry-After van de dienst
STANDAARD_BEZET_WACHT_S = 10
MAX_POLL_S = 30 * 60  # de dienst geeft een warp 5 minuten; daarna houden wij het voor gezien
SLAAP_STAP_S = 0.5  # zo vaak kijken we tijdens het wachten of de gebruiker annuleert

TIJDSLIMIET = "TIJDSLIMIET"
TIJDSLIMIET_TEKST = "De uitsnede is niet op tijd klaar gekomen. Probeer het later opnieuw of kies een grotere stap."
GEEN_GEBIED = "Dit project heeft geen gebied; kies het kaartbeeld."
MAP_ONTBREEKT = "De map om de uitsnede in te bewaren bestaat niet."


class UitsnedeFout(Exception):
    """Een fout met een tekst voor de gebruiker (geen API-fout)."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message

    def __str__(self) -> str:
        return self.message


class _Geannuleerd(Exception):
    pass


def stap_tekst(step_m: float) -> str:
    """0.5 → "0.5", 1.0 → "1"."""
    return f"{step_m:g}"


def laagnaam(variant: str, step_m: float) -> str:
    return f"AHN {variant} {stap_tekst(step_m).replace('.', ',')} m"


class AhnTask(QgsTask):
    """Vraagt de uitsnede aan, pollt tot hij klaar is, schrijft `<map>/ahn-<variant>-<stap>m-<tijd>.tif` en laadt
    hem als laag `AHN <variant> <stap> m`.

    Het gebied is precies één van `geometry` (GeoJSON, lon/lat), `bbox` (west, zuid, oost, noord) of `project_id`
    (dan haalt de taak het gebied van het project zelf op).

    `aangevraagd(Cutout)` komt zodra de dienst de aanvraag aannam (op de hoofdthread). `klaar(fout, pad)` komt
    daarna één keer: `fout` is een uitzondering of None, `pad` het bestand. Een geannuleerde taak geeft (None, None).
    """

    aangevraagd = pyqtSignal(object)

    def __init__(
        self,
        client: ApiClient,
        *,
        variant: Literal["dtm", "dsm"],
        step_m: float,
        folder: Path | str,
        geometry: dict | None = None,
        bbox: tuple[float, float, float, float] | None = None,
        project_id: str | None = None,
        max_wacht_s: float = MAX_POLL_S,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = datetime.now,
    ):
        if sum(x is not None for x in (geometry, bbox, project_id)) != 1:
            raise ValueError("geef precies één van geometry, bbox en project_id op")
        super().__init__(f"motomo: {laagnaam(variant, step_m)}")
        self._client = client
        self._variant = variant
        self._step_m = step_m
        self._folder = Path(folder)
        self._geometry = geometry
        self._bbox = bbox
        self._project_id = project_id
        self._max_wacht_s = max_wacht_s
        self._sleep = sleep
        self._monotonic = monotonic
        self._now = now
        self.klaar: Callable[[BaseException | None, Path | None], None] | None = None
        self.fout: BaseException | None = None
        self.pad: Path | None = None

    # -- werkthread --------------------------------------------------------------------------------------

    def run(self) -> bool:
        try:
            if not self._folder.is_dir():
                raise UitsnedeFout(MAP_ONTBREEKT)
            geometry = self._geometry
            if self._project_id is not None:
                geometry = catalog.project_shape(self._client, self._project_id)
                if geometry is None:
                    raise UitsnedeFout(GEEN_GEBIED)
            if self.isCanceled():
                raise _Geannuleerd
            cutout = self._herhaal_bij_bezet(
                lambda: raster.request_cutout(
                    self._client, variant=self._variant, step_m=self._step_m, geometry=geometry, bbox=self._bbox
                ),
                [0],
            )
            if self.isCanceled():
                raise _Geannuleerd
            self.aangevraagd.emit(cutout)
            tijdelijk = self._tijdelijk_bestand()
            try:
                self._ophalen(cutout, tijdelijk)
                if self.isCanceled():
                    raise _Geannuleerd
                self.pad = self._hernoem(tijdelijk)
            finally:
                try:
                    os.unlink(tijdelijk)  # na een geslaagde hernoeming is er niets meer te ruimen
                except OSError:
                    pass
            return True
        except _Geannuleerd:
            return False
        except Exception as fout:  # noqa: BLE001 - elke fout wordt een melding, nooit een traceback in QGIS
            if self.isCanceled():  # een afgebroken download of aanvraag is geen fout voor de gebruiker
                return False
            self.fout = fout
            return False

    def _herhaal_bij_bezet(self, aanroep: Callable[[], T], herhalingen: list[int]) -> T:
        """Een 503 (BEZET, of een proxy die overbelast is) wachten we af; `herhalingen` telt over de hele fase,
        zodat een dienst die bezet blijft binnen drie herhalingen een melding geeft."""
        while True:
            try:
                return aanroep()
            except ApiError as fout:
                if fout.status != 503 or herhalingen[0] >= MAX_BEZET_HERHALINGEN:
                    raise
                herhalingen[0] += 1
                self._wacht(fout.retry_after_s or STANDAARD_BEZET_WACHT_S)

    def _ophalen(self, cutout: raster.Cutout, tijdelijk: Path) -> None:
        """Pollt tot de GeoTIFF in `tijdelijk` staat. Elke poll is één GET: een 200 verbruikt de link, dus die
        stroomt meteen naar het bestand (zie raster.poll_cutout_to_file)."""
        begin = self._monotonic()
        herhalingen = [0]
        while True:
            if self.isCanceled():
                raise _Geannuleerd
            try:
                antwoord = self._herhaal_bij_bezet(
                    lambda: raster.poll_cutout_to_file(
                        self._client, cutout.url, tijdelijk, geannuleerd=self.isCanceled
                    ),
                    herhalingen,
                )
            except SchrijfFout:
                raise UitsnedeFout(
                    f"De uitsnede kon niet worden opgeslagen in {self._folder}. "
                    "Is er genoeg schijfruimte en mag je daar schrijven?"
                ) from None
            if antwoord is None:
                return
            if self._monotonic() - begin + antwoord > self._max_wacht_s:
                raise ApiError(0, TIJDSLIMIET, TIJDSLIMIET_TEKST)
            self._wacht(antwoord)

    def _wacht(self, seconden: float) -> None:
        """Slaapt in stukjes en stopt zodra er is geannuleerd (dan: _Geannuleerd)."""
        seconden = min(max(seconden, 1), raster.MAX_WACHT_S)
        over = float(seconden)
        while over > 0:
            if self.isCanceled():
                raise _Geannuleerd
            stap = min(SLAAP_STAP_S, over)
            self._sleep(stap)
            over -= stap
        if self.isCanceled():
            raise _Geannuleerd

    def _tijdelijk_bestand(self) -> Path:
        """Een eigen tijdelijke naam in de doelmap: wat daar niet door onszelf is hernoemd, ruimen we op."""
        try:
            fd, naam = tempfile.mkstemp(dir=self._folder, prefix=".ahn-", suffix=".part")
        except OSError as fout:
            raise UitsnedeFout(f"In {self._folder} schrijven is mislukt: {fout.strerror or fout}.") from None
        os.close(fd)
        return Path(naam)

    def _hernoem(self, tijdelijk: Path) -> Path:
        tijd = self._now().strftime("%Y%m%d-%H%M%S")
        basis = f"ahn-{self._variant}-{stap_tekst(self._step_m)}m-{tijd}"
        doel = self._folder / f"{basis}.tif"
        teller = 1
        while doel.exists():
            teller += 1
            doel = self._folder / f"{basis}-{teller}.tif"
        try:
            os.rename(tijdelijk, doel)
        except OSError as fout:
            raise UitsnedeFout(f"De uitsnede opslaan in {self._folder} is mislukt: {fout.strerror or fout}.") from None
        return doel

    # -- hoofdthread -------------------------------------------------------------------------------------

    def finished(self, result: bool) -> None:
        pad = self.pad if result else None
        if pad is not None:
            laag = QgsRasterLayer(str(pad), laagnaam(self._variant, self._step_m))
            if laag.isValid():
                QgsProject.instance().addMapLayer(laag)
            else:
                self.fout = UitsnedeFout(
                    f"De uitsnede is opgeslagen als {pad.name}, maar kon niet als laag geladen worden."
                )
        if self.klaar is not None:
            self.klaar(self.fout, pad)
