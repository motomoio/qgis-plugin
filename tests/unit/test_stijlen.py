from motomo.core.stijlen import eigen_standaarden, herkomst, uit_rijen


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
