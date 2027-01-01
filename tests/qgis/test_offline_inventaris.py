# SPDX-License-Identifier: GPL-2.0-or-later
"""De inventaris van het open project voor de offline map (motomoio/core#4838). Zonder database: de PostGIS-lagen zijn
ongeldig, dus de tests geven zelf mee welke laag geldig is."""

import pytest
from qgis.core import QgsProject, QgsRasterLayer, QgsVectorLayer

from motomo.api.catalog import Aspect, Entity, TableState
from motomo.core import layers
from motomo.core.offline_inventaris import (
    REDEN_ANDERE_DATABASE,
    REDEN_GEEN_LEESRECHT,
    REDEN_GEEN_TABEL,
    REDEN_ONGELDIG,
    NietMee,
    inventaris,
    zonder,
)

PID = "p1"
PID2 = "p2"
NAMEN = {PID: "Centrum", PID2: "Haven"}
WEGDEEL = ("bgt_wegdeel", "geometrie")
KRUINLIJN = ("bgt_wegdeel", "kruinlijn")
EIGENDOM = ("perceel__eigendom", "")


def stand(rijen):
    return TableState(filled=True, updated_at=None, rows=rijen, failed=False)


ENTITEITEN = (
    Entity("wegdeel", None, "vlak", "bgt_wegdeel", stand(12), (), (PID,)),
    Entity(
        "perceel",
        None,
        "vlak",
        "perceel",
        stand(5),
        (Aspect("eigendom", None, "perceel__eigendom", stand(7)), Aspect("leeg", None, None, None)),
        (PID,),
    ),
)


def alles_geldig(laag):
    return True


def voeg_toe(project, laag):
    """Onderaan de lagenboom: `addMapLayer` zet een laag anders bovenaan."""
    project.addMapLayer(laag, False)
    project.layerTreeRoot().addLayer(laag)
    return laag


def postgis(project, naam, tabel, kolom="geometrie", sql="", motomo=PID, schema="motomo_data", host="db.invalid"):
    bron = f"dbname='klant' host={host} port=5432 sslmode=disable key='id'"
    plek = f'"{schema}"."{tabel}"' if schema else f'"{tabel}"'
    bron += f" table={plek}" + (f" ({kolom})" if kolom else "") + f" sql={sql}"
    laag = QgsVectorLayer(bron, naam, "postgres")
    if motomo:
        laag.setCustomProperty(layers.PROJECT_PROPERTY, motomo)
        laag.setCustomProperty(layers.KEY_PROPERTY, f"{tabel}|{kolom}|{sql}")
    return voeg_toe(project, laag)


def subquery(project, naam, ervoor=""):
    vraag = f"{ervoor}(SELECT * FROM motomo_data.perceel)"
    bron = f"dbname='klant' host=db.invalid key='id' table=\"{vraag}\" (geometrie) sql="
    laag = QgsVectorLayer(bron, naam, "postgres")
    laag.setCustomProperty(layers.PROJECT_PROPERTY, PID)
    return voeg_toe(project, laag)


def wms(project, naam):
    bron = "crs=EPSG:28992&format=image/png&layers=x&styles=&url=https://wms.invalid/wms"
    laag = QgsRasterLayer(bron, naam, "wms")
    return voeg_toe(project, laag)


@pytest.fixture
def project():
    project = QgsProject()
    yield project
    project.clear()


@pytest.fixture
def gevuld(project):
    postgis(project, "Wegen", "bgt_wegdeel", sql="\"type\" = 'weg'")
    postgis(project, "Paden", "bgt_wegdeel", sql="\"type\" = 'pad'", motomo=PID2)
    postgis(project, "Kruinlijnen", "bgt_wegdeel", "kruinlijn")
    postgis(project, "Eigendom", "perceel__eigendom", "")
    postgis(project, "Eigen tabel", "bomen", motomo=None)
    wms(project, "Luchtfoto")
    voeg_toe(project, QgsVectorLayer("Point?crs=EPSG:28992", "Schets", "memory"))
    subquery(project, "Selectie")
    return project


def id_van(project, naam):
    (laag,) = project.mapLayersByName(naam)
    return laag.id()


def per_paar(inv):
    return {(b.tabel, b.geometriekolom): b for b in inv.mee}


def test_een_brontabel_per_tabel_en_geometriekolom(gevuld):
    inv = inventaris(gevuld, ENTITEITEN, NAMEN, alles_geldig)
    assert list(per_paar(inv)) == [WEGDEEL, KRUINLIJN, EIGENDOM]
    wegdeel = per_paar(inv)[WEGDEEL]
    assert wegdeel.laag_ids == (id_van(gevuld, "Wegen"), id_van(gevuld, "Paden"))
    assert wegdeel.gpkg_tabel == "bgt_wegdeel"
    assert per_paar(inv)[KRUINLIJN].gpkg_tabel == "bgt_wegdeel__kruinlijn"
    assert per_paar(inv)[EIGENDOM].gpkg_tabel == "perceel__eigendom"
    assert inv.projecten == ((PID, "Centrum"), (PID2, "Haven"))


def test_rijen_komen_van_de_entiteit_of_het_aspect_van_die_tabel(gevuld):
    inv = inventaris(gevuld, ENTITEITEN, NAMEN, alles_geldig)
    assert [b.rijen for b in inv.mee] == [12, 12, 7]
    assert [b.rijen for b in inventaris(gevuld, (), NAMEN, alles_geldig).mee] == [None, None, None]
    zonder_stand = (Entity("wegdeel", None, "vlak", "bgt_wegdeel", None, (), (PID,)),)
    assert inventaris(gevuld, zonder_stand, NAMEN, alles_geldig).mee[0].rijen is None


def test_een_laag_op_een_subquery_kan_niet_mee(gevuld):
    inv = inventaris(gevuld, ENTITEITEN, NAMEN, alles_geldig)
    assert inv.niet_mee == (NietMee(id_van(gevuld, "Selectie"), "Selectie", REDEN_GEEN_TABEL),)


@pytest.mark.parametrize("ervoor", [" ", "\n  "])
def test_witruimte_voor_een_subquery_maakt_er_geen_tabel_van(project, ervoor):
    laag = subquery(project, "Selectie", ervoor)
    inv = inventaris(project, ENTITEITEN, NAMEN, alles_geldig)
    assert inv.mee == () and inv.niet_mee == (NietMee(laag.id(), "Selectie", REDEN_GEEN_TABEL),)


def test_een_ongeldige_laag_kan_niet_mee_en_zijn_paar_alleen_via_een_geldige(gevuld):
    inv = inventaris(gevuld, ENTITEITEN, NAMEN, lambda laag: laag.name() not in ("Wegen", "Kruinlijnen"))
    assert [(n.naam, n.reden) for n in inv.niet_mee] == [
        ("Wegen", REDEN_ONGELDIG),
        ("Kruinlijnen", REDEN_ONGELDIG),
        ("Selectie", REDEN_GEEN_TABEL),
    ]
    assert list(per_paar(inv)) == [WEGDEEL, EIGENDOM]
    assert per_paar(inv)[WEGDEEL].laag_ids == (id_van(gevuld, "Paden"),)


def test_zonder_eigen_controle_telt_is_valid_van_layers(gevuld, monkeypatch):
    monkeypatch.setattr(layers, "is_valid", lambda laag: False)
    assert inventaris(gevuld, ENTITEITEN, NAMEN).mee == ()


def test_verbinding_nodig_voor_elke_andere_laag_die_niet_uit_een_lokaal_bestand_komt(gevuld, tmp_path):
    csv = tmp_path / "punten.csv"
    csv.write_text("x,y\n1,2\n")
    voeg_toe(gevuld, QgsVectorLayer(f"{csv.as_uri()}?delimiter=,&xField=x&yField=y", "Punten", "delimitedtext"))
    voeg_toe(gevuld, QgsVectorLayer(str(csv), "Bestand", "ogr"))
    voeg_toe(gevuld, QgsVectorLayer("/vsicurl/https://data.invalid/a.geojson", "Op afstand", "ogr"))
    postgis(gevuld, "Werktabel", "bomen", schema="werk")
    inv = inventaris(gevuld, ENTITEITEN, NAMEN, alles_geldig)
    assert inv.verbinding_nodig == ("Eigen tabel", "Luchtfoto", "Op afstand", "Werktabel")


def test_de_tabel_komt_uit_de_bron_niet_uit_de_sleutel(project):
    laag = postgis(project, "Wegen", "bgt_wegdeel", sql="\"type\" = 'weg'", schema="")
    laag.setCustomProperty(layers.KEY_PROPERTY, "perceel|begrenzing|\"type\" = 'pad'")
    assert list(per_paar(inventaris(project, ENTITEITEN, NAMEN, alles_geldig))) == [WEGDEEL]


def test_een_laag_buiten_de_lagenboom_telt_ook_mee(project):
    laag = postgis(project, "Opzoektabel", "perceel__eigendom", "")
    project.layerTreeRoot().removeLayer(laag)
    assert inventaris(project, ENTITEITEN, NAMEN, alles_geldig).mee[0].laag_ids == (laag.id(),)


def test_zonder_haalt_een_paar_uit_mee_en_zet_zijn_lagen_in_niet_mee(gevuld):
    voor = inventaris(gevuld, ENTITEITEN, NAMEN, alles_geldig)
    inv = zonder(voor, {KRUINLIJN: REDEN_GEEN_LEESRECHT})
    assert list(per_paar(inv)) == [WEGDEEL, EIGENDOM]
    assert inv.niet_mee == voor.niet_mee + (
        NietMee(id_van(gevuld, "Kruinlijnen"), "Kruinlijnen", REDEN_GEEN_LEESRECHT),
    )
    assert inv.verbinding_nodig == voor.verbinding_nodig
    assert inv.projecten == voor.projecten


def test_zonder_noemt_een_project_zonder_overgebleven_lagen_niet_meer(project):
    postgis(project, "Wegen", "bgt_wegdeel")
    postgis(project, "Eigendom", "perceel__eigendom", "", motomo=PID2)
    inv = zonder(inventaris(project, ENTITEITEN, NAMEN, alles_geldig), {EIGENDOM: REDEN_GEEN_LEESRECHT})
    assert inv.projecten == ((PID, "Centrum"),)


def test_een_tabel_met_en_zonder_geometrie_is_een_paar(project):
    postgis(project, "Gegevens", "bgt_wegdeel", "", motomo=PID2)
    postgis(project, "Wegen", "bgt_wegdeel")
    postgis(project, "Kruinlijnen", "bgt_wegdeel", "kruinlijn")
    inv = inventaris(project, ENTITEITEN, NAMEN, alles_geldig)
    assert list(per_paar(inv)) == [WEGDEEL, KRUINLIJN]
    assert len({b.gpkg_tabel for b in inv.mee}) == len(inv.mee)
    paar = per_paar(inv)[WEGDEEL]
    assert paar.laag_ids == (id_van(project, "Gegevens"), id_van(project, "Wegen"))
    assert paar.laag_namen == ("Gegevens", "Wegen")
    assert paar.laag_projecten == (PID2, PID)
    for sleutel in (WEGDEEL, ("bgt_wegdeel", "")):
        over = zonder(inv, {sleutel: REDEN_GEEN_LEESRECHT})
        assert list(per_paar(over)) == [KRUINLIJN]
        assert [n.naam for n in over.niet_mee] == ["Gegevens", "Wegen"]


@pytest.mark.parametrize("geldige", ["Gegevens", "Wegen"])
def test_het_samengevoegde_paar_gaat_mee_met_een_geldige_laag(project, geldige):
    postgis(project, "Gegevens", "bgt_wegdeel", "")
    postgis(project, "Wegen", "bgt_wegdeel")
    inv = inventaris(project, ENTITEITEN, NAMEN, lambda laag: laag.name() == geldige)
    assert list(per_paar(inv)) == [WEGDEEL]
    assert per_paar(inv)[WEGDEEL].laag_ids == (id_van(project, geldige),)
    assert [n.reden for n in inv.niet_mee] == [REDEN_ONGELDIG]


def van_login(laag):
    return "host=db.invalid" in laag.source()


def test_een_laag_van_een_andere_database_gaat_niet_mee_ook_niet_op_dezelfde_tabel(project):
    postgis(project, "Wegen", "bgt_wegdeel")
    postgis(project, "Wegen elders", "bgt_wegdeel", motomo=PID2, host="ander.invalid")
    postgis(project, "Kruinlijnen elders", "bgt_wegdeel", "kruinlijn", motomo=PID2, host="ander.invalid")
    inv = inventaris(project, ENTITEITEN, NAMEN, alles_geldig, van_login)
    assert list(per_paar(inv)) == [WEGDEEL] and per_paar(inv)[WEGDEEL].laag_namen == ("Wegen",)
    assert inv.niet_mee == tuple(
        NietMee(id_van(project, naam), naam, REDEN_ANDERE_DATABASE) for naam in ("Wegen elders", "Kruinlijnen elders")
    )
    assert inv.projecten == ((PID, "Centrum"),)


def test_de_tabel_van_een_andere_database_bepaalt_het_paar_niet(project):
    """Een laag zonder geometrie voegt zich bij de hoofdgeometrie van haar tabel, maar niet bij die van een ander."""
    postgis(project, "Eigendom", "perceel__eigendom", "")
    postgis(project, "Elders", "perceel__eigendom", motomo=PID2, host="ander.invalid")
    inv = inventaris(project, ENTITEITEN, NAMEN, alles_geldig, van_login)
    assert list(per_paar(inv)) == [EIGENDOM]


def test_met_alleen_lagen_van_een_andere_database_gaat_er_niets_mee(project):
    postgis(project, "Elders", "bgt_wegdeel", host="ander.invalid")
    inv = inventaris(project, ENTITEITEN, NAMEN, alles_geldig, van_login)
    assert inv.mee == inv.projecten == ()
    assert [laag.reden for laag in inv.niet_mee] == [REDEN_ANDERE_DATABASE]
