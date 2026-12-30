# SPDX-License-Identifier: GPL-2.0-or-later
"""Eigen stijlen schrijven in `public.layer_styles`, tegen de rijbeveiliging van een echte PostGIS (motomoio/core#4782).

Draait met dezelfde database als test_eigen_stijl.py (CI-job `herverbinden`, `scripts/ci/postgis-tls.sh`); zonder die
omgeving wordt de module overgeslagen. Drie logins: `schrijver` is het lid dat schrijft, `meting` een lid dat alleen
leest, en `vuller` is motomo (namen met `motomo: `) of een collega (andere namen). Elke test kijkt als beheerder naar
wat er echt in de tabel staat: QGIS meldt ook succes als de rijbeveiliging het schrijven tegenhield.
"""

import pytest
from fakes import json_response
from qgis.core import Qgis, QgsApplication, QgsProviderRegistry
from test_eigen_stijl import (
    KOLOM,
    PID,
    SCHRIJVER,
    TABEL,
    project,  # noqa: F401 - fixture
    rij_van,  # noqa: F401 - fixture
)
from test_herverbinden import BEHEER, HOST, WACHTWOORD, qgz_voor
from test_layers import qml_met_kleur, vulkleur
from test_ongeldige_laag import in_werkthread
from test_projects_tab import tabs_sluiten  # noqa: F401 - autouse: de tabs na elke test sluiten
from test_stijlen_tab import StijlOpzet, klik, regels, rijknoppen
from test_stijlopslag import (
    BUITEN_SLD,
    pg_omgeving,  # noqa: F401 - fixture
)
from test_zet_op import ZetOpRoutes

from motomo.api.catalog import DbLogin
from motomo.core import layers, stijlen, stijlopslag
from motomo.ui import stijlen_tab

pytestmark = [
    pytest.mark.skipif(
        not (HOST and WACHTWOORD and BEHEER and SCHRIJVER), reason="geen PostGIS (scripts/ci/postgis-tls.sh)"
    ),
    pytest.mark.echte_lagen,
]

WACHTWOORDEN = {"meting": WACHTWOORD, "vuller": BEHEER, "schrijver": SCHRIJVER, "postgres": BEHEER}
SLD = "<sld/>"
TYPE = Qgis.WkbType.Polygon  # het geometrietype van `perceel` in de testdatabase


class GetalMetTekst(int):
    """Een `int` die als tekst iets anders is dan een getal."""

    def __str__(self):
        return "1', true); delete from public.layer_styles; select set_config('motomo.stijl', '1"


GEEN_ID = ["1", "1; delete from public.layer_styles", True, 1.0, GetalMetTekst(1)]
RIJ_ACTIES = [stijlopslag.maak_standaard, stijlopslag.geen_standaard, stijlopslag.verwijder]


@pytest.fixture
def rood() -> str:
    return qml_met_kleur("#ff0000")


@pytest.fixture
def donkerrood() -> str:
    return qml_met_kleur("#aa0000")


@pytest.fixture
def bron(pg_omgeving):  # noqa: F811
    """De verbindingstekst van de plugin voor deze login; standaard met een eigen database-id per login. Alleen op de
    hoofdthread aanroepen."""
    gemaakt = set()

    def maak(login, database_id=None):
        db_login = DbLogin(login, WACHTWOORDEN[login], HOST, 5432, "klant", "verify-full")
        authcfg = layers.ensure_db_authcfg(db_login, database_id or f"db-schrijven-{login}")
        gemaakt.add(authcfg)
        return stijlopslag.verbinding(db_login, authcfg)

    yield maak
    for authcfg in gemaakt:
        QgsApplication.authManager().removeAuthenticationConfig(authcfg)


def rijen():
    """Wat er echt staat, op id: (id, naam, eigenaar, standaard, md5 van de QML, bijgewerkt, soort geometrie)."""
    import psycopg2

    # De beheerlogin van de test zelf; de plugin verbindt nooit zo.
    c = psycopg2.connect(host=HOST, dbname="klant", user="postgres", password=BEHEER, sslmode="require")
    try:
        cursor = c.cursor()
        cursor.execute(
            "SELECT id, stylename, owner, useasdefault, md5(styleqml::text), update_time, type "
            "FROM motomo_stijlen.layer_styles ORDER BY id"
        )
        return cursor.fetchall()
    finally:
        c.close()


def id_van(naam):
    (stijl_id,) = [r[0] for r in rijen() if r[1] == naam]
    return stijl_id


def standaard(verbinding, gebruiker):
    return stijlen.standaard_per_laag(stijlopslag.lees(verbinding, gebruiker).stijlen)[(TABEL, KOLOM)].naam


def perceel_van_schrijver(bron, project):  # noqa: F811
    """De verbinding van `schrijver` en de echte laag `perceel` in het project, met diezelfde login."""
    verbinding = bron("schrijver")
    login = DbLogin("schrijver", SCHRIJVER, HOST, 5432, "klant", "verify-full")
    authcfg = layers.ensure_db_authcfg(login, "db-schrijven-schrijver")
    qgz = qgz_voor(HOST)
    layers.import_layers(qgz, project, PID, "Proef", authcfg, database=layers.check_database(qgz, authcfg))
    (perceel,) = stijlopslag.lagen_voor(project, TABEL, KOLOM)
    assert perceel.isValid()
    return verbinding, perceel


def bewaar_van(verbinding, laag, naam, was_standaard=None):
    qml, sld = stijlopslag.stijl_van(laag)
    return stijlopslag.bewaar(
        verbinding, "schrijver", TABEL, KOLOM, laag.wkbType(), naam, qml, sld, was_standaard=was_standaard
    )


# `saveStyleToDatabase` is verouderd; het is de aanroep uit docs/METING.md, "Stijlen schrijven".
QGIS_BEWAART = pytest.mark.filterwarnings("ignore:.*saveStyleToDatabase:DeprecationWarning")


@QGIS_BEWAART
def test_een_bewaarde_rij_heeft_het_geometrietype_dat_qgis_zelf_opschrijft(bron, rij_van, project):  # noqa: F811
    verbinding, perceel = perceel_van_schrijver(bron, project)
    perceel.saveStyleToDatabase("van qgis", "", False, "")
    assert bewaar_van(verbinding, perceel, "van de plugin") is True
    assert [(r[1], r[6]) for r in rijen()] == [("van qgis", "Polygon"), ("van de plugin", "Polygon")]


@QGIS_BEWAART
def test_een_eigen_standaard_uit_qgis_overschrijven_laat_een_rij_over(bron, rij_van, project, rood):  # noqa: F811
    """De eerste stijl komt uit QGIS zelf en niet uit `rij_van`: die laat `type` leeg, en een lege `type` past in QGIS
    bij elk geometrietype. Daarmee valt een verkeerd type bij het overschrijven niet op."""
    verbinding, perceel = perceel_van_schrijver(bron, project)
    perceel.saveStyleToDatabase("mijn", "", True, "")
    (voor,) = rijen()
    assert voor[3] is True
    assert stijlopslag.pas_toe(perceel, "rood", rood)
    assert bewaar_van(verbinding, perceel, "mijn", was_standaard=voor[0]) is True
    (na,) = rijen()
    assert na[:4] == voor[:4] and na[4] != voor[4]
    assert stijlopslag.lees_qml(verbinding, na[0]).strip() == stijlopslag.stijl_van(perceel)[0].strip()


def test_qgis_vindt_de_bewaarde_standaard_voor_de_laag(bron, rij_van, project, rood):  # noqa: F811
    verbinding, perceel = perceel_van_schrijver(bron, project)
    assert stijlopslag.pas_toe(perceel, "rood", rood)
    assert bewaar_van(verbinding, perceel, "mijn") is True
    mijn = id_van("mijn")
    assert stijlopslag.maak_standaard(verbinding, "schrijver", mijn) is True
    gevonden = QgsProviderRegistry.instance().providerMetadata("postgres").loadStyle(perceel.source(), "")
    assert gevonden and gevonden == stijlopslag.lees_qml(verbinding, mijn)


def test_maak_standaard_zet_je_andere_standaarden_op_die_laag_uit(bron, rij_van, rood):  # noqa: F811
    toen = "2026-12-01 10:00:00"
    rij_van("schrijver", tabel=TABEL, naam="A", standaard=True, qml=rood, bijgewerkt=toen)
    rij_van("schrijver", tabel=TABEL, naam="B", standaard=True, qml=rood, bijgewerkt=toen)
    rij_van("schrijver", tabel="pand", naam="C", standaard=True, qml=rood, bijgewerkt=toen)
    rij_van("schrijver", tabel=TABEL, naam="andere kolom", standaard=True, qml=rood, bijgewerkt=toen, kolom="punt")
    rij_van("vuller", tabel=TABEL, naam="D", standaard=True, qml=rood, bijgewerkt=toen)
    voor = {r[1]: r for r in rijen()}
    assert stijlopslag.maak_standaard(bron("schrijver"), "schrijver", voor["A"][0]) is True
    na = {r[1]: r for r in rijen()}
    assert na["A"][3] is True and na["A"][5] > voor["A"][5]
    assert na["B"][3] is False and na["B"][5] == voor["B"][5]
    assert all(na[naam] == voor[naam] for naam in ("C", "andere kolom", "D"))


def test_maak_standaard_werkt_ook_op_een_tabel_zonder_geometriekolom(bron, rij_van, rood):  # noqa: F811
    for naam in ("A", "B"):
        rij_van("schrijver", tabel="perceel__eigendom", naam=naam, standaard=True, qml=rood, kolom=None)
    assert stijlopslag.maak_standaard(bron("schrijver"), "schrijver", id_van("A")) is True
    assert {r[1]: r[3] for r in rijen()} == {"A": True, "B": False}


def test_maak_standaard_op_de_rij_van_een_collega_laat_ook_je_eigen_rijen_staan(bron, rij_van, rood):  # noqa: F811
    rij_van("schrijver", tabel=TABEL, naam="mijn", standaard=True, qml=rood)
    rij_van("vuller", tabel=TABEL, naam="van collega", standaard=False, qml=rood)
    voor = rijen()
    assert stijlopslag.maak_standaard(bron("schrijver"), "schrijver", id_van("van collega")) is False
    assert rijen() == voor


def test_het_schrijfrecht_komt_uit_de_database(bron):
    assert stijlopslag.lees(bron("schrijver"), "schrijver").schrijven is True
    assert stijlopslag.lees(bron("meting"), "meting").schrijven is False


def test_bewaren_maakt_een_eigen_rij_die_geen_standaard_is(bron, rij_van, rood):  # noqa: F811
    rij_van("vuller", tabel=TABEL, naam="motomo: standaard", standaard=True, qml=rood)
    verbinding = bron("schrijver")
    gelukt, werkthread = in_werkthread(
        lambda: stijlopslag.bewaar(verbinding, "schrijver", TABEL, KOLOM, TYPE, "mijn", rood, SLD)
    )
    assert gelukt is True and werkthread
    (mijn,) = [r for r in rijen() if r[1] == "mijn"]
    assert mijn[2] == "schrijver" and mijn[3] is False
    assert standaard(verbinding, "schrijver") == "motomo: standaard"


def test_bewaren_met_de_stijl_van_een_echte_laag(bron, rij_van, project, rood):  # noqa: F811
    verbinding = bron("schrijver")
    authcfg = layers.ensure_db_authcfg(
        DbLogin("schrijver", SCHRIJVER, HOST, 5432, "klant", "verify-full"), "db-schrijven-schrijver"
    )
    qgz = qgz_voor(HOST)
    layers.import_layers(qgz, project, PID, "Proef", authcfg, database=layers.check_database(qgz, authcfg))
    (perceel,) = stijlopslag.lagen_voor(project, TABEL, KOLOM)
    assert perceel.isValid() and stijlopslag.pas_toe(perceel, "rood", rood)
    qml, sld = stijlopslag.stijl_van(perceel)
    assert stijlopslag.bewaar(verbinding, "schrijver", TABEL, KOLOM, TYPE, "van de laag", qml, sld) is True
    (rij,) = stijlopslag.lees(verbinding, "schrijver").stijlen
    assert rij.van_mij
    perceel.styleManager().setCurrentStyle("standaard")
    assert vulkleur(perceel) != "#ff0000"
    assert stijlopslag.pas_toe(perceel, "terug", stijlopslag.lees_qml(verbinding, rij.id))
    assert vulkleur(perceel) == "#ff0000"


def test_overschrijven_van_een_eigen_standaard_houdt_de_standaard_en_de_andere_vlaggen(
    bron,
    rij_van,  # noqa: F811
    rood,
    donkerrood,
):
    rij_van("schrijver", tabel=TABEL, naam="mijn", standaard=True, qml=rood)
    rij_van("schrijver", tabel=TABEL, naam="ander", standaard=True, qml=rood)
    voor = {r[1]: r for r in rijen()}
    assert stijlopslag.bewaar(
        bron("schrijver"), "schrijver", TABEL, KOLOM, TYPE, "mijn", donkerrood, SLD, was_standaard=voor["mijn"][0]
    )
    na = {r[1]: r for r in rijen()}
    assert len(rijen()) == 2 and na["ander"] == voor["ander"]
    assert na["mijn"][3] is True
    assert na["mijn"][4] != voor["mijn"][4] and na["mijn"][5] == voor["mijn"][5]  # nieuwe QML, zelfde tijd


@pytest.mark.parametrize("soort", BUITEN_SLD)
def test_bewaren_van_een_stijl_die_sld_niet_kent(bron, rij_van, soort):  # noqa: F811
    qml, sld = stijlopslag.stijl_van(BUITEN_SLD[soort]())
    assert stijlopslag.bewaar(bron("schrijver"), "schrijver", TABEL, KOLOM, TYPE, soort, qml, sld) is True
    assert [(r[1], r[2]) for r in rijen()] == [(soort, "schrijver")]


@pytest.fixture
def opgeslagen(monkeypatch):
    """De namen waarvoor `saveStyle` van QGIS echt is aangeroepen."""
    namen, echt = [], stijlopslag._sla_op

    def sla_op(provider, bron, naam, qml, sld):
        namen.append(naam)
        return echt(provider, bron, naam, qml, sld)

    monkeypatch.setattr(stijlopslag, "_sla_op", sla_op)
    return namen


# Voor `postgres` geldt de rijbeveiliging niet: daar houdt alleen de controle van `bewaar` het tegen.
@pytest.mark.parametrize("login", ["schrijver", "postgres"])
def test_bewaren_op_de_naam_van_een_collega_schrijft_niets(
    bron,
    rij_van,  # noqa: F811
    opgeslagen,
    rood,
    donkerrood,
    login,
):
    rij_van("vuller", tabel=TABEL, naam="van collega", standaard=False, qml=rood)
    voor = rijen()
    assert stijlopslag.bewaar(bron(login), login, TABEL, KOLOM, TYPE, "van collega", donkerrood, SLD) is False
    assert rijen() == voor
    assert opgeslagen == []


def test_de_naam_van_een_collega_op_een_andere_laag_is_vrij(bron, rij_van, opgeslagen, rood):  # noqa: F811
    rij_van("vuller", tabel="pand", naam="zelfde", standaard=False, qml=rood)
    rij_van("vuller", tabel=TABEL, naam="zelfde", standaard=False, qml=rood, kolom="andere_kolom")
    assert stijlopslag.bewaar(bron("schrijver"), "schrijver", TABEL, KOLOM, TYPE, "zelfde", rood, SLD) is True
    assert opgeslagen == ["zelfde"] and [r[2] for r in rijen()] == ["vuller", "vuller", "schrijver"]


def test_bewaren_is_niet_gelukt_als_de_standaard_niet_terugkomt(bron, rij_van, rood, donkerrood):  # noqa: F811
    rij_van("vuller", tabel=TABEL, naam="van collega", standaard=False, qml=rood)
    rij_van("schrijver", tabel=TABEL, naam="mijn", standaard=True, qml=rood)
    voor = {r[1]: r for r in rijen()}
    van_een_ander = voor["van collega"][0]
    assert (
        stijlopslag.bewaar(
            bron("schrijver"), "schrijver", TABEL, KOLOM, TYPE, "mijn", donkerrood, SLD, was_standaard=van_een_ander
        )
        is False
    )
    na = {r[1]: r for r in rijen()}
    assert na["van collega"] == voor["van collega"]
    assert na["mijn"][4] != voor["mijn"][4] and na["mijn"][3] is False  # wel bewaard, de vlag is weg


def test_een_lezend_lid_bewaart_niets(bron, rij_van, rood):  # noqa: F811
    assert stijlopslag.bewaar(bron("meting"), "meting", TABEL, KOLOM, TYPE, "mijn", rood, SLD) is False
    assert rijen() == []


def test_wie_het_laatst_een_standaard_kiest_wint(bron, rij_van, rood):  # noqa: F811
    rij_van("schrijver", tabel=TABEL, naam="mijn", standaard=True, qml=rood, bijgewerkt="2026-12-01 10:00:00")
    rij_van("vuller", tabel=TABEL, naam="van collega", standaard=True, qml=rood, bijgewerkt="2026-12-05 10:00:00")
    verbinding = bron("schrijver")
    assert standaard(verbinding, "schrijver") == "van collega"
    mijn = id_van("mijn")
    assert stijlopslag.maak_standaard(verbinding, "schrijver", mijn) is True
    assert standaard(verbinding, "schrijver") == "mijn"
    assert stijlopslag.geen_standaard(verbinding, "schrijver", mijn) is True
    assert standaard(verbinding, "schrijver") == "van collega"


@pytest.mark.parametrize("actie", RIJ_ACTIES)
@pytest.mark.parametrize("naam", ["motomo: standaard", "van collega"])
@pytest.mark.parametrize("vlag", [True, False])
def test_een_rij_van_een_ander_blijft_onaangeroerd(bron, rij_van, rood, actie, naam, vlag):  # noqa: F811
    rij_van("vuller", tabel=TABEL, naam=naam, standaard=vlag, qml=rood)
    voor = rijen()
    assert actie(bron("schrijver"), "schrijver", voor[0][0]) is False
    assert rijen() == voor


@pytest.mark.parametrize("actie", RIJ_ACTIES)
def test_ook_zonder_rijbeveiliging_blijft_de_rij_van_een_ander_staan(bron, rij_van, rood, actie):  # noqa: F811
    """Voor een superuser geldt de rijbeveiliging niet; dan houdt `owner = current_user` in de opdracht het tegen."""
    rij_van("vuller", tabel=TABEL, naam="van collega", standaard=False, qml=rood)
    voor = rijen()
    assert actie(bron("postgres"), "postgres", voor[0][0]) is False
    assert rijen() == voor


def test_verwijderen_haalt_alleen_de_eigen_rij_weg(bron, rij_van, rood):  # noqa: F811
    rij_van("vuller", tabel=TABEL, naam="van collega", standaard=False, qml=rood)
    rij_van("schrijver", tabel=TABEL, naam="mijn", standaard=False, qml=rood)
    rij_van("schrijver", tabel=TABEL, naam="ook mijn", standaard=False, qml=rood)
    mijn = id_van("mijn")
    assert stijlopslag.verwijder(bron("schrijver"), "schrijver", mijn) is True
    assert [r[1] for r in rijen()] == ["van collega", "ook mijn"]
    assert stijlopslag.verwijder(bron("schrijver"), "schrijver", mijn) is False  # de rij is al weg


@pytest.mark.parametrize("actie", RIJ_ACTIES)
def test_een_lezend_lid_wijzigt_niets(bron, rij_van, rood, actie):  # noqa: F811
    rij_van("schrijver", tabel=TABEL, naam="mijn", standaard=False, qml=rood)
    voor = rijen()
    # Zonder schrijfrecht geeft de database een fout, geen nul rijen.
    with pytest.raises(stijlopslag.Onbereikbaar):
        actie(bron("meting"), "meting", voor[0][0])
    assert rijen() == voor


@pytest.mark.parametrize("stijl_id", [*GEEN_ID, None], ids=repr)
@pytest.mark.parametrize("actie", RIJ_ACTIES)
def test_een_id_dat_geen_geheel_getal_is_gaat_niet_naar_de_database(
    bron,
    rij_van,  # noqa: F811
    rood,
    actie,
    stijl_id,
):
    rij_van("schrijver", tabel=TABEL, naam="mijn", standaard=False, qml=rood)
    voor = rijen()
    with pytest.raises(TypeError):
        actie(bron("schrijver"), "schrijver", stijl_id)
    assert rijen() == voor


@pytest.mark.parametrize("was_standaard", GEEN_ID, ids=repr)
def test_bewaren_met_een_id_dat_geen_geheel_getal_is_bewaart_niets(bron, rij_van, rood, was_standaard):  # noqa: F811
    with pytest.raises(TypeError):
        stijlopslag.bewaar(
            bron("schrijver"), "schrijver", TABEL, KOLOM, TYPE, "mijn", rood, SLD, was_standaard=was_standaard
        )
    assert rijen() == []


def _bewaar_over_mijn(verbinding, gebruiker, stijl_id):
    return stijlopslag.bewaar(
        verbinding, gebruiker, TABEL, KOLOM, TYPE, "van vuller", qml_met_kleur("#aa0000"), SLD, was_standaard=stijl_id
    )


@pytest.mark.parametrize("actie", [_bewaar_over_mijn, *RIJ_ACTIES])
def test_na_een_wissel_van_lid_schrijft_de_verbinding_van_het_vorige_lid_niets(bron, rij_van, rood, actie):  # noqa: F811
    """Eén auth-configuratie per database: de verbindingstekst blijft gelijk en QGIS geeft de open verbinding van het
    vorige lid terug."""
    rij_van("vuller", tabel=TABEL, naam="van vuller", standaard=True, qml=rood)
    voor = rijen()
    vorige = bron("schrijver", "db-wissel")
    assert stijlopslag.lees(vorige, "schrijver").beschikbaar
    nu = bron("vuller", "db-wissel")
    assert nu == vorige
    with pytest.raises(stijlopslag.AndereLogin) as gevangen:
        actie(nu, "vuller", voor[0][0])
    assert rijen() == voor
    assert "schrijver" not in str(gevangen.value) and "vuller" not in str(gevangen.value)


@pytest.mark.parametrize("actie", [_bewaar_over_mijn, *RIJ_ACTIES])
def test_schrijven_met_een_geweigerde_login_is_onbereikbaar(bron, rij_van, monkeypatch, actie):  # noqa: F811
    monkeypatch.setitem(WACHTWOORDEN, "schrijver", "verkeerd")
    with pytest.raises(stijlopslag.Onbereikbaar) as gevangen:
        actie(bron("schrijver", "db-schrijven-fout"), "schrijver", 1)
    assert "schrijver" not in str(gevangen.value)
    # Ook een traceback in het log noemt de databasefout niet.
    assert gevangen.value.__cause__ is None and gevangen.value.__suppress_context__


def test_het_tabblad_van_het_schrijvende_lid_tegen_de_echte_database(bron, rij_van, project, rood):  # noqa: F811
    """De knoppen van het tabblad, van de login uit de catalogus tot de rijen in de tabel."""
    rij_van("vuller", tabel=TABEL, naam="motomo: standaard", standaard=True, qml=rood)
    rij_van("vuller", tabel=TABEL, naam="van collega", standaard=False, qml=rood)
    van_vuller = rijen()
    verbinding = bron("schrijver", "db1")  # de database uit de levering van `ZetOpRoutes`
    login = DbLogin("schrijver", SCHRIJVER, HOST, 5432, "klant", "verify-full")
    authcfg = layers.ensure_db_authcfg(login, "db1")
    qgz = qgz_voor(HOST)
    layers.import_layers(qgz, project, PID, "Proef", authcfg, database=layers.check_database(qgz, authcfg))
    antwoord = {
        "username": login.username,
        "password": login.password,
        "host": login.host,
        "port": login.port,
        "database": login.database,
        "sslMode": login.ssl_mode,
    }
    o = StijlOpzet(routes=ZetOpRoutes(login=json_response(200, antwoord)), namen=["mijn"])

    def perceel():
        return dict(regels(o))[TABEL]

    o.laad()
    assert o.meldingen == [] and o.tab._verbinding == verbinding
    assert perceel() == [("motomo: standaard", "motomo", "●"), ("van collega", "collega", "")]
    for stijl_id, hint in zip(
        (id_van("motomo: standaard"), id_van("van collega")), (stijlen_tab.VAN_MOTOMO_TIP, stijlen_tab.VAN_COLLEGA_TIP)
    ):
        o.kies(stijl_id)
        assert [(k.isEnabled(), k.toolTip()) for k in rijknoppen(o)] == [(False, hint)] * 3

    o.kies_laag(TABEL)
    klik(o, o.tab.opslaan)
    assert o.succes == ["mijn is opgeslagen als eigen stijl van perceel."] and o.meldingen == []
    assert rijen()[:2] == van_vuller
    assert [r[1:4] for r in rijen()[2:]] == [("mijn", "schrijver", False)]
    mijn = id_van("mijn")
    assert o.tab._gekozen_id() == mijn

    klik(o, o.tab.maak_standaard)
    assert o.succes[1:] == ["mijn is nu de standaard van perceel."] and o.meldingen == []
    assert rijen()[:2] == van_vuller and [r[:4] for r in rijen()[2:]] == [(mijn, "mijn", "schrijver", True)]
    assert perceel() == [("motomo: standaard", "motomo", ""), ("mijn", "eigen", "●"), ("van collega", "collega", "")]

    klik(o, o.tab.geen_standaard)
    assert o.succes[2:] == ["mijn is geen standaard meer van perceel."] and o.meldingen == []
    assert rijen()[:2] == van_vuller and [r[:4] for r in rijen()[2:]] == [(mijn, "mijn", "schrijver", False)]
    assert perceel()[0] == ("motomo: standaard", "motomo", "●")

    klik(o, o.tab.verwijderen)
    assert o.succes[3:] == ["mijn is verwijderd."] and o.meldingen == [] and len(o.bevestigingen) == 1
    assert rijen() == van_vuller
    assert perceel() == [("motomo: standaard", "motomo", "●"), ("van collega", "collega", "")]
