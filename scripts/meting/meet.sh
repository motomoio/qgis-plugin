#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Meting voor Task 7 (Zet op in QGIS): laag-overname en TLS in qgis/qgis:3.44.16 en 4.4.0. Draaien vanuit de repo:
#   scripts/meting/meet.sh <uitmap>
# Zet een PostGIS neer met een servercertificaat van een eigen CA (alleen in deze meting), met de tabellen van de
# fixtures in de databases `klant` (referentie-4.4) en `o'brien` (zonder-when), en een login `meting` die alleen leest.
# Per QGIS-versie: meet-tls.py met en zonder de CA in de systeemopslag van de container, en meet-overname.py per weg,
# offline (onbereikbare host) en online (deze PostGIS, verify-full). Uitkomst als JSON-regels in <uitmap>/.
# Containers en netwerk heten motomo-qgis-meting-*; alleen die worden opgeruimd.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
UIT="$(mkdir -p "$1" && cd "$1" && pwd)"
NET="motomo-qgis-meting-net"
PG="motomo-qgis-meting-pg"
WACHTWOORD="meting-$RANDOM-$RANDOM"   # alleen voor deze wegwerpdatabase

opruimen() {
  docker rm -f "$PG" >/dev/null 2>&1 || true
  docker network rm "$NET" >/dev/null 2>&1 || true
}
trap opruimen EXIT
opruimen

# -- eigen CA en servercertificaat ----------------------------------------------------------------------------
CA="$UIT/ca"
mkdir -p "$CA"
openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj "/CN=motomo-qgis-meting CA" \
  -keyout "$CA/ca.key" -out "$CA/ca.crt" 2>/dev/null
openssl req -newkey rsa:2048 -nodes -subj "/CN=$PG" -keyout "$CA/server.key" -out "$CA/server.csr" 2>/dev/null
printf 'subjectAltName=DNS:%s\n' "$PG" >"$CA/san.ext"
openssl x509 -req -in "$CA/server.csr" -CA "$CA/ca.crt" -CAkey "$CA/ca.key" -CAcreateserial -days 2 \
  -extfile "$CA/san.ext" -out "$CA/server.crt" 2>/dev/null

# -- PostGIS met TLS ------------------------------------------------------------------------------------------
docker network create "$NET" >/dev/null
docker run -d --name "$PG" --network "$NET" --platform linux/amd64 -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=klant \
  -v "$CA:/certs:ro" --entrypoint bash postgis/postgis:18-3.6 -c '
    install -o postgres -m 600 /certs/server.key /etc/server.key
    install -o postgres -m 644 /certs/server.crt /etc/server.crt
    exec docker-entrypoint.sh postgres -c ssl=on -c ssl_cert_file=/etc/server.crt -c ssl_key_file=/etc/server.key \
      -c log_connections=on' >/dev/null
until docker exec "$PG" psql -h 127.0.0.1 -U postgres -d klant -c 'SELECT 1' >/dev/null 2>&1; do sleep 1; done

sql() { docker exec -i "$PG" psql -v ON_ERROR_STOP=1 -q -U postgres "$@"; }
sql -d klant -c "CREATE ROLE meting LOGIN PASSWORD '$WACHTWOORD'"
sql -d klant -c "CREATE DATABASE \"o'brien\""
sql -d klant <<'SQL'
CREATE SCHEMA motomo_data;
CREATE TABLE motomo_data.perceel (identificatie text PRIMARY KEY, gemeente text, geometry geometry(Polygon, 4326));
CREATE TABLE motomo_data.meetpunt (identificatie text PRIMARY KEY, soort text, geometry geometry(Point, 4326));
CREATE TABLE motomo_data.perceel__eigendom (identificatie text, volgnummer integer, aard text, PRIMARY KEY (identificatie, volgnummer));
INSERT INTO motomo_data.perceel VALUES
  ('p1', 'Utrecht', ST_GeomFromText('POLYGON((5.12 52.09, 5.1201 52.09, 5.1201 52.0901, 5.12 52.0901, 5.12 52.09))', 4326));
INSERT INTO motomo_data.meetpunt VALUES ('m1', 'peil', 'SRID=4326;POINT(5.12005 52.09005)'), ('m2', 'anders', 'SRID=4326;POINT(5.1201 52.0901)');
INSERT INTO motomo_data.perceel__eigendom VALUES ('p1', 1, '2'), ('p1', 2, '10');
GRANT USAGE ON SCHEMA motomo_data TO meting;
GRANT SELECT ON ALL TABLES IN SCHEMA motomo_data TO meting;
SQL
sql -d "o'brien" <<'SQL'
CREATE EXTENSION postgis;
CREATE SCHEMA motomo_data;
CREATE TABLE motomo_data.meetpunt (identificatie text PRIMARY KEY, geometrie geometry(MultiPoint, 4326));
CREATE TABLE motomo_data.perceel (identificatie text, volgnummer integer, geometry geometry(Point, 4326),
  begrenzing geometry(MultiPolygon, 4326), PRIMARY KEY (identificatie, volgnummer));
CREATE TABLE motomo_data.pand_actueel (identificatie text PRIMARY KEY, status text, geometrie geometry(MultiPolygon, 4326));
CREATE TABLE motomo_data.bgt_wegdeel (identificatie text PRIMARY KEY, geometrie geometry(MultiPolygon, 4326));
CREATE TABLE motomo_data."Wijk ""Oost""" (id integer PRIMARY KEY, "Geom" geometry(Polygon, 4326));
CREATE TABLE motomo_data.perceel__eigendom (identificatie text, volgnummer integer, aard text, PRIMARY KEY (identificatie, volgnummer));
CREATE TABLE motomo_data.pand_actueel__gebruik (identificatie text PRIMARY KEY, gebruik text);
CREATE TABLE motomo_data.wijk__x (identificatie text, volgnummer integer, PRIMARY KEY (identificatie, volgnummer));
INSERT INTO motomo_data.bgt_wegdeel VALUES
  ('w1', 'SRID=4326;MULTIPOLYGON(((5.1 52.1, 5.102 52.1, 5.102 52.1002, 5.1 52.1002, 5.1 52.1)))'),
  ('w3', 'SRID=4326;MULTIPOLYGON(((5.1 52.1, 5.102 52.1, 5.102 52.1002, 5.1 52.1002, 5.1 52.1)))');
INSERT INTO motomo_data.pand_actueel VALUES ('b1', 'Pand in gebruik',
  'SRID=4326;MULTIPOLYGON(((5.1 52.1, 5.1005 52.1, 5.1005 52.1005, 5.1 52.1005, 5.1 52.1)))');
GRANT USAGE ON SCHEMA motomo_data TO meting;
GRANT SELECT ON ALL TABLES IN SCHEMA motomo_data TO meting;
SQL

qgis() {  # qgis <versie> <met-ca: ja|nee> <commando...>
  local versie="$1" ca="$2"; shift 2
  local zet_ca=":"
  [ "$ca" = ja ] && zet_ca="cp /ca/ca.crt /usr/local/share/ca-certificates/motomo-qgis-meting.crt && update-ca-certificates >/dev/null 2>&1"
  docker run --rm --network "$NET" --platform linux/amd64 -e QT_QPA_PLATFORM=offscreen \
    -e MEET_GEBRUIKER=meting -e MEET_WACHTWOORD="$WACHTWOORD" \
    -v "$REPO/scripts/meting:/m:ro" -v "$REPO/tests/qgis/fixtures:/fx:ro" -v "$CA/ca.crt:/ca/ca.crt:ro" \
    "qgis/qgis:$versie" bash -c "$zet_ca && $*"
}

for versie in 3.44.16 4.4.0; do
  d="$UIT/$versie"
  mkdir -p "$d"
  qgis "$versie" nee 'dpkg-query -W -f="\${Package} \${Version}\n" "libpq*"; ls -l /usr/lib/x86_64-linux-gnu/libpq.so.5; ldd /usr/lib/libqgis_core.so.* | grep -i pq' >"$d/libpq.txt" 2>&1 || true
  for volgorde in alleen-authcfg alleen-login eerst-zonder meteen-env; do
    for ca in ja nee; do
      qgis "$versie" "$ca" python3 /m/meet-tls.py "$PG" klant "$volgorde" 2>"$d/tls-$volgorde-ca-$ca.log" | grep '^{' >"$d/tls-$volgorde-ca-$ca.json" || true
    done
  done
  for fixture in zonder-when referentie-4.4; do
    for weg in clone clone-na-patch qlr; do
      qgis "$versie" ja "PGSSLROOTCERT=system python3 /m/meet-overname.py /fx/$fixture.qgz $PG verify-full $weg" \
        2>"$d/overname-online-$fixture-$weg.log" | grep '^{' >"$d/overname-online-$fixture-$weg.json" || true
      qgis "$versie" nee python3 /m/meet-overname.py "/fx/$fixture.qgz" motomo-qgis-meting-geen verify-full "$weg" \
        2>"$d/overname-offline-$fixture-$weg.log" | grep '^{' >"$d/overname-offline-$fixture-$weg.json" || true
    done
  done
  echo "QGIS $versie klaar: $d"
done
