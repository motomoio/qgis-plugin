#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Pakt de plugin als dist/motomo-<versie>.zip, met alleen de map motomo/ en daarin de LICENSE. De versie komt uit motomo/metadata.txt.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VERSIE="$(sed -n 's/^version=//p' "$ROOT/motomo/metadata.txt" | head -n 1)"
[ -n "$VERSIE" ] || { echo "geen version= in motomo/metadata.txt" >&2; exit 1; }

mkdir -p "$ROOT/dist"
ZIP="$ROOT/dist/motomo-$VERSIE.zip"
rm -f "$ZIP"
# plugins.qgis.org eist een LICENSE in de plugin-map; de bron staat in de repo-root, dus we pakken vanuit een tijdelijke kopie.
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
cp -R "$ROOT/motomo" "$STAGE/motomo"
cp "$ROOT/LICENSE" "$STAGE/motomo/LICENSE"
cd "$STAGE"
zip -r -q "$ZIP" motomo -x '*/__pycache__/*' '*.pyc' '*/.*'
echo "$ZIP"
