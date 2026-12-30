import pytest

from motomo.core.stijlen import (
    eigen_met_naam,
    eigen_standaarden,
    herkomst,
    kies_laag,
    naam_oordeel,
    per_laag,
    standaard_per_laag,
    uit_rijen,
)


def rij(id_, tabel, kolom, naam, standaard, eigenaar, bijgewerkt, van_mij):
    return [id_, tabel, kolom, naam, standaard, eigenaar, bijgewerkt, van_mij]


def test_herkomst():
    motomo, eigen, collega, eigen_met_motomo_naam = uit_rijen(
        [
            rij(1, "pand_actueel", "geometrie", "motomo: standaard", True, "vuller", "2026-12-01 10:00:00", False),
            rij(2, "pand_actueel", "geometrie", "bouwjaar", True, "ik", "2026-12-02 10:00:00", True),
            rij(3, "pand_actueel", "geometrie", "rood", False, "zij", "2026-12-03 10:00:00", False),
            rij(4, "pand_actueel", "geometrie", "motomo: van mij", False, "ik", "2026-12-04 10:00:00", True),
        ]
    )
    assert [herkomst(s) for s in (motomo, eigen, collega, eigen_met_motomo_naam)] == [
        "motomo",
        "eigen",
        "collega",
        "eigen",
    ]


def test_nieuwste_standaard_wint_tussen_logins():
    stijlen = uit_rijen(
        [
            rij(2, "pand_actueel", "geometrie", "bouwjaar", True, "ik", "2026-12-02 10:00:00", True),
            rij(3, "pand_actueel", "geometrie", "rood", True, "zij", "2026-12-03 10:00:00", False),
        ]
    )
    assert eigen_standaarden(stijlen)[("pand_actueel", "geometrie")].naam == "rood"


def test_motomo_en_niet_standaard_tellen_niet():
    stijlen = uit_rijen(
        [
            rij(1, "perceel", "geometrie", "motomo: standaard", True, "vuller", "2026-12-01 10:00:00", False),
            rij(5, "perceel", "geometrie", "groen", False, "ik", "2026-12-05 10:00:00", True),
        ]
    )
    assert eigen_standaarden(stijlen) == {}


def test_per_geometriekolom():
    stijlen = uit_rijen(
        [
            rij(6, "perceel", "geometrie_punt", "nummers", True, "ik", "2026-12-05 10:00:00", True),
        ]
    )
    assert set(eigen_standaarden(stijlen)) == {("perceel", "geometrie_punt")}


def test_kapotte_rij_overgeslagen():
    assert uit_rijen([[1, "pand"], rij("x", "pand", "geometrie", "a", True, "ik", "t", True)]) == ()


def test_een_lege_waarde_wordt_lege_tekst():
    # Een NULL uit de database is geen tekst (QGIS geeft een QVariant); hij mag niet als naam op een laag komen.
    (stijl,) = uit_rijen([rij(7, "pand", "geometrie", object(), True, object(), "t", None)])
    assert (stijl.naam, stijl.eigenaar, stijl.van_mij) == ("", "", False)


def test_standaard_valt_terug_op_motomo():
    stijlen = uit_rijen(
        [
            rij(1, "perceel", "geometrie", "motomo: standaard", True, "vuller", "2026-12-01 10:00:00", False),
            rij(2, "perceel", "geometrie", "groen", False, "ik", "2026-12-05 10:00:00", True),
        ]
    )
    assert standaard_per_laag(stijlen)[("perceel", "geometrie")].naam == "motomo: standaard"


def test_eigen_standaard_gaat_voor_motomo_ook_als_hij_ouder_is():
    stijlen = uit_rijen(
        [
            rij(1, "perceel", "geometrie", "motomo: standaard", True, "vuller", "2026-12-09 10:00:00", False),
            rij(2, "perceel", "geometrie", "groen", True, "ik", "2026-12-05 10:00:00", True),
        ]
    )
    assert standaard_per_laag(stijlen)[("perceel", "geometrie")].naam == "groen"


def test_de_nieuwste_standaard_wint_ook_met_het_kleinste_id():
    stijlen = uit_rijen(
        [
            rij(9, "perceel", "geometrie", "oud", True, "zij", "2026-12-01 10:00:00", False),
            rij(3, "perceel", "geometrie", "nieuw", True, "ik", "2026-12-08 10:00:00", True),
        ]
    )
    assert standaard_per_laag(stijlen)[("perceel", "geometrie")].naam == "nieuw"


def test_zonder_standaard_staat_de_laag_er_niet_in():
    stijlen = uit_rijen([rij(2, "perceel", "geometrie", "groen", False, "ik", "t", True)])
    assert standaard_per_laag(stijlen) == {}


def test_per_laag_groepeert_sorteert_en_noemt_de_kolom_alleen_bij_meer_kolommen():
    lagen = per_laag(
        uit_rijen(
            [
                rij(5, "perceel", "geometrie_punt", "nummers", True, "ik", "t", True),
                rij(4, "perceel", "geometrie", "Zand", False, "zij", "t", False),
                rij(3, "perceel", "geometrie", "aarde", False, "ik", "t", True),
                rij(2, "perceel", "geometrie", "motomo: standaard", True, "vuller", "t", False),
                rij(1, "pand_actueel", "geometrie", "motomo: standaard", True, "vuller", "t", False),
            ]
        )
    )
    assert [la.titel for la in lagen] == ["pand_actueel", "perceel (geometrie)", "perceel (geometrie_punt)"]
    assert [s.naam for s in lagen[1].stijlen] == ["motomo: standaard", "aarde", "Zand"]
    assert lagen[1].standaard.naam == "motomo: standaard" and lagen[2].standaard.naam == "nummers"


def test_kies_laag():
    assert kies_laag(["a", "b"], {"b"}) == "b"
    assert kies_laag(["a", "b"], {"x"}) == "a"
    assert kies_laag(["a", "b"], set()) == "a"
    assert kies_laag([], {"b"}) is None


def laag_met(*rijen):
    (laag,) = per_laag(uit_rijen(rijen))
    return laag


LAAG = (
    rij(1, "perceel", "geometrie", "motomo: standaard", True, "vuller", "t", False),
    rij(2, "perceel", "geometrie", "rood", False, "zij", "t", False),
    rij(3, "perceel", "geometrie", "groen", False, "ik", "t", True),
)


@pytest.mark.parametrize(
    "naam, oordeel",
    [
        ("", "leeg"),
        ("motomo: iets", "motomo"),
        ("Motomo : iets", "motomo"),
        ("MOTOMO:", "motomo"),
        ("motomo standaard", "nieuw"),
        ("rood", "collega"),
        ("groen", "overschrijven"),
        ("Groen", "nieuw"),
        ("blauw", "nieuw"),
    ],
)
def test_naam_oordeel(naam, oordeel):
    assert naam_oordeel(naam, laag_met(*LAAG)) == oordeel


def test_eigen_met_naam_kiest_bij_dubbele_namen_het_grootste_id():
    laag = laag_met(*LAAG, rij(9, "perceel", "geometrie", "groen", False, "ik", "t", True))
    assert eigen_met_naam(laag, "groen").id == 9
    assert eigen_met_naam(laag, "rood") is None


def test_een_laag_zonder_stijl_staat_in_de_lijst_als_hij_gevraagd_is():
    lagen = per_laag(uit_rijen(LAAG), ook=[("pand_actueel", "geometrie"), ("perceel", "geometrie")])
    assert [(la.titel, len(la.stijlen), la.standaard is None) for la in lagen] == [
        ("pand_actueel", 0, True),
        ("perceel", 3, False),
    ]
