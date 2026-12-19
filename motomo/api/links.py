# SPDX-License-Identifier: GPL-2.0-or-later
"""Welke links uit een antwoord de plugin volgt of toont. Importeert bewust niets uit qgis."""

from __future__ import annotations

import re
import unicodedata
from urllib.parse import quote, urlsplit

from .. import config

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


# De lookbehind laat een reeks alleen op zijn begin proberen en de lengtes zijn begrensd: zonder die twee kost een
# lange tekst zonder `@` kwadratische tijd, op de hoofdthread.
E_MAIL = re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})+")


def _onzichtbaar(tekst: str) -> bool:
    """Opmaaktekens (Unicode-categorie Cf), zoals een richtingswissel: in een link verbergen ze waar hij heen gaat."""
    return any(unicodedata.category(teken) == "Cf" for teken in tekst)


def aanklikbare_link(url: str) -> bool:
    """Wat de plugin in een tekst uit de dienst aanklikbaar maakt: https met een host, of mailto naar één adres
    zonder verdere velden. Strenger dan `veilige_link`: ook geen http naar deze machine."""
    if _onzichtbaar(url):
        return False
    if url.startswith("mailto:"):
        return E_MAIL.fullmatch(url[len("mailto:") :]) is not None
    try:
        delen = urlsplit(url)
    except ValueError:
        return False
    # Geen gebruiker of wachtwoord: `https://motomo.nl@evil.example` gaat naar evil.example.
    return delen.scheme == "https" and bool(delen.hostname) and "@" not in delen.netloc


def entiteit_url(naam: str) -> str:
    """De entiteit in Mijn catalogus op motomo.nl, waar eigenaar of beheerder de aspecten kiest. Het oude adres stuurt
    door naar de entiteit bij de actieve organisatie (`mijn-data/entiteiten/[naam]` in de web-app)."""
    return f"{config.WEB_URL}/mijn-data/entiteiten/{quote(naam, safe='')}"


def abonnement_url() -> str:
    """De abonnementspagina; dezelfde die de dienst in zijn weigering noemt (`catalog-room-gate.ts:24`)."""
    return f"{config.WEB_URL}/abonnement"


def projecten_url() -> str:
    """Mijn projecten op motomo.nl: daar maak je een project."""
    return f"{config.WEB_URL}/mijn-data/projecten"
