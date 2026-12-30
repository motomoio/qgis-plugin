#!/usr/bin/env bash
# Punt 4 van de meting voor stap 4 (motomoio/core#4837): wat doet QGIS met de wissel van de materializer, en andersom?
# Bootst na wat stack/apps/materializer/src/swap.ts van motomoio/core doet: een nieuwe versietabel bouwen, de serving
# view omzetten (switchServingView: lock_timeout 5 s, hoogstens drie pogingen) en de oude versie weggooien
# (dropOlderVersions). Tegen de eigen PostGIS met fixtures uit METING.md, nooit tegen een klantdatabase.
#
#   scripts/meting/meet-wissel.sh <python van QGIS> <uitmap> <lees|open|kopie> [<tabel>]
#
# lees:  QGIS leest de tabel een minuut lang (een cursor die open blijft).
# open:  de laag staat open in een project, maar er loopt geen leesvraag.
# kopie: QGIS kopieert de tabel naar een GeoPackage (meet-kopie.py kopie).
set -u
PY="$1" UIT="$2" HOUVAST="$3" TABEL="${4:-proef}"
HIER="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$UIT"
sql() { PGPASSWORD="$MEET_WACHTWOORD" psql -h "$MEET_HOST" -p "$MEET_POORT" -U "$MEET_GEBRUIKER" -d "$MEET_DB" -X -At "$@"; }
nu() { perl -MTime::HiRes=time -e 'printf "%.2f", time'; }
sinds() { perl -MTime::HiRes=time -e 'printf "%.1f", time - $ARGV[0]' "$1"; }
stand() {  # wat houden de andere sessies vast?
  sql -c "SELECT 'sessie', a.pid, a.application_name, a.state, coalesce(a.wait_event_type, '-'), round(extract(epoch FROM now() - a.xact_start)) || ' s in transactie', left(a.query, 70)
          FROM pg_stat_activity a WHERE a.datname = current_database() AND a.pid <> pg_backend_pid() AND a.xact_start IS NOT NULL" \
      -c "SELECT 'slot', l.pid, c.relname, l.mode, CASE WHEN l.granted THEN 'heeft' ELSE 'wacht' END FROM pg_locks l JOIN pg_class c ON c.oid = l.relation
          WHERE c.relname LIKE '${TABEL}%' AND c.relkind IN ('r', 'v') AND l.pid <> pg_backend_pid() ORDER BY 2, 3"
}
wissel() {  # switchServingView: één poging
  sql -v ON_ERROR_STOP=1 -c "BEGIN" -c "SET LOCAL lock_timeout = '5s'" -c "SAVEPOINT swap_view" \
    -c "CREATE OR REPLACE VIEW motomo_data.${TABEL} AS SELECT * FROM motomo_data.${TABEL}_v$1" -c "COMMIT" 2>&1 | grep -v '^\(BEGIN\|SET\|SAVEPOINT\|COMMIT\|CREATE VIEW\)$' | tr '\n' ' '
  return "${PIPESTATUS[0]}"
}
ronde() {  # drie pogingen, zoals MAX_SWITCH_ATTEMPTS
  local poging t lezer=""
  for poging in 1 2 3; do
    t=$(nu)
    if [ "$poging" = 2 ]; then  # wat merkt een nieuwe lezer terwijl de wissel op het slot wacht?
      ( sleep 1; t2=$(nu); n=$(sql -c "SELECT count(*) FROM motomo_data.${TABEL}"); echo "nieuwe lezer tijdens poging 2: $n rijen na $(sinds "$t2") s" ) &
      lezer=$!
    fi
    if fout=$(wissel "$1"); then echo "poging $poging: gelukt na $(sinds "$t") s"; [ -n "$lezer" ] && wait "$lezer"; return 0; fi
    echo "poging $poging: mislukt na $(sinds "$t") s: $fout"
    [ "$poging" = 1 ] && stand
  done
  [ -n "$lezer" ] && wait "$lezer"
  echo "ronde mislukt: de view wijst nog naar de oude versie"
  return 1
}

OUD=$(sql -c "SELECT substring(pg_get_viewdef('motomo_data.${TABEL}'::regclass) FROM '_v([0-9]+)')")
NIEUW=$((OUD + 1))
echo "== $("$PY" -c 'from qgis.core import Qgis; print(Qgis.QGIS_VERSION)' 2>/dev/null) houvast=$HOUVAST tabel=$TABEL v$OUD -> v$NIEUW"

case "$HOUVAST" in
  lees) "$PY" "$HIER/meet-kopie.py" lees "$TABEL" geometrie id 60 >"$UIT/wissel-$HOUVAST.out" 2>"$UIT/wissel-$HOUVAST.err" & ;;
  open) "$PY" "$HIER/meet-kopie.py" open "$TABEL" geometrie id 25 >"$UIT/wissel-$HOUVAST.out" 2>"$UIT/wissel-$HOUVAST.err" & ;;
  kopie) "$PY" "$HIER/meet-kopie.py" kopie "$TABEL" geometrie id "$UIT" >"$UIT/wissel-$HOUVAST.out" 2>"$UIT/wissel-$HOUVAST.err" & ;;
esac
QGIS=$!
if [ "$HOUVAST" = kopie ]; then sleep 3; else until grep -q lees-begonnen "$UIT/wissel-$HOUVAST.out" 2>/dev/null; do sleep 0.2; done; fi
echo "-- QGIS is bezig; stand in de database:"; stand

t=$(nu)
sql -q -c "CREATE TABLE motomo_data.${TABEL}_v${NIEUW} AS SELECT * FROM motomo_data.${TABEL}_v${OUD}" -c "ALTER TABLE motomo_data.${TABEL}_v${NIEUW} ADD PRIMARY KEY (id)"
echo "nieuwe versietabel gebouwd in $(sinds "$t") s (naast de lezer)"
if ! ronde "$NIEUW"; then
  wait "$QGIS"; echo "-- QGIS is klaar; volgende ronde:"
  ronde "$NIEUW"
fi
t=$(nu); sql -q -c "DROP TABLE motomo_data.${TABEL}_v${OUD}" 2>&1 | tr '\n' ' '; echo "oude versie weggegooid na $(sinds "$t") s"
wait "$QGIS"
echo "-- QGIS:"; grep '^{' "$UIT/wissel-$HOUVAST.out" | grep -v lees-begonnen
