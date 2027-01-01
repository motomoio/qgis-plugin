# motomo voor QGIS

QGIS-plugin voor het Register van motomo: bladeren door het Register, inloggen met je motomo-account, een nieuw project maken met het kaartbeeld of geselecteerde vlakken als gebied, een entiteit uit het Register aan een van je projecten toevoegen of eruit loskoppelen, je projecten als lagen in QGIS zetten, de stijlen in de database van je organisatie bekijken, toepassen en je eigen stijlen opslaan, en een AHN-uitsnede ophalen.

Met "Maak offline map…" in Mijn projecten maak je van het geopende QGIS-project een map om zonder verbinding mee te werken: een kopie van het project met een GeoPackage ernaast, met de data van de lagen van motomo. Die lagen zijn alleen-lezen en openen ook zonder de plugin en in een ander QGIS-profiel; je geopende project verandert niet. Open je zo'n map in QGIS met de plugin, dan zie je in Mijn projecten per laag wanneer hij is gekopieerd en, als je bent ingelogd, of de bron nieuwer is. Met "Ververs verouderde lagen", of met de rechtermuisknop op één laag, haal je daar de stand van nu op zonder een nieuwe map te maken.

Experimenteel. Gemeten op macOS met QGIS 3.44 en 4.4; Windows is nog niet gemeten. Licentie: GPL-2.0-or-later. Wat de plugin doet en welke meldingen je kunt zien staat in de [handleiding](https://github.com/motomoio/core/blob/main/docs/guides/qgis-plugin.md) bij motomo.

## Installeren

Uit een ZIP:

1. Download `motomo-<versie>.zip` bij de [releases](https://github.com/motomoio/qgis-plugin/releases).
2. In QGIS: Plugins > Plugins beheren en installeren > Installeren uit ZIP, kies het bestand en klik op "Plugin installeren".

Via de pluginbeheerder, zodra de plugin op plugins.qgis.org staat:

1. Plugins > Plugins beheren en installeren > Instellingen, zet "Experimentele plugins tonen" aan.
2. Zoek bij "Alles" naar `motomo` en installeer.

## Projecten met lagen van motomo

Lagen die "Zet op in QGIS" of "Toevoegen" bij één entiteit neerzet, verbinden via een PostgreSQL-service van de
plugin (`service='motomo-…'`) en een login in de authenticatieopslag van QGIS. Beide staan in je QGIS-profiel. Zo'n
project opent dus alleen goed **met de plugin aan, in hetzelfde profiel**. Anders zijn de lagen ongeldig en meldt QGIS
`definition of service "motomo-…" not found`. Wat je dan doet:

- Zet de plugin aan (Plugins > Plugins beheren en installeren > Geïnstalleerd) en open het project opnieuw.
- In een ander profiel of op een andere computer: log in met de plugin, kies het project en klik op "Zet op in QGIS";
  daarmee komen login en service in dat profiel, open het project daarna opnieuw.

Kan de plugin de service niet maken (bijvoorbeeld omdat je zelf `PGSYSCONFDIR` hebt gezet), dan zet hij de lagen op
de oude manier op en meldt dat ("zonder vaste certificaatinstelling"). Na een verbroken verbinding helpt dan het
project opnieuw laden.

## Ontwikkelen en testen

Vereist Python 3.12 of nieuwer en, voor de QGIS-tests, Docker.

```sh
python3 -m venv .venv && .venv/bin/pip install pytest ruff
.venv/bin/ruff check .
.venv/bin/pytest tests/unit
```

De tests in `tests/qgis` draaien in de QGIS-images, op beide versies waar CI ze op draait:

```sh
for v in 3.44.16 4.4.0; do
  docker run --rm --platform linux/amd64 -e QT_QPA_PLATFORM=offscreen -v "$PWD":/w -w /w \
    qgis/qgis:$v python3 -m pytest tests/qgis
done
```

De zip bouwen: `bash scripts/package.sh` schrijft `dist/motomo-<versie>.zip` (alleen de map `motomo/`, met de `LICENSE` erin, zoals plugins.qgis.org eist). Bekijk de inhoud met `unzip -l dist/motomo-*.zip`.

Elke bronfile begint met `# SPDX-License-Identifier: GPL-2.0-or-later`. De plugin gebruikt alleen wat QGIS zelf meelevert.

## Een release maken

1. Zet `version` in `motomo/metadata.txt` op de nieuwe versie, vul `changelog` daar in en voeg een kopje toe aan `CHANGELOG.md`. Merge naar `main`.
2. Zet de tag en push hem: `git tag v0.1.2 && git push origin v0.1.2`. De tag moet gelijk zijn aan `v` + `version`; anders breekt `release.yml` af.
3. `release.yml` draait de tests (die van `ci.yml`), pakt de zip en maakt er een GitHub-release van. Is het geheim `QGIS_PLUGINS_TOKEN` gezet, dan uploadt de workflow de zip daarna naar plugins.qgis.org; anders slaat die stap over en eindigt de workflow bij de GitHub-release.
4. Een beheerder van plugins.qgis.org keurt de versie goed, na een automatische beveiligingscontrole. Dat kan van minuten tot dagen duren.

De eerste versie van de plugin gaat met de hand: log in op plugins.qgis.org met je eigen account, upload de zip via https://plugins.qgis.org/plugins/add/ . Daarna kun je op `https://plugins.qgis.org/motomo/tokens/` een token voor alleen deze plugin maken en dat als geheim `QGIS_PLUGINS_TOKEN` in de repository zetten (`gh secret set QGIS_PLUGINS_TOKEN`). Bij de volgende tag uploadt de workflow zelf.
