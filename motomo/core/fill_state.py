# SPDX-License-Identifier: GPL-2.0-or-later
"""De stand van de vulling van een tabel als korte tekst. Importeert bewust niets uit qgis."""

from __future__ import annotations

from ..api.catalog import Entity, TableState

STIL = {
    "database-stopped": "database staat uit",
    "database-not-ready": "database start op",
    "database-failed": "database heeft een storing",
    "no-layers": "geen lagen",
    "shape-missing": "gebied ontbreekt",
    "layer-invalid": "laag ongeldig",
    "password-missing": "wachtwoord ontbreekt",
}


def fill_label(state: TableState | None) -> tuple[str, str]:
    """(tekst, soort) met soort een van ok, bezig, wacht, stil, fout of leeg; de eerste regel die geldt."""
    if state is None:
        return ("nog geen tabel", "leeg")
    if state.failed:
        return ("fout bij het vullen", "fout")
    if state.idle:
        return ("staat stil: " + STIL.get(state.idle, state.idle), "stil")
    if state.update == "running":
        return ("werkt bij…", "bezig")
    if state.update in ("pending", "waiting"):
        return ("wacht op vulling", "wacht")
    if state.filled:
        if state.rows is None:
            return ("gevuld", "ok")
        aantal = f"{state.rows:,}".replace(",", ".")
        return (f"gevuld, {aantal} rijen", "ok")
    return ("vult nog", "bezig")


def klare_tabellen(entiteit: Entity | None) -> tuple[str, ...]:
    """De tabellen van een entiteit die gevuld zijn: haar eigen tabel en de gevulde aspecttabellen. Leeg zolang de
    tabel van de entiteit zelf niet gevuld is ("Toevoegen" bij één entiteit, nooit een laag op een lege tabel)."""
    if entiteit is None or not entiteit.table or fill_label(entiteit.state)[1] != "ok":
        return ()
    aspecten = (a.table for a in entiteit.aspects if a.table and fill_label(a.state)[1] == "ok")
    return (entiteit.table, *aspecten)
