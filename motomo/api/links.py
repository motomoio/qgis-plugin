# SPDX-License-Identifier: GPL-2.0-or-later
"""Welke links uit een antwoord de plugin volgt of toont. Importeert bewust niets uit qgis."""

from __future__ import annotations

from urllib.parse import urlsplit

LOKAAL = ("127.0.0.1", "localhost")  # alleen voor tests en een lokale ontwikkelomgeving


def veilige_link(url: str) -> bool:
    """Alleen https met een host; http alleen naar deze machine."""
    try:
        delen = urlsplit(url)
    except ValueError:
        return False
    if delen.scheme == "https":
        return bool(delen.hostname)
    return delen.scheme == "http" and delen.hostname in LOKAAL
