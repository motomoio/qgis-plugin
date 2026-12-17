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
- libpq vindt die service via `PGSYSCONFDIR`. Die zet deze module alleen als hij niet gezet is of naar de map van
  deze plugin in een ander profiel wijst (geërfd van een QGIS die een tweede profiel startte; herkend aan het
  markeerbestand). De eigen `~/.pg_service.conf` of `PGSERVICEFILE` van de gebruiker gaat in libpq voor en blijft
  werken. Het systeembrede `pg_service.conf` dat libpq anders zou lezen, wordt overgenomen in het eigen bestand.
  Heeft de gebruiker zelf `PGSYSCONFDIR` gezet, of lukt schrijven niet, dan blijft de omgeving zoals hij was en
  krijgen de lagen de oude bron (met de fout hierboven); `import_layers` meldt dat.
- `PGSSLROOTCERT` zet deze module niet: met `system` mislukt elke andere verbinding met `sslmode` disable, allow of
  require ("weak sslmode ... may not be used with sslrootcert=system").

Het wachtwoord van motomo staat in geen van deze bestanden; het komt alleen uit de auth-configuratie. De bestanden
krijgen toch alleen-eigenaarrechten (0600, de map 0700): de overgenomen systeembrede services kunnen er een hebben.
"""

from __future__ import annotations

import configparser
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

from qgis.core import Qgis, QgsApplication, QgsAuthCertUtils, QgsMessageLog

GEEN_WORTELS = (
    "QGIS kent geen vertrouwde wortelcertificaten; de lagen van motomo kunnen de database dan niet controleren."
)
EIGEN_PGSYSCONFDIR = (
    "PGSYSCONFDIR is al gezet; de lagen van motomo krijgen geen eigen service en verbinden na een verbroken "
    "verbinding pas weer als het project opnieuw geladen wordt."
)
NIET_GESCHREVEN = (
    "De certificaatinstelling van motomo kon niet in de profielmap worden geschreven ({fout}); de lagen worden "
    "zonder vaste certificaatinstelling opgezet."
)
ONLEESBAAR = (
    "Het bestand met de services van motomo ({pad}) is onleesbaar en wordt niet overschreven; de lagen worden "
    "zonder vaste certificaatinstelling opgezet."
)
SERVICE_PREFIX = "motomo-"
SERVICEBESTAND = "pg_service.conf"  # de naam die libpq in PGSYSCONFDIR zoekt
EIGEN_SERVICES = "motomo-services.conf"  # de services van de plugin zelf; pg_service.conf wordt eruit opgebouwd
WORTELS = "wortels.pem"
MARKEERBESTAND = ".motomo-pg"  # herkent een PGSYSCONFDIR van deze plugin (ook van een ander profiel)
SSLMODES = ("verify-ca", "verify-full")  # alleen hiervoor is een vast wortelbestand nodig (review M1)
VERVANG_POGINGEN = 5  # os.replace op Windows: PermissionError zolang libpq het doel open heeft


def pg_map() -> str:
    """De map van de plugin in het QGIS-profiel met de wortels en de services (wordt PGSYSCONFDIR)."""
    return os.path.join(QgsApplication.qgisSettingsDirPath(), "motomo", "pg")


def ensure_tls_roots() -> None:
    """Aanroepen in initGui, vóór de eerste verbinding van een laag (ook die van een project dat bij het starten
    opengaat). Schrijft de wortels en het servicebestand en zet PGSYSCONFDIR (zie boven). Gooit nooit: bij een fout
    blijft de omgeving zoals hij was en volgt de oude bron."""
    if trusted_root_count() == 0:
        _log(GEEN_WORTELS)
    huidig = os.environ.get("PGSYSCONFDIR", "")
    if huidig and not service_available() and not _van_de_plugin(huidig):
        _log(EIGEN_PGSYSCONFDIR)
        return
    try:
        _schrijf(os.path.join(pg_map(), MARKEERBESTAND), "motomo: map met PostgreSQL-services van de plugin\n")
        _schrijf_wortels()
        services = _eigen_services()
        if services is None:
            _log(ONLEESBAAR.format(pad=os.path.join(pg_map(), EIGEN_SERVICES)))
            if not os.path.exists(os.path.join(pg_map(), SERVICEBESTAND)):
                return
        else:
            _schrijf_servicebestand(services)
    except OSError as fout:
        # De omgeving blijft zoals hij was: ongezet, of de geërfde map van een ander profiel (service_available()
        # is dan onwaar). De lagen krijgen de oude bron.
        _log(NIET_GESCHREVEN.format(fout=_fouttekst(fout)))
        return
    os.environ["PGSYSCONFDIR"] = pg_map()


def service_available() -> bool:
    """Of libpq de services van de plugin vindt: PGSYSCONFDIR wijst naar de eigen map."""
    huidig = os.environ.get("PGSYSCONFDIR", "")
    return bool(huidig) and _zelfde(huidig, pg_map())


def service_name(authcfg: str) -> str:
    """Eén service per auth-configuratie, dus per database, onder een naam die in opgeslagen projecten blijft."""
    return SERVICE_PREFIX + re.sub(r"[^A-Za-z0-9_.-]", "-", authcfg)


def ensure_service(authcfg: str, host: str, port: int, sslmode: str) -> str | None:
    """Maakt of werkt de service van deze auth-configuratie bij en geeft haar naam; None (de oude bron) als libpq hem
    niet zou vinden, de gegevens niet in een service passen, de sslmode geen certificaat controleert of schrijven
    niet lukt. Gooit nooit. Alleen op de hoofdthread."""
    if not service_available() or not _past(host) or sslmode not in SSLMODES:
        return None
    try:
        _schrijf_wortels()
        services = _eigen_services()  # vlak voor het schrijven: een ander QGIS-proces kan er net een bij hebben gezet
        if services is None:
            _log(ONLEESBAAR.format(pad=os.path.join(pg_map(), EIGEN_SERVICES)))
            return None
        services[service_name(authcfg)] = {
            "host": host,
            "port": str(int(port)),
            "sslmode": sslmode,
            "sslrootcert": os.path.join(pg_map(), WORTELS),
        }
        _schrijf(os.path.join(pg_map(), EIGEN_SERVICES), _ini(services))
        _schrijf_servicebestand(services)
    except OSError as fout:
        _log(NIET_GESCHREVEN.format(fout=_fouttekst(fout)))
        return None
    return service_name(authcfg)


def service_for(authcfg: str) -> str | None:
    """De naam van de service van deze auth-configuratie als die er is en libpq hem vindt, anders None."""
    if not authcfg or not service_available():
        return None
    naam = service_name(authcfg)
    return naam if naam in (_eigen_services() or {}) else None


def trusted_root_count() -> int:
    """Het aantal vertrouwde wortels van QgsAuthManager: wat in het wortelbestand komt."""
    return len(QgsApplication.authManager().trustedCaCertsCache())


def systeembrede_servicebestanden() -> list[str]:
    """De systeembrede pg_service.conf-bestanden die er zijn, uit `_kandidaatmappen` (zonder dubbele en zonder
    mappen van deze plugin)."""
    gezien: set[str] = set()
    bestanden = []
    for map_ in _kandidaatmappen():
        echt = os.path.normcase(os.path.realpath(map_))
        if echt in gezien or _van_de_plugin(map_):
            continue
        gezien.add(echt)
        pad = os.path.join(map_, SERVICEBESTAND)
        if os.path.isfile(pad):
            bestanden.append(pad)
    return bestanden


def _kandidaatmappen() -> list[str]:
    """Waar het systeembrede pg_service.conf kan staan dat libpq zonder PGSYSCONFDIR leest (zijn ingebouwde map).
    Gemeten in de images: `/etc/postgresql-common` (de libpq van Ubuntu). Verder `/etc`, `<sys.prefix>/etc` en wat
    `pg_config --sysconfdir` zegt; op macOS en Windows is de ingebouwde map van de libpq van QGIS niet gemeten."""
    mappen = []
    pg_config = shutil.which("pg_config")
    if pg_config:
        try:
            uit = subprocess.run([pg_config, "--sysconfdir"], capture_output=True, text=True, timeout=3, check=False)
            if uit.returncode == 0 and uit.stdout.strip():
                mappen.append(uit.stdout.strip())
        except (OSError, subprocess.SubprocessError):
            pass
    return mappen + ["/etc/postgresql-common", "/etc", os.path.join(sys.prefix, "etc")]


# -- bestanden ---------------------------------------------------------------------------------------------


def _schrijf_wortels() -> None:
    pem = QgsAuthCertUtils.certsToPemText(QgsApplication.authManager().trustedCaCerts())
    _schrijf(os.path.join(pg_map(), WORTELS), bytes(pem).decode("ascii", errors="replace"))


def _schrijf_servicebestand(services: dict[str, dict[str, str]]) -> None:
    """pg_service.conf: eerst de services van de plugin, dan een kopie van het systeembrede bestand dat libpq zonder
    PGSYSCONFDIR zou lezen (libpq neemt de eerste groep met de gevraagde naam)."""
    delen = [_ini(services)]
    for pad in systeembrede_servicebestanden():
        try:
            with open(pad, encoding="utf-8") as f:
                delen.append(f"# overgenomen uit {pad}\n{f.read()}\n")
        except (OSError, UnicodeDecodeError):
            continue
    _schrijf(os.path.join(pg_map(), SERVICEBESTAND), "".join(delen))


def _eigen_services() -> dict[str, dict[str, str]] | None:
    """De services van de plugin; {} als het bestand er niet is, None als het onleesbaar is (niet overschrijven)."""
    pad = os.path.join(pg_map(), EIGEN_SERVICES)
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str  # type: ignore[assignment,method-assign]  # sleutels zoals libpq ze leest
    try:
        with open(pad, encoding="utf-8") as f:
            parser.read_file(f)
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError, configparser.Error):
        return None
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
    """Schrijft via een uniek tijdelijk bestand (0600) en os.replace: libpq in een werkthread leest nooit een half
    bestand, en twee QGIS-processen op één profiel schrijven niet door elkaar. De map krijgt 0700."""
    map_ = os.path.dirname(pad)
    os.makedirs(map_, mode=0o700, exist_ok=True)
    os.chmod(map_, 0o700)
    fd, tijdelijk = tempfile.mkstemp(dir=map_, prefix=".nieuw-")  # mkstemp maakt het bestand met 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(tekst)
        for poging in range(VERVANG_POGINGEN):
            try:
                os.replace(tijdelijk, pad)
                break
            except PermissionError:
                if poging == VERVANG_POGINGEN - 1:
                    raise
                time.sleep(0.05 * (poging + 1))
    except BaseException:
        try:
            os.unlink(tijdelijk)
        except OSError:
            pass
        raise


def _van_de_plugin(map_: str) -> bool:
    return os.path.isfile(os.path.join(map_, MARKEERBESTAND))


def _past(waarde: str) -> bool:
    """Een waarde in pg_service.conf loopt tot het einde van de regel; leeg of met een regeleinde past niet."""
    return bool(waarde) and not re.search(r"[\r\n]", waarde)


def _zelfde(a: str, b: str) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _fouttekst(fout: OSError) -> str:
    """Soort fout en systeemtekst, zonder inhoud van een bestand."""
    return f"{type(fout).__name__}: {fout.strerror or fout}"


def _log(tekst: str) -> None:
    QgsMessageLog.logMessage(tekst, "motomo", Qgis.MessageLevel.Warning)
