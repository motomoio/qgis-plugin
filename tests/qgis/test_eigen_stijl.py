# SPDX-License-Identifier: GPL-2.0-or-later
"""De eigen standaardstijl uit `public.layer_styles` bij Zet op, tegen een echte PostGIS (motomoio/core#4780).

Draait met dezelfde database als test_herverbinden.py (CI-job `herverbinden`, `scripts/ci/postgis-tls.sh`); zonder die
omgeving wordt de module overgeslagen. De stijlopslag (`scripts/ci/stijlen.sql`) heeft de rijbeveiliging van een
klantdatabase. De rijen maakt elke test zelf, als de login die ze bezit: `vuller` voor de stijlen van motomo,
`schrijver` voor een collega. De plugin leest als `meting`, die alleen leest.
"""

import os

import pytest
from qgis.core import QgsApplication, QgsFillSymbol, QgsSingleSymbolRenderer, QgsVectorLayer
from qgis.PyQt.QtXml import QDomDocument
from test_herverbinden import BEHEER, HOST, WACHTWOORD, qgz_voor
from test_ongeldige_laag import beheer

from motomo.api.catalog import DbLogin
from motomo.core import layers, tls

SCHRIJVER = os.environ.get("MOTOMO_TEST_PG_SCHRIJVER", "")
pytestmark = [
    pytest.mark.skipif(
        not (HOST and WACHTWOORD and BEHEER and SCHRIJVER), reason="geen PostGIS (scripts/ci/postgis-tls.sh)"
    ),
    pytest.mark.echte_lagen,
]

TABEL = "perceel"
KOLOM = "geometry"  # de geometriekolom van `perceel` in de testdatabase en het referentieproject


def qml_met_kleur(kleur: str) -> str:
    """De QML van een vlakkenlaag met een effen vulling in deze kleur, zoals QGIS hem in `layer_styles` bewaart."""
    laag = QgsVectorLayer("Polygon?crs=EPSG:4326", "voorbeeld", "memory")
    laag.setRenderer(QgsSingleSymbolRenderer(QgsFillSymbol.createSimple({"color": kleur})))
    doc = QDomDocument()
    laag.exportNamedStyle(doc)
    return doc.toString()


@pytest.fixture
def qgz() -> bytes:
    return qgz_voor(HOST)


@pytest.fixture
def authcfg_meting(tmp_path, monkeypatch, spion):
    """De wortels, de service en de login van de plugin, zoals bij "Zet op in QGIS"."""
    monkeypatch.setattr(tls, "pg_map", lambda: str(tmp_path / "motomo" / "pg"))
    monkeypatch.setenv("PGSYSCONFDIR", "")
    monkeypatch.delenv("PGSYSCONFDIR")
    tls.ensure_tls_roots()
    QgsApplication.authManager().setMasterPassword("testwachtwoord", True)
    authcfg = layers.ensure_db_authcfg(DbLogin("meting", WACHTWOORD, HOST, 5432, "klant", "verify-full"), "db-stijl")
    yield authcfg
    QgsApplication.authManager().removeAuthenticationConfig(authcfg)


@pytest.fixture
def rij_van():
    """Zet een stijl in `layer_styles` als deze login, door de view, zoals QGIS dat doet. Ruimt alle rijen op."""
    import psycopg2

    wachtwoorden = {"vuller": BEHEER, "schrijver": SCHRIJVER}
    beheer("DELETE FROM motomo_stijlen.layer_styles")

    def maak(login, *, tabel, naam, standaard, qml, kolom=KOLOM, schema="motomo_data", bijgewerkt=None):
        # De logins van de test zelf; de plugin verbindt nooit zo.
        c = psycopg2.connect(host=HOST, dbname="klant", user=login, password=wachtwoorden[login], sslmode="require")
        c.autocommit = True
        c.cursor().execute(
            "INSERT INTO public.layer_styles (f_table_catalog, f_table_schema, f_table_name, f_geometry_column, "
            "stylename, styleqml, useasdefault, update_time) "
            "VALUES ('klant', %s, %s, %s, %s, %s, %s, coalesce(%s, current_timestamp))",
            (schema, tabel, kolom, naam, qml, standaard, bijgewerkt),
        )
        c.close()

    yield maak
    beheer("DELETE FROM motomo_stijlen.layer_styles")


@pytest.fixture
def zonder_view():
    """Een database zonder `public.layer_styles`, zoals een klantdatabase waar nog nooit een stijl in is gezet."""
    beheer("ALTER VIEW public.layer_styles RENAME TO layer_styles_weg")
    yield
    beheer("ALTER VIEW public.layer_styles_weg RENAME TO layer_styles")


@pytest.fixture
def zonder_leesrecht():
    """De login mag `public.layer_styles` niet lezen."""
    beheer("REVOKE SELECT ON public.layer_styles FROM meting")
    yield
    beheer("GRANT SELECT ON public.layer_styles TO meting")


def test_leest_de_eigen_standaard(qgz, authcfg_meting, rij_van):
    rij_van("vuller", tabel=TABEL, naam="motomo: standaard", standaard=True, qml=qml_met_kleur("#00ff00"))
    rij_van("schrijver", tabel=TABEL, naam="rood", standaard=True, qml=qml_met_kleur("#ff0000"))
    gelezen = layers.read_own_defaults(qgz, authcfg_meting)
    assert list(gelezen) == [(TABEL, KOLOM)]
    assert gelezen[(TABEL, KOLOM)].name == "rood"
    assert "#ff0000" in gelezen[(TABEL, KOLOM)].qml.lower() or "255,0,0" in gelezen[(TABEL, KOLOM)].qml


@pytest.mark.parametrize("september, december", [("blauw", "rood"), ("rood", "blauw")])
def test_de_nieuwste_standaard_wint_tussen_logins(qgz, authcfg_meting, rij_van, september, december):
    # September tegen december: als tekst van een QDateTime zou "9" na "12" komen.
    logins = {"blauw": "vuller", "rood": "schrijver"}
    for naam, tijd in ((september, "2026-09-30 10:00:00"), (december, "2026-12-01 10:00:00")):
        rij_van(logins[naam], tabel=TABEL, naam=naam, standaard=True, qml=qml_met_kleur("#ff0000"), bijgewerkt=tijd)
    assert layers.read_own_defaults(qgz, authcfg_meting)[(TABEL, KOLOM)].name == december


def test_alleen_motomo_geeft_niets(qgz, authcfg_meting, rij_van):
    rij_van("vuller", tabel=TABEL, naam="motomo: standaard", standaard=True, qml=qml_met_kleur("#00ff00"))
    assert layers.read_own_defaults(qgz, authcfg_meting) == {}


def test_een_stijl_buiten_motomo_data_telt_niet(qgz, authcfg_meting, rij_van):
    rij_van("schrijver", tabel=TABEL, naam="rood", standaard=True, qml=qml_met_kleur("#ff0000"), schema="werk")
    assert layers.read_own_defaults(qgz, authcfg_meting) == {}


def test_zonder_layer_styles_geeft_niets(qgz, authcfg_meting, zonder_view):
    assert layers.read_own_defaults(qgz, authcfg_meting) == {}


def test_zonder_leesrecht_geeft_niets(qgz, authcfg_meting, rij_van, zonder_leesrecht):
    rij_van("schrijver", tabel=TABEL, naam="rood", standaard=True, qml=qml_met_kleur("#ff0000"))
    assert layers.read_own_defaults(qgz, authcfg_meting) == {}


def test_standaard_zonder_qml_telt_niet(qgz, authcfg_meting, rij_van):
    rij_van("schrijver", tabel=TABEL, naam="leeg", standaard=True, qml=None)
    assert layers.read_own_defaults(qgz, authcfg_meting) == {}


def test_een_onbereikbare_database_geeft_niets(qgz, authcfg_meting):
    assert layers.read_own_defaults(qgz, "bestaat-niet") == {}
