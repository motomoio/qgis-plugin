# SPDX-License-Identifier: GPL-2.0-or-later
"""De stand van de vulling van een tabel als korte tekst. Importeert bewust niets uit qgis."""

from __future__ import annotations

from ..api.catalog import TableState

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
