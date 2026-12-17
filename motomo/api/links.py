# SPDX-License-Identifier: GPL-2.0-or-later
"""Welke links uit een antwoord de plugin volgt of toont. Importeert bewust niets uit qgis."""

from __future__ import annotations

import re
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


E_MAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")


def aanklikbare_link(url: str) -> bool:
    """Wat de plugin in een tekst uit de dienst aanklikbaar maakt: https met een host, of mailto naar één adres
    zonder verdere velden. Strenger dan `veilige_link`: ook geen http naar deze machine."""
    if url.startswith("mailto:"):
        return E_MAIL.fullmatch(url[len("mailto:") :]) is not None
    try:
        delen = urlsplit(url)
    except ValueError:
        return False
    return delen.scheme == "https" and bool(delen.hostname)
