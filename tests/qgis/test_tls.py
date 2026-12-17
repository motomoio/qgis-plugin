# SPDX-License-Identifier: GPL-2.0-or-later
"""De TLS-wortels voor de lagen van motomo (docs/METING.md, "TLS")."""

import os
import re

import pytest
from qgis.core import QgsApplication

from motomo.core import tls


@pytest.fixture(autouse=True)
def schone_omgeving(monkeypatch, tmp_path):
    monkeypatch.delenv("PGSSLROOTCERT", raising=False)
    monkeypatch.setattr(tls, "pg_map", lambda: str(tmp_path / "pg"))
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
    monkeypatch.setattr(tls, "SYSTEEMBREDE_SERVICES", (str(tmp_path / "bestaat-niet.conf"),))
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
    naam = tls.ensure_service("abc1234", "data-utrecht.db.motomo.nl", 5432, "verify-full")
    assert naam == "motomo-abc1234" == tls.service_for("abc1234")
    inhoud = (map_ / "pg_service.conf").read_text(encoding="utf-8")
    assert inhoud.startswith(
        "[motomo-abc1234]\nhost=data-utrecht.db.motomo.nl\nport=5432\nsslmode=verify-full\n"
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
    monkeypatch.setattr(tls, "SYSTEEMBREDE_SERVICES", (str(systeem),))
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
