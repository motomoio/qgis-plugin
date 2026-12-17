# SPDX-License-Identifier: GPL-2.0-or-later
"""Vat de uitvoer van meet.sh samen als tekst: python3 scripts/meting/samenvatting.py <uitmap>"""

import json
import sys
from pathlib import Path


def lees(pad):
    try:
        return json.loads(pad.read_text())
    except (OSError, ValueError):
        return None


def tls(d):
    for pad in sorted(d.glob("tls-*.json")):
        uit = lees(pad)
        print(f"  {pad.stem}: " + ("GEEN UITVOER" if uit is None else f"libpq={uit.get('libpq_psycopg2')}"))
        for k, v in (uit or {}).items():
            if isinstance(v, dict):
                fout = (
                    "" if v["geldig"] else " | " + " / ".join(m.replace("\n", " ")[:150] for m in v.get("log", [])[:1])
                )
                print(f"    {k}: geldig={v['geldig']} features={v.get('features')}{fout}")


def overname(d):
    for pad in sorted(d.glob("overname-*.json")):
        uit = lees(pad)
        if uit is None:
            print(f"  {pad.stem}: GEEN UITVOER")
            continue
        print(
            f"  {pad.stem}: meldingen_voor_authcfg={uit.get('postgis_meldingen_na_clone_voor_authcfg', '-')} "
            f"relaties={uit['relaties_hoofd']}/{uit['relaties_bron']} custom_order={uit['hoofd_has_custom_order']} "
            f"ww_in_project={uit['wachtwoord_in_opgeslagen_project']}"
        )
        print(f"    volgorde hoofd={uit['hoofd_layer_order']}")
        print(f"    volgorde bron ={uit['bron_layer_order']}")
        print(f"    boom={[(r.get('groep') or r.get('laag')) for r in uit['boom']]}")
        for naam, la in uit["lagen"].items():
            print(
                f"    {naam}: geldig={la['geldig']} f={la.get('features')} "
                f"r={la['renderer']}/{la['verwacht_renderer']} regels={la.get('regels', '-')} "
                f"stijlen={la['stijlen']}/{la['verwacht_stijlen']} cur={la['huidige_stijl']} "
                f"subset={la['subset']!r} authcfg={la['authcfg_in_bron']} login={la['user_of_password_in_bron']} "
                f"widgets={la.get('editor_widgets')}"
            )


for d in sorted(p for p in Path(sys.argv[1]).iterdir() if p.is_dir() and p.name[0].isdigit()):
    print(f"== {d.name}")
    print("  " + (d / "libpq.txt").read_text().replace("\n", "\n  ") if (d / "libpq.txt").exists() else "")
    tls(d)
    overname(d)
