#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Een PostGIS met TLS in de QGIS-container zelf, voor tests/qgis/test_herverbinden.py in CI (job `herverbinden`).
#   MOTOMO_TEST_PG_WACHTWOORD=<wegwerp> MOTOMO_TEST_PG_BEHEER=<wegwerp> MOTOMO_TEST_PG_SCHRIJVER=<wegwerp> \
#     scripts/ci/postgis-tls.sh
# Als root, in qgis/qgis (Ubuntu): PostgreSQL 18 en PostGIS uit apt (geen extra image), een eigen CA waarvan de
# server een certificaat voor `localhost` krijgt, die CA in de systeemopslag (zoals meet-herverbinden.sh), en de
# database `klant` met de tabellen van het referentieproject en een login `meting` die alleen leest. Ook de stijlopslag
# (`stijlen.sql`) met de logins `vuller` (zet de stijlen van motomo erin) en `schrijver` (een collega met schrijfrecht),
# voor tests/qgis/test_eigen_stijl.py. En `gemengd` (gemengde en gebogen geometrie, twee geometriekolommen) en `verboden`
# (geen leesrecht), voor tests/qgis/test_offline_kopie_taak.py. Daarna:
#   MOTOMO_TEST_PG=localhost python3 -m pytest tests/qgis/test_herverbinden.py
set -euo pipefail

: "${MOTOMO_TEST_PG_WACHTWOORD:?}" "${MOTOMO_TEST_PG_BEHEER:?}" "${MOTOMO_TEST_PG_SCHRIJVER:?}"
HIER=$(cd "$(dirname "$0")" && pwd)
BIN=/usr/lib/postgresql/18/bin
DATA=/var/lib/motomo-ci-pg
CERTS=/etc/motomo-ci-pg

# Geen standaardcluster van het pakket: deze server draait op 5432.
mkdir -p /etc/postgresql-common
echo "create_main_cluster = false" >/etc/postgresql-common/createcluster.conf
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq --no-install-recommends -o Dpkg::Options::=--force-confold \
  postgresql-18 postgresql-18-postgis-3 >/dev/null

mkdir -p "$CERTS"
openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj "/CN=motomo-ci CA" \
  -keyout "$CERTS/ca.key" -out "$CERTS/ca.crt" 2>/dev/null
openssl req -newkey rsa:2048 -nodes -subj "/CN=localhost" -keyout "$CERTS/server.key" -out "$CERTS/server.csr" 2>/dev/null
printf 'subjectAltName=DNS:localhost\n' >"$CERTS/san.ext"
openssl x509 -req -in "$CERTS/server.csr" -CA "$CERTS/ca.crt" -CAkey "$CERTS/ca.key" -CAcreateserial -days 2 \
  -extfile "$CERTS/san.ext" -out "$CERTS/server.crt" 2>/dev/null
chown postgres "$CERTS/server.key" "$CERTS/server.crt"
chmod 600 "$CERTS/server.key"
cp "$CERTS/ca.crt" /usr/local/share/ca-certificates/motomo-ci.crt
update-ca-certificates >/dev/null 2>&1

mkdir -p "$DATA"
chown postgres "$DATA"
printf '%s\n' "$MOTOMO_TEST_PG_BEHEER" >"$DATA.pw"
chown postgres "$DATA.pw"
su postgres -c "$BIN/initdb -D $DATA -U postgres --auth-local=trust --auth-host=scram-sha-256 --pwfile=$DATA.pw" >/dev/null
rm -f "$DATA.pw"
su postgres -c "$BIN/pg_ctl -D $DATA -l $DATA/server.log -w start -o \"-c ssl=on -c ssl_cert_file=$CERTS/server.crt \
  -c ssl_key_file=$CERTS/server.key -c listen_addresses=localhost -c unix_socket_directories=/tmp\"" >/dev/null

psql() { su postgres -c "$BIN/psql -h /tmp -v ON_ERROR_STOP=1 -q $*"; }
psql "-d postgres -c \"CREATE DATABASE klant\""
psql "-d klant" <<SQL
CREATE EXTENSION postgis;
CREATE ROLE meting LOGIN PASSWORD '$MOTOMO_TEST_PG_WACHTWOORD';
CREATE SCHEMA motomo_data;
CREATE TABLE motomo_data.perceel (identificatie text PRIMARY KEY, gemeente text, geometry geometry(Polygon, 4326));
CREATE TABLE motomo_data.meetpunt (identificatie text PRIMARY KEY, soort text, geometry geometry(Point, 4326));
CREATE TABLE motomo_data.perceel__eigendom (identificatie text, volgnummer integer, aard text, PRIMARY KEY (identificatie, volgnummer));
CREATE TABLE motomo_data.gemengd (id text PRIMARY KEY, soorten text[], details jsonb, geometrie geometry(Geometry, 4326),
  hulplijn geometry(Geometry, 4326));
INSERT INTO motomo_data.perceel VALUES
  ('p1', 'Utrecht', ST_GeomFromText('POLYGON((5.12 52.09, 5.1201 52.09, 5.1201 52.0901, 5.12 52.0901, 5.12 52.09))', 4326));
INSERT INTO motomo_data.meetpunt VALUES ('m1', 'peil', 'SRID=4326;POINT(5.12005 52.09005)'), ('m2', 'anders', 'SRID=4326;POINT(5.1201 52.0901)');
INSERT INTO motomo_data.perceel__eigendom VALUES ('p1', 1, '2'), ('p1', 2, '10');
INSERT INTO motomo_data.gemengd VALUES
  ('vlak', ARRAY['wonen', 'met, komma'], '{"b": {"c": null}}', 'SRID=4326;POLYGON((5.1 52.1, 5.102 52.1, 5.102 52.1002, 5.1 52.1))',
   'SRID=4326;LINESTRING(5.1 52.1, 5.102 52.1)'),
  ('boogvlak', NULL, NULL,
   'SRID=4326;CURVEPOLYGON(COMPOUNDCURVE(CIRCULARSTRING(5.1 52.1, 5.101 52.101, 5.102 52.1), (5.102 52.1, 5.1 52.1)))', NULL),
  ('multilijn', ARRAY['x'], '[1]', 'SRID=4326;MULTICURVE((5.1 52.1, 5.102 52.1), CIRCULARSTRING(5.1 52.1, 5.101 52.101, 5.102 52.1))',
   'SRID=4326;CIRCULARSTRING(5.1 52.1, 5.101 52.101, 5.102 52.1)'),
  ('leeg', NULL, NULL, NULL, NULL);
GRANT USAGE ON SCHEMA motomo_data TO meting;
GRANT SELECT ON ALL TABLES IN SCHEMA motomo_data TO meting;
SQL
# De stijlopslag komt via stdin: de gebruiker postgres hoeft de map van de repo niet te kunnen lezen.
psql "-d klant" <"$HIER/stijlen.sql"
psql "-d klant" <<SQL
CREATE ROLE motomo_schrijven;
GRANT USAGE ON SCHEMA motomo_stijlen TO motomo_schrijven, meting;
GRANT SELECT, INSERT, UPDATE, DELETE ON motomo_stijlen.layer_styles, public.layer_styles TO motomo_schrijven;
GRANT USAGE ON SEQUENCE motomo_stijlen.layer_styles_id_seq TO motomo_schrijven;
CREATE ROLE vuller LOGIN PASSWORD '$MOTOMO_TEST_PG_BEHEER' IN ROLE motomo_schrijven;
CREATE ROLE schrijver LOGIN PASSWORD '$MOTOMO_TEST_PG_SCHRIJVER' IN ROLE motomo_schrijven;
GRANT USAGE ON SCHEMA motomo_data TO schrijver;
GRANT SELECT ON ALL TABLES IN SCHEMA motomo_data TO schrijver;
GRANT SELECT ON motomo_stijlen.layer_styles, public.layer_styles TO meting;
-- Na de GRANT's hierboven: deze tabel mag de login meting niet lezen.
CREATE TABLE motomo_data.verboden (id integer PRIMARY KEY);
SQL
echo "PostGIS met TLS draait op localhost:5432"
