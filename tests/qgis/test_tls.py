# SPDX-License-Identifier: GPL-2.0-or-later
"""De TLS-wortels voor de lagen van motomo (docs/METING.md, "TLS")."""

import os

import pytest
from qgis.core import QgsApplication

from motomo.core import tls


@pytest.fixture(autouse=True)
def schone_omgeving(monkeypatch):
    monkeypatch.delenv("PGSSLROOTCERT", raising=False)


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
