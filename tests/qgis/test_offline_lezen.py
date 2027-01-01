# SPDX-License-Identifier: GPL-2.0-or-later
"""Een offline project herkennen aan zijn eigenschap, zonder database en zonder GeoPackage (motomoio/core#4839).

Het lezen van een echte offline map staat in test_offline_herkennen.py."""

import json

import pytest
from qgis.core import QgsProject

from motomo.core.offline_lezen import is_offline, lees_kopie, offline_lagen, offline_projecten
from motomo.core.offline_project import EIGENSCHAP


def test_herkennen_aan_de_eigenschap():
    project = QgsProject()
    assert offline_projecten(project) is None and not is_offline(project)
    project.writeEntry(*EIGENSCHAP, json.dumps({"projecten": [{"id": "p1", "naam": "Één"}]}, ensure_ascii=False))
    assert offline_projecten(project) == (("p1", "Één"),) and is_offline(project)


@pytest.mark.parametrize("waarde", ["{", "[]", '{"projecten": 3}', '{"projecten": [{"naam": "zonder id"}, 4]}'])
def test_een_onleesbare_eigenschap_is_nog_steeds_een_offline_kopie(waarde):
    project = QgsProject()
    project.writeEntry(*EIGENSCHAP, waarde)
    assert offline_projecten(project) == () and is_offline(project)


def test_een_lege_eigenschap_is_geen_offline_kopie():
    project = QgsProject()
    project.writeEntry(*EIGENSCHAP, "")
    assert offline_projecten(project) is None and not is_offline(project)


def test_een_project_zonder_naam_houdt_zijn_id():
    project = QgsProject()
    project.writeEntry(*EIGENSCHAP, '{"projecten": [{"id": "p1"}, {"id": "p2", "naam": "Twee"}]}')
    assert offline_projecten(project) == (("p1", ""), ("p2", "Twee"))


def test_een_leeg_project_heeft_geen_offline_lagen():
    assert offline_lagen(QgsProject()) == ()


def test_een_bestand_dat_er_niet_is(tmp_path):
    assert lees_kopie(str(tmp_path / "weg.gpkg")) is None
    assert list(tmp_path.iterdir()) == []


def test_een_bestand_dat_geen_geopackage_is(tmp_path, capfd):
    kapot = tmp_path / "kapot.gpkg"
    kapot.write_bytes(b"SQLite format 3\0" + b"\xff" * 5000)
    assert lees_kopie(str(kapot)) is None
    assert list(tmp_path.iterdir()) == [kapot]
    assert capfd.readouterr() == ("", "")
