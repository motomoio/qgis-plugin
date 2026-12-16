# Meting: "Zet op in QGIS" (Task 7)

Gemeten op 2026-12-16 met `qgis/qgis:3.44.16` (3.44.16-Solothurn) en `qgis/qgis:4.4.0` (4.4.0-Auckland), headless
(`QT_QPA_PLATFORM=offscreen`, `--platform linux/amd64`), tegen `postgis/postgis:18-3.6`. Beide versies gaven op elk
meetpunt dezelfde uitkomst; waar dat zo is staat er één kolom.

De eerdere metingen van core staan in `stack/lib/styles/src/project/__fixtures__/METING.md` (motomoio/core): het
formaat van het project, de login uit de omgeving (meetpunt 3) en `sslrootcert=system` (gemeten zonder `authcfg`).
Deze meting herhaalt alleen wat de plugin extra nodig heeft.

## Hoe gemeten

```sh
scripts/meting/meet.sh /tmp/meting          # ongeveer tien minuten; ruimt eigen containers en netwerk op
python3 scripts/meting/samenvatting.py /tmp/meting
```

`meet.sh` maakt een eigen CA en een servercertificaat voor `motomo-qgis-meting-pg` (alleen voor deze meting), zet een
PostGIS met TLS neer met de tabellen van beide fixtures (databases `klant` en `o'brien`, rol `meting` die alleen
leest) en draait per QGIS-versie:

- `meet-tls.py`, met en zonder de CA in de systeemopslag van de container (`update-ca-certificates`);
- `meet-overname.py` per weg (`clone`, `clone-na-patch`, `qlr`) en per fixture, online (deze PostGIS,
  `sslmode=verify-full`) en offline (een host die niet bestaat, zoals in de tests).

Containers en netwerk heten `motomo-qgis-meting-*`. De login staat alleen in een auth-configuratie (Basic) en nooit in
de uitvoer.

### De fixtures

`tests/qgis/fixtures/zonder-when.qgz` en `referentie-4.4.qgz` zijn `zonder-when.qgs` en `referentie-4.4.qgs` uit
`stack/lib/styles/src/project/__fixtures__/` van motomoio/core, commit `fa81d57656ca84633ba8bc8914cec1a5938f3528`
(#4269, op main), ingepakt zoals `packProject` het doet (één `motomo.qgs`, stored, 1980-01-01):

```sh
python3 scripts/meting/maak-fixtures.py <checkout van core>
```

`zonder-when.qgs` is wat de schrijver van core maakt (vier groepen, een eigen tekenvolgorde, twee stijlen op Pand, een
laag zonder motomo-stijl met de neutrale renderer, drie tabellen zonder geometrie). `referentie-4.4.qgs` is door QGIS
4.4 zelf geschreven. De meting zet in een kopie een filter (` sql=...`) op één laag, zoals de schrijver dat doet.

## Laag-overname

Drie wegen om de lagen uit een tweede `QgsProject` (ingelezen met `Qgis.ProjectReadFlag.DontResolveLayers`) in het
open project te zetten:

- `clone`: per laag `clone()` en daarna `setDataSource(...)` met `authcfg` in de bron;
- `clone-na-patch`: eerst `authcfg` in de XML van het bronproject, dan inlezen en per laag `clone()`;
- `qlr`: `QgsLayerDefinition.exportLayerDefinition(doc, knopen, context)`, `authcfg` in elke `<datasource>` en elk
  `source`-attribuut van het document, dan `QgsLayerDefinition.loadLayerDefinition(doc, project, groep, context)`.

| meetpunt (online, zonder-when)                                    | clone            | clone-na-patch      | qlr                 |
| ----------------------------------------------------------------- | ---------------- | ------------------- | ------------------- |
| verbinding vóór `authcfg` (mislukte PostGIS-meldingen)            | 45               | 0                   | 0                   |
| renderer Pand (`RuleRenderer`, 7 regels)                          | **singleSymbol** | RuleRenderer, 7     | RuleRenderer, 7     |
| stijlen Pand (`Pand standaard`, `Pand status`), actieve stijl     | + `default`, actief `default` | + `default`, actief `default` | gelijk, actief `Pand standaard` |
| filter Wegdeel (`subsetString`, aantal objecten)                  | gelijk, 1        | **leeg, 2**         | gelijk, 1           |
| neutrale renderer `Wijk <'Oost'>` (`singleSymbol`)                | ja               | ja                  | ja                  |
| groepen (BAG, BGT, Kadaster, Overig) en volgorde in de boom       | zelf nagebouwd   | zelf nagebouwd      | ja                  |
| tekenvolgorde (`<custom-order>`)                                  | nee              | nee                 | **nee**             |
| relaties (2 in de bron)                                           | 0                | 0                   | **0**               |
| `authcfg` in de bron, geen `user=`/`password=`                    | ja               | ja                  | ja                  |
| wachtwoord in het opgeslagen project                              | nee              | nee                 | nee                 |
| laag-id's                                                         | nieuw            | nieuw               | nieuw               |

Offline (de tests) gaf hetzelfde beeld, behalve dat elke laag ongeldig is en `subsetString()` dan leeg is; het filter
staat wel in de bron (`sql=` als laatste). `referentie-4.4` gaf in beide versies hetzelfde (Perceel houdt `standaard`
en `status` alleen via `qlr`; Eigendom buiten de groep blijft buiten de groep).

Verder gemeten:

- Met een `authcfg`-id dat niet in de auth-database staat, maakt `loadLayerDefinition` de lagen wel aan in het project
  maar blijven de knopen in de boom zonder laag (`layer()` is `None`). De plugin maakt de configuratie daarom altijd
  vóór het overnemen (`ensure_db_authcfg`), en `import_layers` controleert het.
- `QgsProject.writeEntry("motomo", "removed/<uuid>", ...)` weigert een sleutel die met een cijfer begint ("Entry token
  invalid"): elk deel van het pad wordt een XML-element. De plugin schrijft `removed/p-<project-id>`.

**Gekozen: `qlr`**, op beide versies. Het is de enige weg die stijl, stijlen met de actieve stijl, filter en renderer
behoudt én geen verbinding maakt voordat `authcfg` in de bron staat. De tekenvolgorde zet de plugin zelf
(`setCustomLayerOrder`), de groepen bouwt hij na in een groep per project (herkend aan `motomo/project`).

## TLS

libpq in beide images: `libpq5 18.6-0ubuntu0.26.04.1` (`psycopg2.extensions.libpq_version()` = 180006); QGIS linkt
`/usr/lib/x86_64-linux-gnu/libpq.so.5`. Elke laag heeft `sslmode=verify-full`; de login komt uit een auth-configuratie
(Basic), `PGSSLROOTCERT` staat bij de start niet in de omgeving.

| bron / omgeving (elk als eerste verbinding in een eigen proces)          | CA in systeemopslag | CA niet in systeemopslag                     |
| ------------------------------------------------------------------------ | ------------------- | -------------------------------------------- |
| e. `authcfg`, geen `sslrootcert`, geen `PGSSLROOTCERT`                    | geldig              | `SSL error: certificate verify failed`       |
| f. `user=`/`password=` in de bron, geen `sslrootcert` (tegenproef)        | `root certificate file "/root/.postgresql/root.crt" does not exist` | dezelfde melding |
| a. `authcfg` en `sslrootcert=system` in de bron                           | geldig              | `certificate verify failed`                  |
| c. `authcfg` en `os.environ["PGSSLROOTCERT"] = "system"` vóór de eerste verbinding | geldig     | `certificate verify failed`                  |

Wat daaruit volgt: **met `authcfg` (Basic) geeft QGIS zelf een `sslrootcert` mee.** Zonder de CA in de systeemopslag
meldt libpq "certificate verify failed" en niet "root.crt does not exist": er is dus een wortelbestand meegegeven, en
dat kent de CA alleen als hij in de systeemopslag staat. De verklaring (afgeleid, de code niet gelezen): de
Basic-methode schrijft bij `sslmode=verify-*` de vertrouwde wortels van QgsAuthManager (de systeemwortels van Qt plus
wat de gebruiker in QGIS toevoegde) naar een tijdelijk bestand. Zonder `authcfg` (f, en de meting van core) geldt dat niet. `PGSSLROOTCERT` is voor de lagen van de
plugin dus niet nodig.

`PGSSLROOTCERT=system` in de omgeving heeft een bijwerking op **elke andere** PostgreSQL-verbinding in QGIS (gemeten
met dezelfde database, met de CA in de systeemopslag):

| `sslmode` van de andere verbinding | met `PGSSLROOTCERT=system` in de omgeving                                         |
| ---------------------------------- | --------------------------------------------------------------------------------- |
| `disable`, `allow`, `require`      | mislukt: `weak sslmode "<modus>" may not be used with sslrootcert=system (use "verify-full")` |
| `prefer`, geen, `verify-ca`        | geldig (de server heeft een certificaat dat de systeemopslag kent)                |

Een gebruiker met een eigen database zonder TLS (`sslmode=disable`) of met `require` verliest die verbindingen dus
zodra de plugin `PGSSLROOTCERT=system` zet. **Gekozen: de plugin zet `PGSSLROOTCERT` niet** en leunt op `authcfg`;
`ensure_tls_roots` (`motomo/core/tls.py`, aangeroepen in `initGui`) laat de omgeving ongemoeid, laat een door de
gebruiker gezette `PGSSLROOTCERT` staan en meldt in het logboek als QgsAuthManager geen enkele vertrouwde wortel kent.
Een CA-bundel in de plugin, als die ooit nodig is, hoort bij de vertrouwde wortels van QgsAuthManager
(`storeCertAuthorities`) en komt in `ensure_tls_roots`; de aanroepers veranderen dan niet.

De volgorde a → b in één proces zegt niets over b: QGIS hergebruikt de verbinding van a (de `connectionInfo()` van
beide is gelijk, `sslrootcert` valt eruit). Daarom zijn e en f elk in een eigen proces gemeten.

## Proef op de echte omgeving

Gedaan door de eigenaar op 2026-12-16 met QGIS 3.44.8 uit de macOS-installer, tegen een gehoste database van motomo,
met de plugin zoals op de branch: inloggen en de sessie hervatten werkten; "Zet op in QGIS" gaf 5 geldige lagen met
`sslmode=verify-full`, zonder `PGSSLROOTCERT` in de omgeving, met `authcfg` in de bron en zonder wachtwoord; de stijl
tekende; een tweede "Zet op" voegde niets dubbel toe. Op macOS geeft Qt de systeemwortels dus door aan QgsAuthManager
(de weg uit "TLS" werkt daar).

Wat de proef verder opleverde (opgelost in fix-ronde 1): de lagen kwamen in een dubbele groep (het bronproject heeft
een hoofdgroep met de projectnaam), één gevulde entiteit had geen laag in het project van motomo zonder dat de plugin
dat zei, en zonder gekozen project waren de knoppen grijs zonder uitleg.

## Open

- **QGIS 4.x op macOS** en **QGIS op Windows** (installer): niet gemeten. Te proberen zonder `PGSSLROOTCERT` in de
  omgeving: geeft "Zet op in QGIS" geldige lagen? Dat hangt af van of Qt daar de systeemwortels aan QgsAuthManager
  doorgeeft (Instellingen → Opties → Authenticatie → Certificaatbeheer → Authorities moet de systeemwortels tonen).
  Lukt het niet: de uitweg is een CA-bundel in de plugin, via `ensure_tls_roots` (zie hierboven), niet
  `PGSSLROOTCERT`.
- De versie van de gebundelde libpq op Windows en macOS.

## Niet gemeten

- Relaties: geen van de drie wegen neemt ze over (0 van 2). Een aspecttabel staat er dus zonder de relatie naar zijn
  kaartlaag; het formulier toont de eigendommen van een perceel dan niet.
- Editor-widgets (`ValueMap` op `aard`): de meting las ze niet betrouwbaar uit (ook niet bij het bronproject zelf).
- Het kaartbeeld uit het bronproject: de schrijver van core zet geen `<ProjectViewSettings>` met een standaardbeeld,
  dus er valt niets over te nemen; alleen het CRS (EPSG:28992) gaat mee naar een leeg project.
