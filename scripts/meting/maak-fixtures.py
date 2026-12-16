# SPDX-License-Identifier: GPL-2.0-or-later
"""Maakt de testfixtures `tests/qgis/fixtures/*.qgz` uit de projectfixtures van motomoio/core.

    python3 scripts/meting/maak-fixtures.py <core-checkout>

Leest `stack/lib/styles/src/project/__fixtures__/{referentie-4.4,zonder-when}.qgs` uit de checkout en pakt elk in
zoals `packProject` in core: een zip met alleen `motomo.qgs`, zonder compressie, met de vaste datum 1980-01-01.
De commit van core staat in docs/METING.md; draai het opnieuw als de fixtures in core wijzigen.
"""

import sys
import zipfile
from pathlib import Path

BRONNEN = ("referentie-4.4", "zonder-when")


def pak_in(qgs: bytes, doel: Path) -> None:
    info = zipfile.ZipInfo("motomo.qgs", date_time=(1980, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_STORED
    with zipfile.ZipFile(doel, "w") as zip_:
        zip_.writestr(info, qgs)


def main() -> None:
    core = Path(sys.argv[1])
    map_ = core / "stack/lib/styles/src/project/__fixtures__"
    doelmap = Path(__file__).resolve().parents[2] / "tests/qgis/fixtures"
    doelmap.mkdir(parents=True, exist_ok=True)
    for naam in BRONNEN:
        pak_in((map_ / f"{naam}.qgs").read_bytes(), doelmap / f"{naam}.qgz")
        print(doelmap / f"{naam}.qgz")


if __name__ == "__main__":
    main()
