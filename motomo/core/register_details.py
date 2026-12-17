# SPDX-License-Identifier: GPL-2.0-or-later
"""De details van een record uit het register als regels tekst, en tekst uit de dienst als veilige HTML.
Importeert bewust niets uit qgis."""

from __future__ import annotations

import html
import re

from ..api.links import E_MAIL, aanklikbare_link
from ..api.records import Record
from .verversing import verversing_label

ZACHT = "​"  # een breekpunt zonder teken: een lang woord of een lange link mag over twee regels
_LANG_WOORD = 40
_STUK = 20
MAX_TEKST = 10_000  # per veld; een langere tekst wordt afgekapt met "…"

LICENTIES = {
    "CC0-1.0": "Creative Commons Zero, publiek domein",
    "CC-BY-4.0": "Creative Commons Naamsvermelding 4.0",
    "CC-BY-SA-4.0": "Creative Commons Naamsvermelding-GelijkDelen 4.0",
    "ODbL-1.0": "Open Database License 1.0",
    "PDDL-1.0": "Open Data Commons Public Domain Dedication and License 1.0",
}
ROLLEN = (("custodian", "Bronhouder"), ("owner", "Eigenaar"), ("distributor", "Verstrekker"))
ACTUALITEIT = {"kwartaal": "per kwartaal"}
MAANDEN = (
    "januari",
    "februari",
    "maart",
    "april",
    "mei",
    "juni",
    "juli",
    "augustus",
    "september",
    "oktober",
    "november",
    "december",
)
_DATUM = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
_LANG = re.compile(r"\S{" + str(_LANG_WOORD + 1) + ",}")
_LINK = re.compile(r"(https://[^\s<>\"']+)|(" + E_MAIL.pattern + ")")
_SLOT = ".,;:!?)]}"  # een leesteken direct na een link hoort bij de zin, niet bij de link


def licentie_tekst(code: str | None, rechten: str | None) -> str | None:
    """Een bekende SPDX-code leesbaar met de code erbij; bij `other` de tekst uit `rights`."""
    if code is None or code.lower() == "other":
        return rechten
    for spdx, naam in LICENTIES.items():
        if spdx.lower() == code.lower():
            return f"{naam} ({spdx})"
    return code


def _sinds(waarde: str) -> str:
    """`2020` blijft `2020`, `2020-03-01` wordt `1 maart 2020`; een andere vorm blijft staan."""
    datum = _DATUM.fullmatch(waarde)
    if datum is None or not 1 <= int(datum.group(2)) <= 12:
        return waarde
    return f"{int(datum.group(3))} {MAANDEN[int(datum.group(2)) - 1]} {datum.group(1)}"


def _historie(record: Record) -> str | None:
    if record.history == "geen" or record.history_since is None:
        return record.history
    sinds = "sinds " + _sinds(record.history_since)
    return sinds if record.history is None else f"{record.history} {sinds}"


def regels(record: Record) -> list[tuple[str, str]]:
    """(label, waarde) in vaste volgorde; de beschrijving zonder label. Een veld zonder waarde valt weg."""
    uit: list[tuple[str, str | None]] = [("", record.description.strip() or None)]
    uit.append(("Licentie", licentie_tekst(record.license, record.rights)))
    if record.license is not None and record.license.lower() != "other":
        uit.append(("Rechten", record.rights))
    for rol, label in ROLLEN:
        namen = [c.organization for c in record.contacts if rol in c.roles]
        uit.append((label, ", ".join(namen) or None))
    uit.append(("Thema's", ", ".join(record.themes) or None))
    if record.update_frequency:
        uit.append(("Verversing bij de bron", verversing_label(record.update_frequency)))
    if record.actuality:
        uit.append(("Actualiteit bij motomo", ACTUALITEIT.get(record.actuality, record.actuality)))
    uit.append(("Historie", _historie(record)))
    uit.append(("Dekking", record.coverage))
    return [(label, waarde) for label, waarde in uit if waarde]


def _breek(tekst: str) -> str:
    """Zet in een woord van meer dan 40 tekens om de 20 tekens een onzichtbaar breekpunt."""

    def woord(treffer: re.Match) -> str:
        w = treffer.group(0)
        return ZACHT.join(w[i : i + _STUK] for i in range(0, len(w), _STUK))

    return _LANG.sub(woord, tekst)


def _zonder_slot(link: str) -> str:
    """Haalt leestekens aan het eind weg; een `)` blijft als de link zelf een `(` heeft (`…/wiki/Foo_(bar)`)."""
    while link and link[-1] in _SLOT and not (link[-1] == ")" and "(" in link):
        link = link[:-1]
    return link


def _platte_tekst(tekst: str) -> str:
    return html.escape(_breek(tekst)).replace("\n", "<br>")


def tekst_html(tekst: str) -> str:
    """Tekst uit de dienst als HTML zonder links: geëscapet, met breekpunten en afgekapt zoals `als_html`."""
    afgekapt = len(tekst) > MAX_TEKST
    return _platte_tekst(tekst[:MAX_TEKST]) + ("…" if afgekapt else "")


def als_html(tekst: str) -> str:
    """Tekst uit de dienst als HTML voor een QLabel: alles geëscapet, alleen https-links en e-mailadressen
    worden een link (`aanklikbare_link`), regeleinden blijven staan. Een te lange tekst wordt afgekapt; een
    link of adres dat tot die grens loopt kan doorgesneden zijn en blijft platte tekst."""
    afgekapt = len(tekst) > MAX_TEKST
    tekst = tekst[:MAX_TEKST]
    stukken: list[str] = []
    positie = 0
    for treffer in _LINK.finditer(tekst):
        gevonden = treffer.group(0)
        if treffer.group(1):
            gevonden = _zonder_slot(gevonden)
            href = gevonden
        else:
            href = "mailto:" + gevonden
        if not gevonden or not aanklikbare_link(href) or (afgekapt and treffer.end() == len(tekst)):
            continue
        begin = treffer.start()
        stukken.append(_platte_tekst(tekst[positie:begin]))
        stukken.append(f'<a href="{html.escape(href)}">{_platte_tekst(gevonden)}</a>')
        positie = begin + len(gevonden)
    stukken.append(_platte_tekst(tekst[positie:]))
    return "".join(stukken) + ("…" if afgekapt else "")
