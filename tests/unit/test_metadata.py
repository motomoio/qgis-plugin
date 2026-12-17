# SPDX-License-Identifier: GPL-2.0-or-later
"""Controleert motomo/metadata.txt en de zip tegen wat plugins.qgis.org verplicht stelt.

Bron: qgis-app/plugins/validator.py in https://github.com/qgis/QGIS-Plugins-Website
(PLUGIN_REQUIRED_METADATA, LICENSE in de zip, geen __pycache__/.pyc, hoogstens 25 MB).
"""
import configparser
import re
import subprocess
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "motomo"

VERPLICHT = (
    "name",
    "description",
    "version",
    "qgisMinimumVersion",
    "author",
    "email",
    "about",
    "tracker",
    "repository",
)


@pytest.fixture(scope="module")
def metadata():
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str
    parser.read(PLUGIN / "metadata.txt", encoding="utf-8")
    return dict(parser["general"])


@pytest.fixture(scope="module")
def zip_inhoud():
    uitvoer = subprocess.run(["bash", str(ROOT / "scripts" / "package.sh")], check=True, capture_output=True, text=True)
    pad = Path(uitvoer.stdout.strip().splitlines()[-1])
    with zipfile.ZipFile(pad) as z:
        return pad, z.namelist()


@pytest.mark.parametrize("veld", VERPLICHT)
def test_verplicht_veld_is_gevuld(metadata, veld):
    assert metadata.get(veld, "").strip(), f"{veld} ontbreekt of is leeg in metadata.txt"


def test_vaste_waarden(metadata):
    assert metadata["name"] == "motomo"
    assert metadata["author"] == "Motomo BV"
    assert metadata["email"] == "info@motomo.nl"
    assert re.fullmatch(r"\d+\.\d+\.\d+", metadata["version"])
    assert metadata["qgisMinimumVersion"] == "3.44"
    assert metadata["experimental"] == "True"
    assert metadata["supportsQt6"] == "True"


def test_links_wijzen_naar_de_repository(metadata):
    basis = "https://github.com/motomoio/qgis-plugin"
    assert metadata["homepage"] == basis
    assert metadata["repository"] == basis
    assert metadata["tracker"] == basis + "/issues"


def test_about_is_meer_dan_de_beschrijving(metadata):
    assert metadata["about"] != metadata["description"]
    assert len(metadata["about"]) > 40


def test_changelog_en_tags(metadata):
    assert metadata["changelog"].strip()
    assert metadata["tags"].strip()


def test_icoon_bestaat(metadata):
    assert (PLUGIN / metadata["icon"]).is_file()


def test_versie_staat_in_changelog_md(metadata):
    assert f"## {metadata['version']}" in (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")


def test_zip_voldoet_aan_plugins_qgis_org(zip_inhoud):
    pad, namen = zip_inhoud
    assert pad.stat().st_size < 25_000_000
    assert "motomo/LICENSE" in namen
    assert "motomo/metadata.txt" in namen
    assert "motomo/__init__.py" in namen
    assert all(n.startswith("motomo/") for n in namen)
    for n in namen:
        assert "__pycache__" not in n and not n.endswith(".pyc"), n
        assert "/." not in n and "__MACOSX" not in n, n
