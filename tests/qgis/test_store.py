# SPDX-License-Identifier: GPL-2.0-or-later
import pytest
from qgis.core import QgsApplication
from qgis.PyQt.QtCore import QSettings

from motomo.auth.store import QgsAuthStore

GEHEIM = "refresh-token-dat-nergens-leesbaar-mag-zijn"


@pytest.fixture(autouse=True)
def hoofdwachtwoord():
    manager = QgsApplication.authManager()
    manager.setMasterPassword("testwachtwoord", True)
    QgsAuthStore().clear()
    yield
    QgsAuthStore().clear()


def test_opslaan_laden_en_wissen():
    store = QgsAuthStore()
    assert store.load() is None
    data = {"client_id": "cid", "port": 54321, "refresh_token": GEHEIM}
    store.save(data)
    assert store.load() == data
    store.clear()
    assert store.load() is None


def test_een_tweede_save_overschrijft():
    store = QgsAuthStore()
    store.save({"client_id": "a", "port": 1, "refresh_token": "x"})
    store.save({"client_id": "a", "port": 1})
    assert store.load() == {"client_id": "a", "port": 1}


def test_qsettings_bevat_het_token_niet():
    QgsAuthStore().save({"client_id": "cid", "port": 54321, "refresh_token": GEHEIM})
    instellingen = QSettings()
    for sleutel in instellingen.allKeys():
        assert GEHEIM not in str(instellingen.value(sleutel))
        assert GEHEIM not in sleutel
