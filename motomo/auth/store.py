# SPDX-License-Identifier: GPL-2.0-or-later
"""Bewaart de sessie (client_id, poort en refresh token) versleuteld in QgsAuthManager.
Nooit in QSettings, het projectbestand of een log."""

from __future__ import annotations

import json

from qgis.core import QgsApplication

from .oauth import OpslagFout

SLEUTEL = "motomo/sessie"
OPSLAAN_MISLUKT = "De motomo-sessie kon niet veilig worden bewaard. Is het hoofdwachtwoord van QGIS ingesteld?"


class SessionStoreError(OpslagFout):
    """De sessie kon niet in QgsAuthManager worden bewaard; de tekst is voor de gebruiker."""


class QgsAuthStore:
    """SessionStore op QgsAuthManager (versleuteld met het hoofdwachtwoord van QGIS)."""

    def load(self) -> dict | None:
        ruw = QgsApplication.authManager().authSetting(SLEUTEL, "", True)
        if not isinstance(ruw, str) or not ruw:
            return None
        try:
            data = json.loads(ruw)
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    def save(self, data: dict) -> None:
        if not QgsApplication.authManager().storeAuthSetting(SLEUTEL, json.dumps(data), True):
            raise SessionStoreError(OPSLAAN_MISLUKT)

    def clear(self) -> None:
        QgsApplication.authManager().removeAuthSetting(SLEUTEL)
