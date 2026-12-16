# SPDX-License-Identifier: GPL-2.0-or-later
"""De plugin-installer van QGIS zelf beslist of de plugin compatibel is; we vragen het hem."""

from pathlib import Path

import pytest
from pyplugin_installer.installer_data import plugins
from pyplugin_installer.version_compare import pyQgisVersion

# De installer van QGIS 3.44 gebruikt zelf nog codecs.open; dat is niet van ons.
pytestmark = pytest.mark.filterwarnings("ignore:codecs.open:DeprecationWarning")

PLUGIN = Path(__file__).parents[2] / "motomo"


def test_de_installer_van_deze_qgis_noemt_de_plugin_compatibel():
    gegevens = plugins.getInstalledPlugin("motomo", str(PLUGIN), False)
    assert gegevens["error"] == "", f"QGIS {pyQgisVersion()}: {gegevens['error']} ({gegevens['error_details']})"
