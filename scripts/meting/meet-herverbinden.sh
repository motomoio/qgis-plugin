#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Meting en test: lagen met sslmode=verify-full en authcfg na een verbroken verbinding (docs/METING.md, "TLS").
#   scripts/meting/meet-herverbinden.sh <uitmap> [meting|test|alles]     (standaard: alles)
# Zet drie PostGIS-servers neer in een eigen netwerk, alleen voor deze meting:
#   -pg      TLS met een certificaat van een eigen CA (die CA gaat in de systeemopslag van de QGIS-container),
#            databases zoals meet.sh (klant met perceel/meetpunt/perceel__eigendom), login `meting` die alleen leest
#   -vreemd  TLS met een certificaat van een CA die de container niet kent (voor sslmode=require van "de gebruiker")
#   -kaal    zonder TLS (voor sslmode=disable van "de gebruiker")
# meting: per QGIS-versie meet-herverbinden.py per weg (JSON-regels in <uitmap>/<versie>/).
# test:   per QGIS-versie pytest tests/qgis/test_herverbinden.py tegen -pg (uitvoer in <uitmap>/<versie>/pytest.txt).
# Containers en netwerk heten motomo-qgis-herverbind-*; alleen die worden opgeruimd.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
UIT="$(mkdir -p "$1" && cd "$1" && pwd)"
WAT="${2:-alles}"
NET="motomo-qgis-herverbind-net"
PG="motomo-qgis-herverbind-pg"
VREEMD="motomo-qgis-herverbind-vreemd"
KAAL="motomo-qgis-herverbind-kaal"
WACHTWOORD="meting-$RANDOM-$RANDOM"   # alleen voor deze wegwerpdatabases

opruimen() {
  docker rm -f "$PG" "$VREEMD" "$KAAL" >/dev/null 2>&1 || true
  docker network rm "$NET" >/dev/null 2>&1 || true
}
trap opruimen EXIT
opruimen

maak_ca() {  # maak_ca <map> <naam van de CA> <host>
  mkdir -p "$1"
  openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj "/CN=$2" -keyout "$1/ca.key" -out "$1/ca.crt" 2>/dev/null
  openssl req -newkey rsa:2048 -nodes -subj "/CN=$3" -keyout "$1/server.key" -out "$1/server.csr" 2>/dev/null
  printf 'subjectAltName=DNS:%s\n' "$3" >"$1/san.ext"
  openssl x509 -req -in "$1/server.csr" -CA "$1/ca.crt" -CAkey "$1/ca.key" -CAcreateserial -days 2 \
    -extfile "$1/san.ext" -out "$1/server.crt" 2>/dev/null
}
maak_ca "$UIT/ca" "motomo-qgis-meting CA" "$PG"
maak_ca "$UIT/vreemd" "onbekende CA" "$VREEMD"

docker network create "$NET" >/dev/null
start_pg() {  # start_pg <naam> <certmap of leeg voor zonder TLS>
  local ssl="-c ssl=off" mount=()
  if [ -n "$2" ]; then
    ssl="-c ssl=on -c ssl_cert_file=/etc/server.crt -c ssl_key_file=/etc/server.key"
    mount=(-v "$2:/certs:ro")
  fi
  docker run -d --name "$1" --network "$NET" --platform linux/amd64 -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=klant \
    ${mount[@]+"${mount[@]}"} --entrypoint bash postgis/postgis:18-3.6 -c "
      if [ -d /certs ]; then
        install -o postgres -m 600 /certs/server.key /etc/server.key
        install -o postgres -m 644 /certs/server.crt /etc/server.crt
      fi
      exec docker-entrypoint.sh postgres $ssl -c log_connections=on -c log_disconnections=on" >/dev/null
  until docker exec "$1" psql -h 127.0.0.1 -U postgres -d klant -c 'SELECT 1' >/dev/null 2>&1; do sleep 1; done
  docker exec -i "$1" psql -v ON_ERROR_STOP=1 -q -U postgres -d klant <<SQL
CREATE ROLE meting LOGIN PASSWORD '$WACHTWOORD';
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
}
start_pg "$PG" "$UIT/ca"
start_pg "$VREEMD" "$UIT/vreemd"
start_pg "$KAAL" ""

qgis() {  # qgis <versie> <commando...>; de CA van -pg in de systeemopslag, een eigen service in de systeembrede
  local versie="$1"; shift  # pg_service.conf van libpq (Debian/Ubuntu: /etc/postgresql-common) voor "de gebruiker"
  docker run --rm --network "$NET" --platform linux/amd64 -e QT_QPA_PLATFORM=offscreen -e PYTHONDONTWRITEBYTECODE=1 \
    -e MEET_WACHTWOORD="$WACHTWOORD" -e MEET_VREEMD="$VREEMD" -e MEET_KAAL="$KAAL" \
    -e MOTOMO_TEST_PG="$PG" -e MOTOMO_TEST_PG_WACHTWOORD="$WACHTWOORD" -e MOTOMO_TEST_PG_BEHEER=postgres \
    -v "$REPO:/w:ro" -v "$UIT/ca/ca.crt:/ca/ca.crt:ro" -w /w \
    "qgis/qgis:$versie" bash -c "
      cp /ca/ca.crt /usr/local/share/ca-certificates/motomo-qgis-meting.crt && update-ca-certificates >/dev/null 2>&1
      mkdir -p /etc/postgresql-common
      printf '[eigen-kaal]\nhost=$KAAL\nport=5432\ndbname=klant\nsslmode=disable\n' >/etc/postgresql-common/pg_service.conf
      $*"
}

for versie in 3.44.16 4.4.0; do
  d="$UIT/$versie"
  mkdir -p "$d"
  if [ "$WAT" != test ]; then
    for weg in authcfg system-in-bron bestand-in-bron service service-system andere andere-met-service andere-met-plugin; do
      qgis "$versie" "cd /tmp && python3 /w/scripts/meting/meet-herverbinden.py $PG $weg" 2>"$d/$weg.log" \
        | grep '^{' >"$d/$weg.json" || true
    done
  fi
  if [ "$WAT" != meting ]; then
    qgis "$versie" "python3 -m pytest -p no:cacheprovider -q tests/qgis/test_herverbinden.py" >"$d/pytest.txt" 2>&1 || true
    tail -n 3 "$d/pytest.txt"
  fi
  echo "QGIS $versie klaar: $d"
done
