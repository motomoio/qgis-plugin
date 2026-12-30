CREATE SCHEMA motomo_data;
CREATE TABLE motomo_data.filterproef (id integer PRIMARY KEY, naam text, "wijk ""x""" text, relatieve_hoogteligging integer,
  actief boolean, bedrag numeric, geometrie geometry(Point, 4326));
INSERT INTO motomo_data.filterproef VALUES
  (1, 'abc', '10% korting', 0, true, 1.5, 'SRID=4326;POINT(5.1 52.1)'),
  (2, 'ABC', '100 procent', 1, false, 2, 'SRID=4326;POINT(5.2 52.1)'),
  (3, 'Abd', '10%', 2, NULL, NULL, 'SRID=4326;POINT(5.3 52.1)'),
  (4, NULL, NULL, NULL, true, 1.50, 'SRID=4326;POINT(5.4 52.1)'),
  (5, 'O''Brien & <x> sql=y (z)', 'x', -1, false, 0, 'SRID=4326;POINT(5.5 52.1)'),
  (6, 'a_b', '10', 0, true, 1.5, 'SRID=4326;POINT(5.6 52.1)'),
  (7, 'aXb', '1000', 1, false, 3, 'SRID=4326;POINT(5.7 52.1)'),
  (8, 'c:\map', 'x', 0, true, 4, 'SRID=4326;POINT(5.8 52.1)'),
  (9, 'def', 'y', 3, false, 5, 'SRID=4326;POINT(5.9 52.1)'),
  (10, 'AB groot', 'z', 0, true, 6, 'SRID=4326;POINT(6.0 52.1)');
CREATE TABLE motomo_data.typeproef (id text PRIMARY KEY, t text, vc varchar(10), i integer, bi bigint, si smallint, n numeric,
  n2 numeric(10,2), dp double precision, r real, b boolean, d date, ts timestamp, tstz timestamptz, tm time, iv interval,
  u uuid, j json, jb jsonb, ta text[], ia integer[], by bytea,
  geometrie geometry(Geometry, 4326), kruinlijn geometry(Geometry, 4326), geometrie_punt geometry(Point, 4326));
INSERT INTO motomo_data.typeproef VALUES
  ('vlak', 'tekst é ✓', 'kort', 42, 9007199254740993, 7, 12345678901234567890.123456789, 12.30, 0.1, 1.5, true, '2026-12-30',
   '2026-12-30 12:34:56.123456', '2026-12-30 12:34:56.123456+01', '12:34:56', '1 day 02:03:04', 'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11',
   '{"a": [1, 2]}', '{"b": {"c": null}}', ARRAY['wonen', 'met, komma'], ARRAY[1, 2, 3], '\xdeadbeef',
   'SRID=4326;POLYGON((5.1 52.1, 5.102 52.1, 5.102 52.1002, 5.1 52.1))', 'SRID=4326;LINESTRING(5.1 52.1, 5.102 52.1)', 'SRID=4326;POINT(5.101 52.1001)'),
  ('boogvlak', NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, false, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL,
   'SRID=4326;CURVEPOLYGON(COMPOUNDCURVE(CIRCULARSTRING(5.1 52.1, 5.101 52.101, 5.102 52.1), (5.102 52.1, 5.1 52.1)))', NULL, 'SRID=4326;POINT(5.101 52.1001)'),
  ('multivlak', 'x', 'y', -1, -9223372036854775808, -1, -0.000000001, -0.01, 1e300, 3.4e38, NULL, '0001-01-01',
   '1999-12-31 23:59:59.999999', '1999-12-31 23:59:59.999999+00', '00:00:00', '00:00:01', NULL, '[]', '[]', '{}', '{}', '\x',
   'SRID=4326;MULTISURFACE(CURVEPOLYGON(CIRCULARSTRING(5.1 52.1, 5.101 52.101, 5.102 52.1, 5.101 52.099, 5.1 52.1)), ((5.2 52.1, 5.202 52.1, 5.202 52.1002, 5.2 52.1)))',
   'SRID=4326;MULTICURVE((5.1 52.1, 5.102 52.1), CIRCULARSTRING(5.1 52.1, 5.101 52.101, 5.102 52.1))', NULL),
  ('multilijn', 'x', 'y', 0, 0, 0, 0, 0, 0, 0, true, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL,
   'SRID=4326;MULTICURVE((5.1 52.1, 5.102 52.1), CIRCULARSTRING(5.1 52.1, 5.101 52.101, 5.102 52.1))', NULL, NULL),
  ('multipolygoon', 'x', 'y', 0, 0, 0, 0, 0, 0, 0, true, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL,
   'SRID=4326;MULTIPOLYGON(((5.1 52.1, 5.102 52.1, 5.102 52.1002, 5.1 52.1)))', NULL, NULL),
  ('leeg', NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL);
-- Een grote tabel achter een serving view, zoals de materializer hem neerzet (<naam>_v<n> en een view <naam>).
CREATE TABLE motomo_data.groot_v1 AS
  SELECT g AS id, 'object ' || g AS naam, md5(g::text) AS code, g % 7 AS klasse, now() AS tijdstip,
    ST_Buffer(ST_SetSRID(ST_MakePoint(5 + random(), 52 + random()), 4326), 0.0001, 4)::geometry(Polygon, 4326) AS geometrie
  FROM generate_series(1, 1000000) g;
ALTER TABLE motomo_data.groot_v1 ADD PRIMARY KEY (id);
CREATE INDEX ON motomo_data.groot_v1 USING gist (geometrie);
CREATE VIEW motomo_data.groot AS SELECT * FROM motomo_data.groot_v1;
CREATE TABLE motomo_data.proef_v1 AS SELECT * FROM motomo_data.groot_v1 WHERE id <= 100000;
ALTER TABLE motomo_data.proef_v1 ADD PRIMARY KEY (id);
CREATE VIEW motomo_data.proef AS SELECT * FROM motomo_data.proef_v1;
ANALYZE;
