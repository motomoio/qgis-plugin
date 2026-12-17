# SPDX-License-Identifier: GPL-2.0-or-later
"""De wortelcertificaten waarmee de lagen van motomo de database controleren (`sslmode=verify-full`).

Gemeten in qgis/qgis 3.44.16 en 4.4.0 met libpq 18.6 (docs/METING.md, "TLS"):

- Een laag met `authcfg` (Basic) en `sslmode=verify-full` krijgt van QGIS zelf een `sslrootcert` en wordt geldig
  zonder omgevingsvariabele. Afgeleid uit de meldingen: de Basic-methode geeft de vertrouwde wortels van
  QgsAuthManager mee (de systeemwortels plus wat de gebruiker toevoegde).
- `PGSSLROOTCERT=system` in de omgeving werkt ook, maar laat daarna elke andere PostgreSQL-verbinding van de gebruiker
  met `sslmode` disable, allow of require mislukken ("weak sslmode ... may not be used with sslrootcert=system").
  Deze module zet hem daarom niet, en laat een waarde die de gebruiker zelf zette staan.

`ensure_tls_roots` is de plek waar later, als Windows of macOS de systeemwortels niet doorgeeft, een CA-bundel van de
plugin bij de vertrouwde wortels van QgsAuthManager komt; de aanroepers hoeven dan niet te veranderen.
"""

from __future__ import annotations

from qgis.core import Qgis, QgsApplication, QgsMessageLog

GEEN_WORTELS = (
    "QGIS kent geen vertrouwde wortelcertificaten; de lagen van motomo kunnen de database dan niet controleren."
)


def ensure_tls_roots() -> None:
    """Aanroepen in initGui, vóór de eerste verbinding. Wijzigt de omgeving niet (zie hierboven)."""
    if trusted_root_count() == 0:
        _log(GEEN_WORTELS)


def trusted_root_count() -> int:
    """Het aantal wortels dat de Basic-methode als `sslrootcert` meegeeft."""
    return len(QgsApplication.authManager().trustedCaCertsCache())


def _log(tekst: str) -> None:
    QgsMessageLog.logMessage(tekst, "motomo", Qgis.MessageLevel.Warning)
