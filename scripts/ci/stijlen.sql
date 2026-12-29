-- SPDX-License-Identifier: GPL-2.0-or-later
-- De stijlopslag van een klantdatabase, voor tests/qgis/test_eigen_stijl.py (scripts/ci/postgis-tls.sh).
-- Overgenomen uit motomoio/core, stack/lib/datacatalog/src/stijlen/schema.ts (commit d9b4b72dc2): de tabel
-- `motomo_stijlen.layer_styles` in de vorm die QGIS zelf aanmaakt (`stijlenDdl`), de rijbeveiliging `lezen` en
-- `eigen_rij` (`rowSecurityDdl`) en de view `public.layer_styles` (`publicLayerStylesViewDdl`). Verandert het daar,
-- neem het hier over.
CREATE SCHEMA motomo_stijlen;
CREATE TABLE motomo_stijlen.layer_styles (
  id serial PRIMARY KEY,
  f_table_catalog varchar, f_table_schema varchar, f_table_name varchar, f_geometry_column varchar,
  stylename text, styleqml xml, stylesld xml, useasdefault boolean, description text,
  owner varchar(63) DEFAULT CURRENT_USER, ui xml,
  update_time timestamp DEFAULT CURRENT_TIMESTAMP, type varchar
);
-- Aan, niet op FORCE: iedereen met leesrecht leest elke rij; wie schrijfrecht heeft, wijzigt en verwijdert alleen
-- zijn eigen rijen en schrijft alleen rijen op zijn eigen naam.
ALTER TABLE motomo_stijlen.layer_styles ENABLE ROW LEVEL SECURITY;
CREATE POLICY lezen ON motomo_stijlen.layer_styles FOR SELECT USING (true);
CREATE POLICY eigen_rij ON motomo_stijlen.layer_styles FOR ALL USING (owner = CURRENT_USER) WITH CHECK (owner = CURRENT_USER);
-- QGIS zoekt de stijlen alleen in `public`. Met security_invoker leest en schrijft wie door de view gaat met zijn
-- eigen rechten en onder de rijbeveiliging van de tabel.
CREATE VIEW public.layer_styles WITH (security_invoker = true) AS SELECT * FROM motomo_stijlen.layer_styles;
