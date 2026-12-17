# SPDX-License-Identifier: GPL-2.0-or-later
"""De TLS-wortels voor de lagen van motomo (docs/METING.md, "TLS")."""

import os
import re
import stat

import pytest
from qgis.core import QgsApplication

from motomo.core import tls

SYSTEEMBREDE_SERVICEBESTANDEN = tls.systeembrede_servicebestanden  # de echte, vóór de fixtures hem vervangen


@pytest.fixture(autouse=True)
def schone_omgeving(monkeypatch, tmp_path):
    monkeypatch.delenv("PGSSLROOTCERT", raising=False)
    monkeypatch.setattr(tls, "pg_map", lambda: str(tmp_path / "pg"))
    monkeypatch.setattr(tls, "systeembrede_servicebestanden", lambda: [])
    monkeypatch.setenv("PGSYSCONFDIR", "")  # zo zet monkeypatch hem na de test terug zoals hij was
    monkeypatch.delenv("PGSYSCONFDIR")


def test_ensure_tls_roots_zet_geen_pgsslrootcert_in_de_omgeving():
    # Gemeten: PGSSLROOTCERT=system laat elke andere verbinding met sslmode disable, allow of require mislukken.
    tls.ensure_tls_roots()
    assert "PGSSLROOTCERT" not in os.environ


def test_ensure_tls_roots_laat_een_gezette_pgsslrootcert_staan(monkeypatch):
    monkeypatch.setenv("PGSSLROOTCERT", "/etc/eigen/root.crt")
    tls.ensure_tls_roots()
    assert os.environ["PGSSLROOTCERT"] == "/etc/eigen/root.crt"


def test_ensure_tls_roots_is_herhaalbaar():
    tls.ensure_tls_roots()
    tls.ensure_tls_roots()
    assert "PGSSLROOTCERT" not in os.environ


def test_de_vertrouwde_wortels_van_qgis_bevatten_de_systeemwortels():
    # Hierop leunt de weg: de Basic-methode schrijft deze lijst als sslrootcert bij sslmode=verify-full.
    tls.ensure_tls_roots()
    assert tls.trusted_root_count() > 0
    assert tls.trusted_root_count() == len(QgsApplication.authManager().trustedCaCertsCache())


def test_zonder_wortels_komt_er_een_waarschuwing_in_het_logboek(monkeypatch):
    meldingen = []
    monkeypatch.setattr(tls, "trusted_root_count", lambda: 0)
    monkeypatch.setattr(tls, "_log", meldingen.append)
    tls.ensure_tls_roots()
    assert meldingen == [tls.GEEN_WORTELS]


# -- de service met host, sslmode en wortels ---------------------------------------------------------------


@pytest.fixture
def map_(tmp_path, monkeypatch):
    pad = tmp_path / "profiel met spatie" / "motomo" / "pg"
    monkeypatch.setattr(tls, "pg_map", lambda: str(pad))
    monkeypatch.setattr(tls, "systeembrede_servicebestanden", lambda: [])
    monkeypatch.setenv("PGSYSCONFDIR", "")  # zo zet monkeypatch hem na de test terug zoals hij was
    monkeypatch.delenv("PGSYSCONFDIR")
    return pad


def secties(pad):
    return re.findall(r"^\[(.+)\]$", (pad / "pg_service.conf").read_text(encoding="utf-8"), re.M)


def test_ensure_tls_roots_zet_pgsysconfdir_naar_de_eigen_map(map_):
    tls.ensure_tls_roots()
    assert os.environ["PGSYSCONFDIR"] == str(map_)
    assert tls.service_available()
    assert (map_ / "pg_service.conf").exists()


def test_het_wortelbestand_bevat_de_vertrouwde_wortels_van_qgis(map_):
    tls.ensure_tls_roots()
    pem = (map_ / "wortels.pem").read_text(encoding="ascii")
    assert pem.count("-----BEGIN CERTIFICATE-----") == len(QgsApplication.authManager().trustedCaCerts()) > 0


def test_een_eigen_pgsysconfdir_blijft_staan_en_er_komt_geen_service(map_, monkeypatch, tmp_path):
    meldingen = []
    monkeypatch.setattr(tls, "_log", meldingen.append)
    monkeypatch.setenv("PGSYSCONFDIR", str(tmp_path / "van-de-gebruiker"))
    tls.ensure_tls_roots()
    assert os.environ["PGSYSCONFDIR"] == str(tmp_path / "van-de-gebruiker")
    assert meldingen == [tls.EIGEN_PGSYSCONFDIR]
    assert tls.ensure_service("abc1234", "db.example", 5432, "verify-full") is None
    assert tls.service_for("abc1234") is None
    assert not (tmp_path / "van-de-gebruiker").exists()


def test_ensure_service_schrijft_host_poort_sslmode_en_wortels(map_):
    tls.ensure_tls_roots()
    naam = tls.ensure_service("abc1234", "data-utrecht.db.motomo.invalid", 5432, "verify-full")
    assert naam == "motomo-abc1234" == tls.service_for("abc1234")
    inhoud = (map_ / "pg_service.conf").read_text(encoding="utf-8")
    assert inhoud.startswith(
        "[motomo-abc1234]\nhost=data-utrecht.db.motomo.invalid\nport=5432\nsslmode=verify-full\n"
        f"sslrootcert={map_ / 'wortels.pem'}\n"
    )
    assert not re.search(r"^(user|password)=", inhoud, re.M)


def test_services_blijven_bij_een_tweede_database_en_een_nieuwe_start(map_):
    tls.ensure_tls_roots()
    tls.ensure_service("abc1234", "a.example", 5432, "verify-full")
    tls.ensure_service("def5678", "b.example", 6432, "verify-full")
    tls.ensure_service("abc1234", "a2.example", 5432, "verify-full")
    tls.ensure_tls_roots()  # een volgende start van QGIS
    assert secties(map_) == ["motomo-abc1234", "motomo-def5678"]
    inhoud = (map_ / "pg_service.conf").read_text(encoding="utf-8")
    assert "host=a2.example" in inhoud and "port=6432" in inhoud and "a.example" not in inhoud


def test_de_systeembrede_services_van_de_gebruiker_worden_overgenomen(map_, monkeypatch, tmp_path):
    # Met PGSYSCONFDIR leest libpq het systeembrede bestand niet meer (gemeten); de services erin blijven werken.
    systeem = tmp_path / "pg_service.conf"
    systeem.write_text("[eigen]\nhost=intern\nsslmode=disable\n", encoding="utf-8")
    monkeypatch.setattr(tls, "systeembrede_servicebestanden", lambda: [str(systeem)])
    tls.ensure_tls_roots()
    tls.ensure_service("abc1234", "db.example", 5432, "verify-full")
    assert secties(map_) == ["motomo-abc1234", "eigen"]
    assert "[eigen]\nhost=intern\nsslmode=disable\n" in (map_ / "pg_service.conf").read_text(encoding="utf-8")
    assert tls.service_for("eigen") is None  # alleen de eigen services tellen


def test_wat_niet_in_een_service_past_geeft_geen_service(map_):
    tls.ensure_tls_roots()
    assert tls.ensure_service("abc1234", "db.example\nsslmode=disable", 5432, "verify-full") is None
    assert tls.ensure_service("abc1234", "", 5432, "verify-full") is None
    assert tls.ensure_service("abc1234", "db.example", 5432, "onbekend") is None
    assert secties(map_) == []


def test_de_servicenaam_bevat_alleen_veilige_tekens():
    assert tls.service_name("ab]c d\n") == "motomo-ab-c-d-"


# -- herstelronde 1 (review I1-I4, I6, M1) ------------------------------------------------------------------


def logboek(monkeypatch):
    meldingen = []
    monkeypatch.setattr(tls, "_log", meldingen.append)
    return meldingen


def test_de_bestanden_zijn_alleen_voor_de_eigenaar(map_):
    # I2: de overgenomen systeembrede services kunnen een password= bevatten.
    tls.ensure_tls_roots()
    tls.ensure_service("abc1234", "db.example", 5432, "verify-full")
    assert stat.S_IMODE(os.stat(map_).st_mode) == 0o700
    for naam in ("pg_service.conf", "motomo-services.conf", "wortels.pem"):
        assert stat.S_IMODE(os.stat(map_ / naam).st_mode) == 0o600, naam
    assert [p.name for p in map_.iterdir() if p.name.startswith(".nieuw")] == []


def test_een_map_die_niet_te_schrijven_is_laat_de_plugin_laden_met_de_oude_bron(map_, monkeypatch):
    # I3: geen traceback uit initGui; PGSYSCONFDIR blijft ongezet, dus geen service en de oude bron.
    meldingen = logboek(monkeypatch)

    def weigert(pad, tekst):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(tls, "_schrijf", weigert)
    tls.ensure_tls_roots()
    assert "PGSYSCONFDIR" not in os.environ
    assert tls.service_for("abc1234") is None
    assert meldingen == [tls.NIET_GESCHREVEN.format(fout="PermissionError: Permission denied")]


def test_ensure_service_geeft_bij_een_schrijffout_de_terugval(map_, monkeypatch):
    tls.ensure_tls_roots()
    meldingen = logboek(monkeypatch)

    def vol(pad, tekst):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(tls, "_schrijf", vol)
    assert tls.ensure_service("abc1234", "db.example", 5432, "verify-full") is None
    assert meldingen == [tls.NIET_GESCHREVEN.format(fout="OSError: No space left on device")]


def test_vervangen_wordt_herhaald_zolang_het_doel_bezet_is(map_, monkeypatch):
    # I3: op Windows faalt os.replace zolang libpq het bestand open heeft.
    echt, pogingen = os.replace, []

    def bezet(bron, doel):
        pogingen.append(doel)
        if len(pogingen) < 3:
            raise PermissionError(13, "in gebruik")
        echt(bron, doel)

    monkeypatch.setattr(tls.os, "replace", bezet)
    tls._schrijf(str(map_ / "proef.conf"), "x\n")
    assert (map_ / "proef.conf").read_text() == "x\n"
    assert len(pogingen) == 3
    assert [p.name for p in map_.iterdir() if p.name.startswith(".nieuw")] == []


def test_twee_schrijvers_gebruiken_elk_een_eigen_tijdelijk_bestand(map_, monkeypatch):
    namen = []
    echt = os.replace
    monkeypatch.setattr(tls.os, "replace", lambda bron, doel: (namen.append(bron), echt(bron, doel)))
    tls._schrijf(str(map_ / "a.conf"), "1")
    tls._schrijf(str(map_ / "a.conf"), "2")
    assert len(set(namen)) == 2


@pytest.mark.parametrize("inhoud", [b"geen sectie\nhost=x\n", b"[motomo-a]\nhost=\xff\xfe\n"])
def test_een_onleesbaar_servicesbestand_wordt_niet_overschreven(map_, monkeypatch, inhoud):
    # I4: onleesbaar is niet leeg; anders gooit de volgende schrijfactie alle andere services weg.
    tls.ensure_tls_roots()
    (map_ / "motomo-services.conf").write_bytes(inhoud)
    meldingen = logboek(monkeypatch)
    assert tls.ensure_service("abc1234", "db.example", 5432, "verify-full") is None
    assert (map_ / "motomo-services.conf").read_bytes() == inhoud
    assert tls.service_for("abc1234") is None
    assert meldingen == [tls.ONLEESBAAR.format(pad=str(map_ / "motomo-services.conf"))]


def test_een_service_van_een_ander_qgis_proces_blijft_staan(map_):
    # I4: vlak voor het schrijven opnieuw lezen en samenvoegen.
    tls.ensure_tls_roots()
    tls.ensure_service("abc1234", "a.example", 5432, "verify-full")
    with open(map_ / "motomo-services.conf", "a", encoding="utf-8") as f:
        f.write("[motomo-ander]\nhost=b.example\nport=5432\nsslmode=verify-full\n")
    tls.ensure_service("def5678", "c.example", 5432, "verify-full")
    assert secties(map_) == ["motomo-abc1234", "motomo-ander", "motomo-def5678"]


def test_pgsysconfdir_van_de_plugin_in_een_ander_profiel_wordt_vervangen(map_, tmp_path, monkeypatch):
    # I6: een tweede profiel dat vanuit QGIS gestart wordt erft PGSYSCONFDIR van het eerste.
    ander = tmp_path / "ander profiel" / "motomo" / "pg"
    ander.mkdir(parents=True)
    (ander / ".motomo-pg").write_text("motomo\n")
    monkeypatch.setenv("PGSYSCONFDIR", str(ander))
    meldingen = logboek(monkeypatch)
    tls.ensure_tls_roots()
    assert os.environ["PGSYSCONFDIR"] == str(map_)
    assert meldingen == []
    assert tls.ensure_service("abc1234", "db.example", 5432, "verify-full") == "motomo-abc1234"


@pytest.mark.parametrize("sslmode", ["disable", "allow", "prefer", "require"])
def test_zonder_certificaatcontrole_geen_service(map_, sslmode):
    # M1: alleen verify-ca en verify-full hebben een vast wortelbestand nodig.
    tls.ensure_tls_roots()
    assert tls.ensure_service("abc1234", "db.example", 5432, sslmode) is None
    assert secties(map_) == []


def test_verify_ca_krijgt_wel_een_service(map_):
    tls.ensure_tls_roots()
    assert tls.ensure_service("abc1234", "db.example", 5432, "verify-ca") == "motomo-abc1234"


def test_de_systeembrede_kandidaatmappen(monkeypatch):
    # I1: gemeten in de images: /etc/postgresql-common; verder /etc, sys.prefix/etc en pg_config --sysconfdir.
    class Klaar:
        returncode, stdout = 0, "/opt/pg/etc\n"

    monkeypatch.setattr(tls.shutil, "which", lambda naam: "/opt/pg/bin/pg_config")
    monkeypatch.setattr(tls.subprocess, "run", lambda *a, **k: Klaar())
    monkeypatch.setattr(tls.sys, "prefix", "/opt/qgis")
    assert tls._kandidaatmappen() == ["/opt/pg/etc", "/etc/postgresql-common", "/etc", "/opt/qgis/etc"]
    monkeypatch.setattr(tls.shutil, "which", lambda naam: None)
    assert tls._kandidaatmappen() == ["/etc/postgresql-common", "/etc", "/opt/qgis/etc"]


def test_alleen_bestaande_systeembrede_bestanden_zonder_dubbele_en_zonder_de_plugin(monkeypatch, tmp_path):
    a, leeg, plugin, b = (tmp_path / n for n in ("a", "leeg", "plugin", "b"))
    for map_ in (a, leeg, plugin, b):
        map_.mkdir()
    for map_ in (a, plugin, b):
        (map_ / "pg_service.conf").write_text("[x]\n")
    (plugin / ".motomo-pg").write_text("motomo\n")
    monkeypatch.setattr(tls, "_kandidaatmappen", lambda: [str(a), str(a), str(leeg), str(plugin), str(b)])
    assert SYSTEEMBREDE_SERVICEBESTANDEN() == [str(a / "pg_service.conf"), str(b / "pg_service.conf")]
