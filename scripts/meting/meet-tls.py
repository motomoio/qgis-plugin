# SPDX-License-Identifier: GPL-2.0-or-later
"""Meting (Task 7, stap 1): de TLS-weg van een laag met `sslmode=verify-full` en een login uit een auth-configuratie.

    python3 meet-tls.py <host> <database> <volgorde>        (volgorde: eerst-zonder | meteen-env)

In de QGIS-image, zie meet.sh. De server heeft een certificaat van een eigen CA; meet.sh zet die CA (of niet) in de
systeemopslag van de container. De login komt uit een Basic-auth-configuratie (MEET_GEBRUIKER, MEET_WACHTWOORD),
nooit uit PGUSER/PGPASSWORD. PGSSLROOTCERT staat bij de start niet in de omgeving.

- eerst-zonder: a. `sslrootcert=system` in de bron, b. zonder (tegenproef), daarna c. `os.environ['PGSSLROOTCERT'] =
  'system'` in hetzelfde proces (zoals de plugin in initGui doet, maar ná een mislukte verbinding)
- meteen-env:   c. `os.environ['PGSSLROOTCERT'] = 'system'` vóór de eerste verbinding (zoals initGui)
- alleen-authcfg: e. zonder `sslrootcert` en zonder PGSSLROOTCERT, login alleen uit de auth-configuratie, als eerste
  verbinding; f. dezelfde bron met de login als `user=`/`password=` in de bron in plaats van authcfg (tegenproef, in
  een eigen proces met volgorde `alleen-login`)

Schrijft één regel JSON op stdout.
"""

import json
import os
import sys

from qgis.core import Qgis, QgsApplication, QgsAuthMethodConfig, QgsDataSourceUri, QgsVectorLayer

app = QgsApplication([], False)
app.initQgis()
host, database, volgorde = sys.argv[1:4]
gebruiker = os.environ["MEET_GEBRUIKER"]
wachtwoord = os.environ["MEET_WACHTWOORD"]

logs = []
QgsApplication.messageLog().messageReceived.connect(lambda m, tag, lvl: logs.append(f"{tag}: {m}"))

manager = QgsApplication.authManager()
manager.setMasterPassword("meting", True)
cfg = QgsAuthMethodConfig("Basic")
cfg.setName(f"motomo {host}")
cfg.setConfig("username", gebruiker)
cfg.setConfig("password", wachtwoord)
manager.storeAuthenticationConfig(cfg)

uit = {
    "versie": Qgis.version(),
    "volgorde": volgorde,
    "PGSSLROOTCERT_bij_start": os.environ.get("PGSSLROOTCERT"),
    "PGUSER_bij_start": "PGUSER" in os.environ,
}
try:
    from psycopg2 import extensions

    uit["libpq_psycopg2"] = extensions.libpq_version()
except Exception as e:  # noqa: BLE001
    uit["libpq_psycopg2"] = str(e)


def schoon(t):
    return t.replace(wachtwoord, "<geheim>")


def meet(naam, extra, sslmode="sslmode=verify-full ", login=None):
    n = len(logs)
    login = login if login is not None else f"authcfg={cfg.id()} "
    bron = (
        f"dbname='{database}' host={host} port=5432 {sslmode}{extra}{login}"
        'key=\'identificatie\' srid=4326 type=Polygon table="motomo_data"."perceel" (geometry)'
    )
    laag = QgsVectorLayer(bron, naam, "postgres")
    r = {"geldig": laag.isValid(), "bron": schoon(bron)}
    if laag.isValid():
        r["features"] = laag.featureCount()
    else:
        r["log"] = [schoon(m)[:300] for m in logs[n:]][:3]
    uri = QgsDataSourceUri(bron)
    r["connectionInfo_heeft_sslrootcert"] = "sslrootcert" in uri.connectionInfo(False)
    del laag
    return r


if volgorde == "alleen-authcfg":
    uit["e_alleen_authcfg"] = meet("e", "")
    print(json.dumps(uit))
    sys.exit(0)
if volgorde == "alleen-login":
    uit["f_login_in_bron"] = meet("f", "", login=f"user='{gebruiker}' password='{wachtwoord}' ")
    print(json.dumps(uit))
    sys.exit(0)
if volgorde == "eerst-zonder":
    uit["a_sslrootcert_system_in_bron"] = meet("a", "sslrootcert=system ")
    uit["b_zonder"] = meet("b", "")
os.environ["PGSSLROOTCERT"] = "system"
uit["c_env_PGSSLROOTCERT_system"] = meet("c", "")
# Andere verbindingen van de gebruiker met PGSSLROOTCERT=system in de omgeving: een zwakkere sslmode, of geen.
for modus in ("disable", "allow", "prefer", "require", "verify-ca"):
    uit[f"d_env_sslmode_{modus}"] = meet(f"d-{modus}", "", f"sslmode={modus} ")
uit["d_env_zonder_sslmode"] = meet("d-geen", "", "")
print(json.dumps(uit))
