# SPDX-License-Identifier: GPL-2.0-or-later
"""De stijlopslag voor het tabblad Stijlen: lagen vinden en een stijl op een laag zetten (motomoio/core#4781).

De tests zonder database gebruiken de lagen van test_layers.py (ongeldig, maar met boom, bron en stijlen). De tests
met `met_database` draaien tegen de PostGIS van test_eigen_stijl.py (CI-job `herverbinden`) en worden zonder die
omgeving overgeslagen."""

import pytest
from qgis.core import (
    Qgis,
    QgsApplication,
    QgsDataSourceUri,
    QgsFillSymbol,
    QgsGradientFillSymbolLayer,
    QgsHeatmapRenderer,
    QgsNullSymbolRenderer,
    QgsSingleSymbolRenderer,
    QgsSldExportContext,
    QgsVectorLayer,
)
from qgis.PyQt.QtXml import QDomDocument
from test_eigen_stijl import (
    KOLOM,
    SCHRIJVER,
    TABEL,
    rij_van,  # noqa: F401 - fixture
    zonder_leesrecht,  # noqa: F401 - fixture
    zonder_view,  # noqa: F401 - fixture
)
from test_herverbinden import BEHEER, HOST, WACHTWOORD, qgz_voor
from test_layers import (
    PAND,
    PID,
    ZONDER_WHEN,
    auth_configuratie,  # noqa: F401 - autouse: een echte auth-configuratie voor zet_op
    per_sleutel,
    project,  # noqa: F401 - fixture
    qgs_van,
    qgz_van,
    qml_met_kleur,
    vulkleur,
    zet_op,
)
from test_ongeldige_laag import in_werkthread

from motomo.api.catalog import DbLogin
from motomo.core import layers, stijlen, stijlopslag, tls


def sleutels(lagen):
    return [la.customProperty(layers.KEY_PROPERTY) for la in lagen]


def test_verbinding_zonder_service_noemt_de_server_en_de_configuratie_maar_niet_de_login():
    # Zonder PGSYSCONFDIR van de plugin (conftest) is er geen service.
    tekst = stijlopslag.verbinding(DbLogin("mila", "geheim", "db.invalid", 5433, "klant", "verify-full"), "abc1234")
    uri = QgsDataSourceUri(tekst)
    assert (uri.host(), uri.port(), uri.database(), uri.authConfigId()) == ("db.invalid", "5433", "klant", "abc1234")
    assert uri.sslMode() == QgsDataSourceUri.SslMode.SslVerifyFull
    assert "mila" not in tekst and "geheim" not in tekst


def test_lagen_voor_vindt_de_laag_op_tabel_en_geometriekolom(project):  # noqa: F811
    zet_op(project)
    assert sleutels(stijlopslag.lagen_voor(project, "perceel", "begrenzing")) == ["perceel|begrenzing|"]
    assert stijlopslag.lagen_voor(project, "perceel", "bestaat_niet") == []


def test_lagen_voor_slaat_een_laag_zonder_motomo_eigenschap_over(project):  # noqa: F811
    zet_op(project)
    per_sleutel(project)[PAND].removeCustomProperty(layers.PROJECT_PROPERTY)
    assert stijlopslag.lagen_voor(project, "pand_actueel", "geometrie") == []


@pytest.mark.parametrize("bron, aantal", [('"pand_actueel" (', 1), ('"werk"."pand_actueel" (', 0)])
def test_lagen_voor_let_op_het_schema(project, bron, aantal):  # noqa: F811
    zet_op(project, qgz_van(qgs_van(ZONDER_WHEN).replace('"motomo_data"."pand_actueel" (', bron)))
    assert len(stijlopslag.lagen_voor(project, "pand_actueel", "geometrie")) == aantal


def test_lagen_voor_volgt_de_lagenboom(project):  # noqa: F811
    zet_op(project)
    pand = per_sleutel(project)[PAND]
    kopie = pand.clone()
    project.addMapLayer(kopie, False)
    project.layerTreeRoot().insertLayer(0, kopie)
    assert stijlopslag.lagen_voor(project, "pand_actueel", "geometrie") == [kopie, pand]


def test_pas_toe_zet_de_stijl_actief_en_laat_de_andere_staan(project):  # noqa: F811
    zet_op(project)
    pand = per_sleutel(project)[PAND]
    assert stijlopslag.pas_toe(pand, "rood", qml_met_kleur("#ff0000"))
    assert pand.styleManager().currentStyle() == "rood" and vulkleur(pand) == "#ff0000"
    assert sorted(pand.styleManager().styles()) == ["Pand standaard", "Pand status", "rood"]
    pand.styleManager().setCurrentStyle("Pand standaard")
    assert pand.renderer().type() == "RuleRenderer"


def test_twee_keer_toepassen_geeft_een_stijl_met_die_naam_en_de_nieuwe_inhoud(project):  # noqa: F811
    zet_op(project)
    pand = per_sleutel(project)[PAND]
    stijlopslag.pas_toe(pand, "rood", qml_met_kleur("#ff0000"))
    assert stijlopslag.pas_toe(pand, "rood", qml_met_kleur("#aa0000"))
    assert sorted(pand.styleManager().styles()) == ["Pand standaard", "Pand status", "rood"]
    assert pand.styleManager().currentStyle() == "rood" and vulkleur(pand) == "#aa0000"


def test_pas_toe_houdt_de_eigenschappen_van_motomo_ook_na_terugschakelen(project):  # noqa: F811
    zet_op(project)
    pand = per_sleutel(project)[PAND]
    pand.setCustomProperty(layers.ENTITY_PROPERTY, "pand")  # zoals import_layers met de entiteiten uit de catalogus
    # De QML draagt motomo/key en motomo/project van een andere laag.
    stijlopslag.pas_toe(pand, "rood", qml_met_kleur("#ff0000"))
    for stijl in ("rood", "Pand standaard", "rood"):
        pand.styleManager().setCurrentStyle(stijl)
        assert pand.customProperty(layers.KEY_PROPERTY) == PAND
        assert pand.customProperty(layers.PROJECT_PROPERTY) == PID
        assert pand.customProperty(layers.ENTITY_PROPERTY) == "pand"


def test_een_eigenschap_die_de_laag_niet_had_komt_niet_uit_de_qml(project):  # noqa: F811
    zet_op(project)
    pand = per_sleutel(project)[PAND]
    pand.removeCustomProperty(layers.KEY_PROPERTY)
    assert stijlopslag.pas_toe(pand, "rood", qml_met_kleur("#ff0000"))
    assert layers.KEY_PROPERTY not in pand.customPropertyKeys()


@pytest.mark.parametrize(
    "qml",
    ["<geen qml", "", "<a/>", qml_met_kleur("#ff0000", "Point")],
    ids=["kapotte xml", "leeg", "geen qml", "stijl voor punten"],
)
def test_een_qml_die_niet_past_laat_de_laag_zoals_hij_was(project, qml):  # noqa: F811
    zet_op(project)
    pand = per_sleutel(project)[PAND]
    assert not stijlopslag.pas_toe(pand, "rood", qml)
    assert pand.styleManager().styles() == ["Pand standaard", "Pand status"]
    assert pand.styleManager().currentStyle() == "Pand standaard"
    assert pand.renderer().type() == "RuleRenderer"
    assert per_sleutel(project)[PAND] is pand


def test_een_qml_die_niet_past_laat_een_eerdere_stijl_met_die_naam_staan(project):  # noqa: F811
    zet_op(project)
    pand = per_sleutel(project)[PAND]
    stijlopslag.pas_toe(pand, "rood", qml_met_kleur("#ff0000"))
    assert not stijlopslag.pas_toe(pand, "rood", qml_met_kleur("#aa0000", "Point"))
    assert sorted(pand.styleManager().styles()) == ["Pand standaard", "Pand status", "rood"]
    assert pand.styleManager().currentStyle() == "rood" and vulkleur(pand) == "#ff0000"


def test_lagen_in_geeft_de_tabel_en_geometriekolom_van_elke_laag_van_motomo(project):  # noqa: F811
    zet_op(project)
    lagen = stijlopslag.lagen_in(project)
    assert ("perceel", "begrenzing") in lagen and ("pand_actueel", "geometrie") in lagen
    assert all(stijlopslag.lagen_voor(project, *laag) for laag in lagen)
    per_sleutel(project)[PAND].removeCustomProperty(layers.PROJECT_PROPERTY)
    assert stijlopslag.lagen_in(project) == lagen - {("pand_actueel", "geometrie")}


def test_lagen_in_let_op_het_schema(project):  # noqa: F811
    zet_op(project, qgz_van(qgs_van(ZONDER_WHEN).replace('"motomo_data"."pand_actueel" (', '"werk"."pand_actueel" (')))
    assert ("pand_actueel", "geometrie") not in stijlopslag.lagen_in(project)


def test_stijl_van_geeft_de_stijl_die_nu_op_de_laag_staat(project):  # noqa: F811
    zet_op(project)
    pand = per_sleutel(project)[PAND]
    stijlopslag.pas_toe(pand, "rood", qml_met_kleur("#ff0000"))
    qml, sld = stijlopslag.stijl_van(pand)
    assert "StyledLayerDescriptor" in sld and "#ff0000" in sld
    pand.styleManager().setCurrentStyle("Pand standaard")
    assert stijlopslag.pas_toe(pand, "terug", qml) and vulkleur(pand) == "#ff0000"


def _laag_met(vorm, renderer):
    laag = QgsVectorLayer(f"{vorm}?crs=EPSG:4326", "voorbeeld", "memory")
    laag.setRenderer(renderer)
    return laag


# Stijlen die SLD niet kent: QGIS meldt een fout, maar geeft wel een document en bewaart ze zelf ook.
BUITEN_SLD = {
    "verloop": lambda: _laag_met("Polygon", QgsSingleSymbolRenderer(QgsFillSymbol([QgsGradientFillSymbolLayer()]))),
    "warmtekaart": lambda: _laag_met("Point", QgsHeatmapRenderer()),
    "geen symbolen": lambda: _laag_met("Polygon", QgsNullSymbolRenderer()),
}


@pytest.mark.parametrize("soort", BUITEN_SLD)
def test_stijl_van_geeft_ook_een_stijl_die_sld_niet_kent(soort):
    laag = BUITEN_SLD[soort]()
    context = QgsSldExportContext()
    laag.exportSldStyleV3(context)
    assert context.errors()  # anders bewijst deze test niets
    qml, sld = stijlopslag.stijl_van(laag)
    assert laag.renderer().type() in qml and "StyledLayerDescriptor" in sld


class _LaagZonderExport:
    """Een laag waarvan de QML een fout geeft of een van de twee documenten leeg is; met een echte laag is dat niet
    gezien."""

    def __init__(self, fout="", qml="<qgis/>", sld="<sld/>"):
        self.fout, self.qml, self.sld = fout, qml, sld

    def exportNamedStyle(self, doc):
        if self.qml:
            doc.setContent(self.qml)
        return self.fout

    def exportSldStyleV3(self, context):
        doc = QDomDocument()
        if self.sld:
            doc.setContent(self.sld)
        return doc


def test_stijl_van_is_niets_bij_een_fout_in_de_qml_of_een_leeg_document():
    assert stijlopslag.stijl_van(_LaagZonderExport()) is not None
    assert stijlopslag.stijl_van(_LaagZonderExport(fout="fout")) is None
    assert stijlopslag.stijl_van(_LaagZonderExport(qml="")) is None
    assert stijlopslag.stijl_van(_LaagZonderExport(sld="")) is None


@pytest.mark.parametrize(
    "actie",
    [
        lambda: stijlopslag.bewaar(
            "dbname='x'", "mila", "perceel", "geometry", Qgis.WkbType.Polygon, "mijn", "<qgis/>", "<sld/>"
        ),
        lambda: stijlopslag.maak_standaard("dbname='x'", "mila", 1),
        lambda: stijlopslag.geen_standaard("dbname='x'", "mila", 1),
        lambda: stijlopslag.verwijder("dbname='x'", "mila", 1),
    ],
    ids=["bewaar", "maak_standaard", "geen_standaard", "verwijder"],
)
def test_zonder_database_schrijft_een_test_niets(actie):
    with pytest.raises(AssertionError, match="schrijft naar de database"):
        actie()


def test_zonder_database_leest_een_test_niets():
    assert stijlopslag.lees("dbname='x' host=db.invalid", "mila") == stijlopslag.Gelezen((), False)
    assert stijlopslag.lees_qml("dbname='x' host=db.invalid", 1) == ""


# -- met de database -----------------------------------------------------------------------------------------


def met_database(test):
    zonder = not (HOST and WACHTWOORD and BEHEER and SCHRIJVER)
    test = pytest.mark.skipif(zonder, reason="geen PostGIS (scripts/ci/postgis-tls.sh)")(test)
    return pytest.mark.echte_lagen(test)


@pytest.fixture
def pg_omgeving(tmp_path, monkeypatch, spion):
    """De wortels, de servicemap en de auth-opslag van de plugin, voor een login met `ensure_db_authcfg`."""
    monkeypatch.setattr(tls, "pg_map", lambda: str(tmp_path / "motomo" / "pg"))
    monkeypatch.setenv("PGSYSCONFDIR", "")  # zo zet monkeypatch hem na de test terug zoals hij was
    monkeypatch.delenv("PGSYSCONFDIR")
    tls.ensure_tls_roots()
    QgsApplication.authManager().setMasterPassword("testwachtwoord", True)


@pytest.fixture
def login_meting(pg_omgeving):
    """De login die alleen leest, met de auth-configuratie van de plugin."""
    login = DbLogin("meting", WACHTWOORD, HOST, 5432, "klant", "verify-full")
    authcfg = layers.ensure_db_authcfg(login, "db-stijlopslag")
    yield login, authcfg
    QgsApplication.authManager().removeAuthenticationConfig(authcfg)


@met_database
def test_verbinding_met_service_noemt_de_server_en_de_login_niet(login_meting):
    login, authcfg = login_meting
    uri = QgsDataSourceUri(stijlopslag.verbinding(login, authcfg))
    assert (uri.service(), uri.database(), uri.authConfigId()) == (tls.service_name(authcfg), "klant", authcfg)
    assert (uri.host(), uri.username(), uri.password()) == ("", "", "")


@met_database
def test_lees_geeft_de_stijlen_van_alle_logins_in_een_werkthread(login_meting, rij_van):  # noqa: F811
    rij_van("vuller", tabel=TABEL, naam="motomo: standaard", standaard=True, qml=qml_met_kleur("#00ff00"))
    rij_van("schrijver", tabel=TABEL, naam="rood", standaard=True, qml=qml_met_kleur("#ff0000"))
    rij_van("schrijver", tabel=TABEL, naam="elders", standaard=True, qml=qml_met_kleur("#ff0000"), schema="werk")
    gelezen, werkthread = in_werkthread(lambda: stijlopslag.lees(stijlopslag.verbinding(*login_meting), "meting"))
    assert werkthread and gelezen.beschikbaar
    gevonden = sorted((s.naam, stijlen.herkomst(s)) for s in gelezen.stijlen)
    assert gevonden == [("motomo: standaard", "motomo"), ("rood", "collega")]
    assert stijlen.standaard_per_laag(gelezen.stijlen)[(TABEL, KOLOM)].naam == "rood"


@met_database
def test_eigen_is_wat_van_de_gegeven_login_is_en_niet_van_de_rol_van_de_verbinding(login_meting, rij_van):  # noqa: F811
    """QGIS deelt een verbinding op haar tekst: na een wissel van lid kan ze nog als het vorige lid draaien."""
    rij_van("vuller", tabel=TABEL, naam="van vuller", standaard=False, qml=qml_met_kleur("#00ff00"))
    rij_van("schrijver", tabel=TABEL, naam="van schrijver", standaard=False, qml=qml_met_kleur("#ff0000"))
    bron = stijlopslag.verbinding(*login_meting)

    def van_mij(gebruiker):
        return [s.naam for s in stijlopslag.lees(bron, gebruiker).stijlen if s.van_mij]

    assert van_mij("schrijver") == ["van schrijver"]
    assert van_mij("vuller") == ["van vuller"]
    assert van_mij("meting") == []


@met_database
def test_lees_zonder_stijlen_is_wel_beschikbaar(login_meting, rij_van):  # noqa: F811
    assert stijlopslag.lees(stijlopslag.verbinding(*login_meting), "meting") == stijlopslag.Gelezen((), True)


@met_database
def test_lees_zonder_view_is_geen_fout(login_meting, zonder_view):  # noqa: F811
    assert stijlopslag.lees(stijlopslag.verbinding(*login_meting), "meting") == stijlopslag.Gelezen((), False)


@met_database
def test_lees_zonder_leesrecht_is_geen_fout(login_meting, zonder_leesrecht):  # noqa: F811
    assert stijlopslag.lees(stijlopslag.verbinding(*login_meting), "meting") == stijlopslag.Gelezen((), False)


@met_database
def test_lees_met_een_geweigerde_login_is_onbereikbaar(login_meting):
    login, _ = login_meting
    verkeerd = DbLogin("meting", "verkeerd", HOST, 5432, "klant", "verify-full")
    fout = layers.ensure_db_authcfg(verkeerd, "db-stijlopslag-fout")
    try:
        with pytest.raises(stijlopslag.Onbereikbaar) as gevangen:
            stijlopslag.lees(stijlopslag.verbinding(login, fout), "meting")
    finally:
        QgsApplication.authManager().removeAuthenticationConfig(fout)
    assert "meting" not in str(gevangen.value)
    # Ook een traceback in het log noemt de databasefout niet.
    assert gevangen.value.__cause__ is None and gevangen.value.__suppress_context__


@met_database
def test_lees_qml_met_een_geweigerde_login_is_onbereikbaar_en_niet_leeg(login_meting):
    login, _ = login_meting
    verkeerd = DbLogin("meting", "verkeerd", HOST, 5432, "klant", "verify-full")
    fout = layers.ensure_db_authcfg(verkeerd, "db-stijlopslag-fout")
    try:
        with pytest.raises(stijlopslag.Onbereikbaar) as gevangen:
            stijlopslag.lees_qml(stijlopslag.verbinding(login, fout), 1)
    finally:
        QgsApplication.authManager().removeAuthenticationConfig(fout)
    assert "meting" not in str(gevangen.value)
    assert gevangen.value.__cause__ is None and gevangen.value.__suppress_context__


@met_database
def test_lees_qml_zonder_qml_in_de_rij_is_leeg(login_meting, rij_van):  # noqa: F811
    rij_van("schrijver", tabel=TABEL, naam="leeg", standaard=False, qml=None)
    bron = stijlopslag.verbinding(*login_meting)
    (leeg,) = stijlopslag.lees(bron, "meting").stijlen
    assert stijlopslag.lees_qml(bron, leeg.id) == ""


@met_database
def test_lees_qml_en_pas_toe_op_de_echte_laag(login_meting, rij_van, project):  # noqa: F811
    rij_van("schrijver", tabel=TABEL, naam="rood", standaard=False, qml=qml_met_kleur("#ff0000"))
    login, authcfg = login_meting
    bron = stijlopslag.verbinding(login, authcfg)
    qgz = qgz_voor(HOST)
    controle = layers.check_database(qgz, authcfg)
    layers.import_layers(qgz, project, PID, "Proef", authcfg, database=controle)
    (rood,) = stijlopslag.lees(bron, "meting").stijlen
    qml, werkthread = in_werkthread(lambda: stijlopslag.lees_qml(bron, rood.id))
    (perceel,) = stijlopslag.lagen_voor(project, TABEL, KOLOM)
    assert werkthread and perceel.isValid()
    assert stijlopslag.pas_toe(perceel, rood.naam, qml)
    assert perceel.styleManager().currentStyle() == "rood" and vulkleur(perceel) == "#ff0000"
    assert stijlopslag.lees_qml(bron, 999999) == ""
