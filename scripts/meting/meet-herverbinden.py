# SPDX-License-Identifier: GPL-2.0-or-later
"""Meting: wat er met een laag met `sslmode=verify-full` en `authcfg` (Basic) gebeurt als de verbinding wegvalt.

    python3 meet-herverbinden.py <host> <weg>         (in de QGIS-image, zie meet-herverbinden.sh)

<weg> is de vorm van de laagbron:

- authcfg:         `sslmode=verify-full authcfg=<id>` (de bron tot deze meting)
- system-in-bron:  idem plus `sslrootcert=system`
- bestand-in-bron: idem plus `sslrootcert=<blijvend bestand met de vertrouwde wortels van QgsAuthManager>`
- service:         `service='motomo-meting' authcfg=<id>`, geen sslmode in de bron; host, poort, `sslmode=verify-full`
                   en `sslrootcert=<blijvend bestand>` staan in een eigen pg_service.conf (PGSYSCONFDIR)
- service-system:  idem met `sslrootcert=system` in de service
- andere / andere-met-service / andere-met-plugin: alleen de verbindingen van "de gebruiker" (zie `andere`):
                   zonder PGSYSCONFDIR, met de PGSYSCONFDIR van de weg `service` (zonder overgenomen systeembrede
                   services), en na `motomo.core.tls.ensure_tls_roots()` van de plugin

De login komt uit een auth-configuratie (MEET_WACHTWOORD); de server-superuser (postgres/postgres, alleen in deze
wegwerpdatabase) breekt de verbindingen van `meting` af met pg_terminate_backend. Schrijft één regel JSON op stdout;
het wachtwoord komt er niet in.
"""

import glob
import json
import os
import sys

import psycopg2
from qgis.core import (
    Qgis,
    QgsApplication,
    QgsAuthCertUtils,
    QgsAuthMethodConfig,
    QgsCredentials,
    QgsMapRendererParallelJob,
    QgsMapSettings,
    QgsPalLayerSettings,
    QgsProject,
    QgsRectangle,
    QgsVectorLayer,
    QgsVectorLayerSimpleLabeling,
)
from qgis.PyQt.QtCore import QEventLoop, QSize

app = QgsApplication([], False)
app.initQgis()
host, weg = sys.argv[1:3]
wachtwoord = os.environ["MEET_WACHTWOORD"]
VREEMD = os.environ.get("MEET_VREEMD", "")  # server met een certificaat dat de systeemopslag niet kent
KAAL = os.environ.get("MEET_KAAL", "")  # server zonder TLS
MAP = "/tmp/motomo meting/pg"  # met een spatie, zoals het profielpad op macOS


def schoon(t):
    return str(t).replace(wachtwoord, "<geheim>")


logs = []
QgsApplication.messageLog().messageReceived.connect(lambda m, tag, lvl: logs.append(f"{tag}: {m}"))


class Spion(QgsCredentials):
    """Vangt elk venster "Enter Credentials" af: realm en melding, en antwoordt "annuleren"."""

    def __init__(self):
        super().__init__()
        self.vragen = []
        self.setInstance(self)

    def request(self, realm, username, password, message=None, requestCredentials=True):
        self.vragen.append({"realm": schoon(realm), "melding": schoon(message or "")[:300]})
        return False, username, password

    def requestMasterPassword(self, password, stored=False):
        return False, password


spion = Spion()
manager = QgsApplication.authManager()
manager.setMasterPassword("meting", True)
cfg = QgsAuthMethodConfig("Basic")
cfg.setName("motomo meting")
cfg.setConfig("username", "meting")
cfg.setConfig("password", wachtwoord)
manager.storeAuthenticationConfig(cfg)
os.makedirs(MAP, exist_ok=True)
wortels = os.path.join(MAP, "wortels.pem")
with open(wortels, "wb") as f:
    f.write(bytes(QgsAuthCertUtils.certsToPemText(manager.trustedCaCerts())))


def schrijf_service(rootcert):
    with open(os.path.join(MAP, "pg_service.conf"), "w") as f:
        f.write(f"[motomo-meting]\nhost={host}\nport=5432\nsslmode=verify-full\nsslrootcert={rootcert}\n")
    os.environ["PGSYSCONFDIR"] = MAP


TABEL = 'key=\'identificatie\' srid=4326 type=Polygon table="motomo_data"."perceel" (geometry)'
if weg == "authcfg":
    bron = f"dbname='klant' host={host} port=5432 sslmode=verify-full authcfg={cfg.id()} {TABEL}"
elif weg == "system-in-bron":
    bron = f"dbname='klant' host={host} port=5432 sslmode=verify-full sslrootcert=system authcfg={cfg.id()} {TABEL}"
elif weg == "bestand-in-bron":
    rootcert = f"sslrootcert='{wortels}'"
    bron = f"dbname='klant' host={host} port=5432 sslmode=verify-full {rootcert} authcfg={cfg.id()} {TABEL}"
elif weg in ("service", "andere-met-service"):
    schrijf_service(wortels)
    bron = f"dbname='klant' service='motomo-meting' authcfg={cfg.id()} {TABEL}"
elif weg == "service-system":
    schrijf_service("system")
    bron = f"dbname='klant' service='motomo-meting' authcfg={cfg.id()} {TABEL}"
else:
    bron = ""
uit = {"versie": Qgis.version(), "weg": weg, "PGSYSCONFDIR": os.environ.get("PGSYSCONFDIR")}


def stap(naam, f):
    n, v = len(logs), len(spion.vragen)
    try:
        r = f()
    except Exception as e:  # noqa: BLE001
        r = f"fout: {type(e).__name__}: {schoon(e)[:200]}"
    regels = [schoon(x)[:200] for x in logs[n:]]
    uit[naam] = {"uitkomst": r, "log": regels[:4], "logregels": len(regels), "credentials": spion.vragen[v:]}


def breek_af():
    c = psycopg2.connect(host=host, dbname="klant", user="postgres", password="postgres", sslmode="require")
    c.autocommit = True
    cur = c.cursor()
    cur.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = 'meting'")
    n = cur.rowcount
    c.close()
    return n


def tijdelijke_wortels():
    return len(glob.glob("/tmp/tmp_basic_*.pem"))


def teken(laag):
    ms = QgsMapSettings()
    ms.setLayers([laag])
    ms.setDestinationCrs(laag.crs())
    ms.setOutputSize(QSize(200, 200))
    ms.setExtent(QgsRectangle(5.11, 52.08, 5.13, 52.10))
    job = QgsMapRendererParallelJob(ms)  # tekenen en labels in werkthreads (QgsPostgresConnPool)
    lus = QEventLoop()
    job.finished.connect(lus.quit)
    job.start()
    lus.exec()
    return sorted({e.message for e in job.errors()}) or "ok"


def andere():
    """Verbindingen van de gebruiker die niets met motomo te maken hebben: de login in de bron, zonder authcfg."""

    def laag(h, modus, extra=""):
        b = f"dbname='klant' host={h} port=5432 {modus} user='meting' password='{wachtwoord}' {extra}{TABEL}"
        la = QgsVectorLayer(b, "andere", "postgres")
        return "geldig" if la.isValid() else "ongeldig: " + " | ".join(schoon(x)[:160] for x in logs[-2:])

    if KAAL:
        stap("andere_disable_zonder_tls", lambda: laag(KAAL, "sslmode=disable"))
        stap("andere_prefer_zonder_tls", lambda: laag(KAAL, ""))
    if VREEMD:
        stap("andere_require_onbekende_ca", lambda: laag(VREEMD, "sslmode=require"))
        stap("andere_prefer_onbekende_ca", lambda: laag(VREEMD, "sslmode=prefer"))
        stap("andere_verify_full_onbekende_ca", lambda: laag(VREEMD, "sslmode=verify-full"))
    stap("andere_verify_full_login_in_bron", lambda: laag(host, "sslmode=verify-full"))
    # Een service in de systeembrede pg_service.conf van libpq (Debian/Ubuntu: /etc/postgresql-common).
    stap(
        "andere_service_systeembreed",
        lambda: QgsVectorLayer(
            f"service='eigen-kaal' user='meting' password='{wachtwoord}' {TABEL}", "s", "postgres"
        ).isValid(),
    )


if weg == "andere-met-plugin":
    sys.path.insert(0, os.environ.get("MEET_REPO", "/w"))
    from motomo.core import tls  # noqa: E402 - de plugin zelf: PGSYSCONFDIR en de overgenomen systeembrede services

    tls.ensure_tls_roots()
    uit["PGSYSCONFDIR"] = os.environ.get("PGSYSCONFDIR")
if weg.startswith("andere"):
    andere()
    print(json.dumps(uit))
    sys.exit(0)

lagen = []
stap("01_geldig", lambda: (lagen.append(QgsVectorLayer(bron, "labels", "postgres")), lagen[0].isValid())[1])
laag = lagen[0]
QgsProject.instance().addMapLayer(laag)
pal = QgsPalLayerSettings()
pal.fieldName = "gemeente"
pal.enabled = True
laag.setLabeling(QgsVectorLayerSimpleLabeling(pal))
laag.setLabelsEnabled(True)

stap("02_tijdelijke_wortelbestanden", tijdelijke_wortels)
stap("03_teken", lambda: teken(laag))
stap("04_hasSpatialIndex", lambda: str(laag.dataProvider().hasSpatialIndex()))
stap("05_verbreek", breek_af)
stap("06_query_hoofdverbinding", lambda: str(laag.dataProvider().uniqueValues(1)))
stap("07_query_hoofdverbinding_weer", lambda: str(laag.dataProvider().uniqueValues(1)))
stap("08_teken", lambda: teken(laag))
stap("09_teken_weer", lambda: teken(laag))
stap("10_tweede_laag_zelfde_bron", lambda: QgsVectorLayer(bron, "tweede", "postgres").isValid())
stap("11_verbreek_weer", breek_af)
stap("12_teken", lambda: teken(laag))
stap("13_tijdelijke_wortelbestanden", tijdelijke_wortels)
uit["bron_in_project"] = schoon(laag.source())
uit["wachtwoord_in_bron"] = wachtwoord in laag.source()
print(json.dumps(uit))
