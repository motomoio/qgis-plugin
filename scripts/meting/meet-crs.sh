#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Meting (Task 7, fix-ronde 2): het project-CRS na "Zet op in QGIS" in een echt gestarte QGIS (xvfb-run qgis --code).
#   scripts/meting/meet-crs.sh <uitmap> [qgis-versie ...]
# Zet een PostGIS zonder TLS neer onder de hostnaam van de fixture zonder-when (db.example), zodat de lagen geldig
# worden en QGIS geen inlogvenster opent. Per versie: meet-crs.py, uitkomst in <uitmap>/crs-<versie>.json.
# De varianten van meet-crs.py (MOTOMO_METING_OUDE_WEG, _GEDRAG, _GEEN_KEUZE) gaan mee uit de omgeving.
# Containers en netwerk heten motomo-qgis-meting-crs-*; alleen die worden opgeruimd.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
UIT="$(mkdir -p "$1" && cd "$1" && pwd)"
shift
VERSIES=("${@:-4.4.0}" ); [ $# -gt 0 ] || VERSIES=(4.4.0 3.44.16)
NET="motomo-qgis-meting-crs-net"
PG="motomo-qgis-meting-crs-pg"
WACHTWOORD="meting-$RANDOM-$RANDOM"   # alleen voor deze wegwerpdatabase

opruimen() {
  docker rm -f "$PG" >/dev/null 2>&1 || true
  docker network rm "$NET" >/dev/null 2>&1 || true
}
trap opruimen EXIT
opruimen

docker network create "$NET" >/dev/null
docker run -d --name "$PG" --network "$NET" --network-alias db.example --platform linux/amd64 \
  -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=postgres postgis/postgis:18-3.6 >/dev/null
until docker exec "$PG" psql -h 127.0.0.1 -U postgres -c 'SELECT 1' >/dev/null 2>&1; do sleep 1; done
sql() { docker exec -i "$PG" psql -v ON_ERROR_STOP=1 -q -U postgres "$@"; }
sql -c "CREATE ROLE meting LOGIN PASSWORD '$WACHTWOORD'"
sql -c "CREATE DATABASE \"o'brien\""
sql -d "o'brien" <<'SQL'
CREATE EXTENSION postgis;
CREATE SCHEMA motomo_data;
CREATE TABLE motomo_data.meetpunt (identificatie text PRIMARY KEY, geometrie geometry(MultiPoint, 4326));
CREATE TABLE motomo_data.perceel (identificatie text, volgnummer integer, geometry geometry(Point, 4326),
  begrenzing geometry(MultiPolygon, 4326), PRIMARY KEY (identificatie, volgnummer));
CREATE TABLE motomo_data.pand_actueel (identificatie text PRIMARY KEY, status text, geometrie geometry(MultiPolygon, 4326));
CREATE TABLE motomo_data.bgt_wegdeel (identificatie text PRIMARY KEY, geometrie geometry(MultiPolygon, 4326));
CREATE TABLE motomo_data."Wijk ""Oost""" (id integer PRIMARY KEY, "Geom" geometry(Polygon, 4326));
INSERT INTO motomo_data.pand_actueel VALUES ('b1', 'Pand in gebruik',
  'SRID=4326;MULTIPOLYGON(((5.1 52.1, 5.1005 52.1, 5.1005 52.1005, 5.1 52.1005, 5.1 52.1)))');
GRANT USAGE ON SCHEMA motomo_data TO meting;
GRANT SELECT ON ALL TABLES IN SCHEMA motomo_data TO meting;
SQL

for v in "${VERSIES[@]}"; do
  rm -f "$UIT/crs.json" "$UIT/spoor.txt"
  docker run --rm --network "$NET" --platform linux/amd64 -e MOTOMO_METING_WACHTWOORD="$WACHTWOORD" \
    -e MOTOMO_METING_GEDRAG="${MOTOMO_METING_GEDRAG:-}" -e MOTOMO_METING_GEEN_KEUZE="${MOTOMO_METING_GEEN_KEUZE:-}" \
    -e MOTOMO_METING_OUDE_WEG="${MOTOMO_METING_OUDE_WEG:-}" \
    -v "$REPO:/repo:ro" -v "$UIT:/uit" "qgis/qgis:$v" \
    timeout 120 xvfb-run -a qgis --nologo --noversioncheck --code /repo/scripts/meting/meet-crs.py >"$UIT/log-$v.txt" 2>&1 || true
  mv "$UIT/crs.json" "$UIT/crs-$v.json" 2>/dev/null || echo "geen uitkomst voor $v (zie $UIT/spoor.txt)"
  echo "== $v"; cat "$UIT/crs-$v.json" 2>/dev/null; echo
done
