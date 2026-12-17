# SPDX-License-Identifier: GPL-2.0-or-later
"""De netwerkcache van QGIS: waar hij staat en het opruimen van wat een oudere versie van de plugin erin liet.

Versie 0.1.0 liet antwoorden (met het databasewachtwoord) en op Qt6 ook verzoeken (met het access token) in de
schijfcache staan. De transport doet dat niet meer; bij het laden halen we wat er nog van motomo staat weg, en
alleen dat: de rest van de cache is van de gebruiker.
"""

from __future__ import annotations

import os

from qgis.core import Qgis, QgsMessageLog, QgsNetworkAccessManager, QgsSettings
from qgis.PyQt.QtCore import QStandardPaths, QUrl
from qgis.PyQt.QtNetwork import QNetworkDiskCache


def cachemap() -> str:
    """De map van de schijfcache, zoals `QgsNetworkAccessManager.setupDefaultProxyAndCache` hem kiest."""
    map_ = QgsSettings().value("cache/directory", "") or ""
    return map_ or QStandardPaths.writableLocation(QStandardPaths.StandardLocation.CacheLocation)


def _herkomst(url: QUrl) -> tuple[str, str, int]:
    standaard = 443 if url.scheme() == "https" else 80
    return url.scheme().lower(), url.host().lower(), url.port(standaard)


def ruim_cache_op(basissen: list[str]) -> int:
    """Verwijdert uit de schijfcache van QGIS elk item met dezelfde herkomst (schema, host, poort) als een van
    `basissen`, en geeft het aantal. Een fout hier breekt het laden van de plugin niet.

    QNetworkDiskCache kan zijn items niet opsommen: we lopen de bestanden in de cachemap langs, lezen per bestand de
    URL met `fileMetaData` en verwijderen via `cache.remove(url)`, zodat de boekhouding van de cache klopt. Blijft
    het bestand toch staan, dan halen we het zelf weg."""
    cache = QgsNetworkAccessManager.instance().cache()
    if not isinstance(cache, QNetworkDiskCache):
        return 0
    map_ = cachemap()
    if not map_ or not os.path.isdir(map_):
        return 0
    herkomsten = {_herkomst(QUrl(basis)) for basis in basissen}
    weg = 0
    try:
        for wortel, _, bestanden in os.walk(map_):
            for naam in bestanden:
                pad = os.path.join(wortel, naam)
                meta = cache.fileMetaData(pad)
                if not meta.isValid() or _herkomst(meta.url()) not in herkomsten:
                    continue
                cache.remove(meta.url())
                if os.path.exists(pad):
                    os.unlink(pad)
                weg += 1
    except OSError as fout:
        QgsMessageLog.logMessage(
            f"De netwerkcache opruimen is niet gelukt: {fout.strerror or fout}", "motomo", Qgis.MessageLevel.Warning
        )
    return weg
