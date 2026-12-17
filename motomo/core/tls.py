# SPDX-License-Identifier: GPL-2.0-or-later
"""De wortelcertificaten waarmee de lagen van motomo de database controleren (`sslmode=verify-full`).

Gemeten in qgis/qgis 3.44.16 en 4.4.0 met libpq 18.6 (docs/METING.md, "TLS"):

- Met `authcfg` (Basic) en `sslmode=verify-*` in de bron schrijft QGIS de vertrouwde wortels van QgsAuthManager naar
  een tijdelijk bestand, geeft dat als `sslrootcert` aan libpq en wist het direct na het verbinden. Valt de
  verbinding later weg, dan herverbindt libpq (`PQreset`) met dat gewiste bestand en blijft de laag stuk tot het
  project opnieuw geladen wordt. `hasSpatialIndex` (laageigenschappen, processing) bouwt een verbinding uit de
  uitgeschreven bron, waar `sslrootcert` uit valt, en QGIS vraagt dan om een login ("root.crt does not exist").
  `sslrootcert` in de laagbron helpt niet: QgsDataSourceUri laat hem weg.
- Daarom staan host, poort, `sslmode` en `sslrootcert` (een blijvend bestand met dezelfde wortels) in een eigen
  service (`pg_service.conf`) in de profielmap, en heeft de laagbron alleen `service=... authcfg=...`. Zonder
  `sslmode` in de bron schrijft de Basic-methode geen tijdelijk bestand; libpq leest `sslmode=verify-full` en het
  blijvende bestand uit de service, ook bij herverbinden en in werkthreads.
- libpq vindt die service via `PGSYSCONFDIR`. Die zet deze module alleen als hij niet gezet is; de eigen
  `~/.pg_service.conf` of `PGSERVICEFILE` van de gebruiker gaat voor en blijft werken. Het systeembrede
  `pg_service.conf` dat libpq anders zou lezen, wordt overgenomen in het eigen bestand. Heeft de gebruiker zelf
  `PGSYSCONFDIR` gezet, dan blijft die staan en krijgen de lagen de oude bron (met de fout hierboven).
- `PGSSLROOTCERT` zet deze module niet: met `system` mislukt elke andere verbinding met `sslmode` disable, allow of
  require ("weak sslmode ... may not be used with sslrootcert=system").

Het wachtwoord staat in geen van deze bestanden; het komt alleen uit de auth-configuratie.
"""

from __future__ import annotations

import configparser
import io
import os
import re

from qgis.core import Qgis, QgsApplication, QgsAuthCertUtils, QgsMessageLog

GEEN_WORTELS = (
    "QGIS kent geen vertrouwde wortelcertificaten; de lagen van motomo kunnen de database dan niet controleren."
)
EIGEN_PGSYSCONFDIR = (
    "PGSYSCONFDIR is al gezet; de lagen van motomo krijgen geen eigen service en verbinden na een verbroken "
    "verbinding pas weer als het project opnieuw geladen wordt."
)
SERVICE_PREFIX = "motomo-"
SERVICEBESTAND = "pg_service.conf"  # de naam die libpq in PGSYSCONFDIR zoekt
EIGEN_SERVICES = "motomo-services.conf"  # de services van de plugin zelf; pg_service.conf wordt eruit opgebouwd
WORTELS = "wortels.pem"
SSLMODES = ("disable", "allow", "prefer", "require", "verify-ca", "verify-full")
# Het systeembrede servicebestand dat libpq leest als PGSYSCONFDIR niet gezet is. Gemeten in de images (Ubuntu):
# /etc/postgresql-common. Op macOS en Windows levert QGIS een eigen libpq; daar is op deze plek geen bestand.
SYSTEEMBREDE_SERVICES = ("/etc/postgresql-common/pg_service.conf",)


def pg_map() -> str:
    """De map van de plugin in het QGIS-profiel met de wortels en de services (wordt PGSYSCONFDIR)."""
    return os.path.join(QgsApplication.qgisSettingsDirPath(), "motomo", "pg")


def ensure_tls_roots() -> None:
    """Aanroepen in initGui, vóór de eerste verbinding van een laag (ook die van een project dat bij het starten
    opengaat). Schrijft de wortels en het servicebestand en zet PGSYSCONFDIR als die nog niet gezet is."""
    if trusted_root_count() == 0:
        _log(GEEN_WORTELS)
    if os.environ.get("PGSYSCONFDIR") and not service_available():
        _log(EIGEN_PGSYSCONFDIR)
        return
    _schrijf_wortels()
    _schrijf_servicebestand(_eigen_services())
    os.environ["PGSYSCONFDIR"] = pg_map()


def service_available() -> bool:
    """Of libpq de services van de plugin vindt: PGSYSCONFDIR wijst naar de eigen map."""
    huidig = os.environ.get("PGSYSCONFDIR", "")
    return bool(huidig) and _zelfde(huidig, pg_map())


def service_name(authcfg: str) -> str:
    """Eén service per auth-configuratie, dus per database, onder een naam die in opgeslagen projecten blijft."""
    return SERVICE_PREFIX + re.sub(r"[^A-Za-z0-9_.-]", "-", authcfg)


def ensure_service(authcfg: str, host: str, port: int, sslmode: str) -> str | None:
    """Maakt of werkt de service van deze auth-configuratie bij en geeft haar naam; None als libpq hem niet zou
    vinden (PGSYSCONFDIR van de gebruiker) of de gegevens niet in een service passen. Alleen op de hoofdthread."""
    if not service_available() or not _past(host) or sslmode not in SSLMODES:
        return None
    _schrijf_wortels()
    services = _eigen_services()
    services[service_name(authcfg)] = {
        "host": host,
        "port": str(int(port)),
        "sslmode": sslmode,
        "sslrootcert": os.path.join(pg_map(), WORTELS),
    }
    _schrijf(os.path.join(pg_map(), EIGEN_SERVICES), _ini(services))
    _schrijf_servicebestand(services)
    return service_name(authcfg)


def service_for(authcfg: str) -> str | None:
    """De naam van de service van deze auth-configuratie als die er is en libpq hem vindt, anders None."""
    if not authcfg or not service_available():
        return None
    naam = service_name(authcfg)
    return naam if naam in _eigen_services() else None


def trusted_root_count() -> int:
    """Het aantal vertrouwde wortels van QgsAuthManager: wat in het wortelbestand komt."""
    return len(QgsApplication.authManager().trustedCaCertsCache())


# -- bestanden ---------------------------------------------------------------------------------------------


def _schrijf_wortels() -> None:
    pem = QgsAuthCertUtils.certsToPemText(QgsApplication.authManager().trustedCaCerts())
    _schrijf(os.path.join(pg_map(), WORTELS), bytes(pem).decode("ascii", errors="replace"))


def _schrijf_servicebestand(services: dict[str, dict[str, str]]) -> None:
    """pg_service.conf: eerst de services van de plugin, dan een kopie van het systeembrede bestand dat libpq zonder
    PGSYSCONFDIR zou lezen (libpq neemt de eerste groep met de gevraagde naam)."""
    delen = [_ini(services)]
    for pad in SYSTEEMBREDE_SERVICES:
        try:
            with open(pad, encoding="utf-8") as f:
                delen.append(f"# overgenomen uit {pad}\n{f.read()}\n")
        except OSError:
            continue
    _schrijf(os.path.join(pg_map(), SERVICEBESTAND), "".join(delen))


def _eigen_services() -> dict[str, dict[str, str]]:
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str  # type: ignore[assignment,method-assign]  # sleutels zoals libpq ze leest
    try:
        parser.read(os.path.join(pg_map(), EIGEN_SERVICES), encoding="utf-8")
    except configparser.Error:
        return {}
    return {s: dict(parser[s]) for s in parser.sections() if s.startswith(SERVICE_PREFIX)}


def _ini(services: dict[str, dict[str, str]]) -> str:
    uit = io.StringIO()
    for naam in sorted(services):
        uit.write(f"[{naam}]\n")
        for sleutel, waarde in services[naam].items():
            uit.write(f"{sleutel}={waarde}\n")
        uit.write("\n")
    return uit.getvalue()


def _schrijf(pad: str, tekst: str) -> None:
    """Schrijft via een tijdelijk bestand en os.replace: libpq in een werkthread leest nooit een half bestand."""
    os.makedirs(os.path.dirname(pad), exist_ok=True)
    tijdelijk = pad + ".nieuw"
    with open(tijdelijk, "w", encoding="utf-8", newline="\n") as f:
        f.write(tekst)
    os.replace(tijdelijk, pad)


def _past(waarde: str) -> bool:
    """Een waarde in pg_service.conf loopt tot het einde van de regel; leeg of met een regeleinde past niet."""
    return bool(waarde) and not re.search(r"[\r\n]", waarde)


def _zelfde(a: str, b: str) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _log(tekst: str) -> None:
    QgsMessageLog.logMessage(tekst, "motomo", Qgis.MessageLevel.Warning)
