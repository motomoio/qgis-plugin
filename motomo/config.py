# SPDX-License-Identifier: GPL-2.0-or-later
"""Hosts en OAuth-waarden van motomo. Importeert bewust niets uit qgis."""

import os

API_URL = os.environ.get("MOTOMO_API_URL", "https://api.motomo.nl").rstrip("/")
RASTER_URL = os.environ.get("MOTOMO_RASTER_URL", "https://raster.motomo.nl").rstrip("/")
# De website, voor de links naar de projectpagina's. Alleen voor tests of een andere omgeving te overschrijven.
WEB_URL = os.environ.get("MOTOMO_WEB_URL", "https://motomo.nl").rstrip("/")
PRM_URL = API_URL + "/.well-known/oauth-protected-resource"

# De resource is de identiteit van de API en dus vast, ook als API_URL voor een test wijst naar een nepserver.
RESOURCE = "https://api.motomo.nl/"
# Wat het inloggen vraagt: alleen lezen. Wie alleen leest, ziet nooit een vraag om te mogen schrijven.
SCOPES = "catalog:read data:read databases:credentials offline_access"
# Het recht om de catalogus van de organisatie te wijzigen; de plugin vraagt het pas bij de eerste schrijfactie.
SCHRIJFSCOPE = "catalog:write"
# De registratie mag beide, zodat die latere toestemming niet opnieuw hoeft te registreren. Registreren geeft geen
# toegang; dat doet pas de toestemming van de gebruiker.
REGISTRATIE_SCOPES = SCOPES + " " + SCHRIJFSCOPE

REQUEST_MAILTO = "mailto:info@motomo.nl?subject=Toegang%20tot%20motomo%20via%20QGIS"
