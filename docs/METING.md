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
scripts/meting/meet-crs.sh /tmp/meting-crs   # het CRS van een leeg project in een echt gestarte QGIS (fix-ronde 2)
scripts/meting/meet-herverbinden.sh /tmp/meting-herverbinden   # verbroken verbinding (TLS, hieronder); ook de test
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
zodra de plugin `PGSSLROOTCERT=system` zet. **Gekozen: de plugin zet `PGSSLROOTCERT` niet** en leunt op `authcfg`
(herzien in "Na een verbroken verbinding" hieronder: `authcfg` alleen geeft de wortels maar aan de eerste verbinding);
`ensure_tls_roots` (`motomo/core/tls.py`, aangeroepen in `initGui`) zet `PGSSLROOTCERT` niet, laat een door de
gebruiker gezette `PGSSLROOTCERT` staan en meldt in het logboek als QgsAuthManager geen enkele vertrouwde wortel kent
(sinds "Na een verbroken verbinding" zet hij wel `PGSYSCONFDIR` als die leeg is).
Een CA-bundel in de plugin, als die ooit nodig is, hoort bij de vertrouwde wortels van QgsAuthManager
(`storeCertAuthorities`) en komt in `ensure_tls_roots`; de aanroepers veranderen dan niet.

De volgorde a → b in één proces zegt niets over b: QGIS hergebruikt de verbinding van a (de `connectionInfo()` van
beide is gelijk, `sslrootcert` valt eruit). Daarom zijn e en f elk in een eigen proces gemeten.

### Na een verbroken verbinding (2026-12-17)

Gezien door de eigenaar op macOS (QGIS 3.44 en 4.4, echte omgeving): direct na "Zet op" zijn de lagen geldig; nadat
het project een tijd open stond kwam "labels: Data source invalid", en later het venster "Enter Credentials" met als
realm de verbinding mét gebruiker en wachtwoord en zonder `authcfg`, en de libpq-melding `root certificate file
"…/.postgresql/root.crt" does not exist`. Na het opnieuw laden van het project werkte het weer.

Gemeten met `scripts/meting/meet-herverbinden.sh` (`meet-herverbinden.py`, en de test
`tests/qgis/test_herverbinden.py`): drie PostGIS-servers in een eigen netwerk (TLS met een certificaat van een eigen
CA die in de systeemopslag van de QGIS-container staat; TLS met een CA die de container niet kent; zonder TLS), een
laag met labels, en `pg_terminate_backend` op de verbindingen van de leesrol als "verbinding valt weg". Een eigen
`QgsCredentials` vangt elk loginvenster af met realm en melding. Gelijk in 3.44.16 en 4.4.0.

**Oorzaak, twee wegen, één bron** (code gelezen bij `final-3_44_16` en `final-4_4_0`):

1. `QgsAuthBasicMethod::updateDataSourceUriItems` schrijft bij `sslmode=verify-*` de vertrouwde wortels van
   QgsAuthManager naar `tmp_basic_<uuid>.pem` in de tijdmap en geeft dat als `sslrootcert` mee. De constructor van
   `QgsPostgresConn` wist dat bestand direct na `PQconnectdb` (samen met `sslcert`/`sslkey`). Valt de verbinding weg,
   dan doet `QgsPostgresConn::PQexec` een `PQreset`, en libpq herverbindt met de opties van de eerste keer, dus met
   het gewiste bestand (los nagebootst met libpq: `root certificate file "/tmp/tmp_basic_….pem" does not exist`).
   De gedeelde leesverbinding van de laag (aantallen, unieke waarden, omvang, de controle bij een nieuwe laag) blijft
   daarna stuk; een tweede laag op dezelfde bron krijgt dezelfde gedeelde verbinding en is ongeldig; de verbindingen
   in de pool voor tekenen en labels (werkthreads) worden op dezelfde manier gereset en tekenen "Data source
   invalid" tot ze na 60 s stilte verlopen. Pas als alle lagen weg zijn (project opnieuw laden) verdwijnt de gedeelde
   verbinding.
2. `QgsPostgresProvider::hasSpatialIndex` maakt `QgsPostgresProviderConnection(mUri.uri())`: `uri()` zonder
   argument schrijft `authcfg` uit (gebruiker, wachtwoord, `sslrootcert`), en `QgsPostgresConn::connectionInfo` op
   die tekst laat `sslrootcert` weg. Die verbinding heeft dus gebruiker en wachtwoord maar geen wortels; libpq zoekt
   `~/.postgresql/root.crt`, en QGIS opent "Enter Credentials" met die tekst als realm. Dat is precies het venster
   van de eigenaar. `hasSpatialIndex` roepen het tabblad Informatie van de laageigenschappen en de
   processing-algoritmen aan. Elke aanroep laat bovendien een `tmp_basic_*.pem` in de tijdmap achter.

`sslrootcert` in de laagbron zelf helpt bij geen van beide: `QgsDataSourceUri::connectionInfo` laat de parameter
weg, en bij `verify-*` zet de Basic-methode haar eigen tijdelijke bestand ervoor in de plaats.

| bron van de laag (CA in de systeemopslag)                                   | geldig | tekenen | `hasSpatialIndex`               | na `pg_terminate_backend`: leesverbinding / tekenen / tekenen weer / tweede laag | achtergebleven `tmp_basic_*.pem` |
| --------------------------------------------------------------------------- | ------ | ------- | ------------------------------- | ------------------------------------------------------------- | --- |
| `sslmode=verify-full authcfg=…` (tot nu toe)                                 | ja     | goed    | **loginvenster**, root.crt      | **stuk / Data source invalid / goed / ongeldig**              | 1   |
| idem plus `sslrootcert=system`                                              | ja     | goed    | **loginvenster**, root.crt      | **stuk / Data source invalid / goed / ongeldig**              | 1   |
| idem plus `sslrootcert='<blijvend bestand>'`                                 | ja     | goed    | **loginvenster**, root.crt      | **stuk / Data source invalid / goed / ongeldig**              | 1   |
| `service='motomo-…' authcfg=…`; in de service host, poort, `sslmode=verify-full`, `sslrootcert=<blijvend bestand>` | ja | goed | geen venster | goed / goed / goed / geldig | 0 |
| idem met `sslrootcert=system` in de service                                 | ja     | goed    | geen venster                    | goed / goed / goed / geldig                                   | 0   |

Na een tweede `pg_terminate_backend` gaf alleen de service-weg weer "goed". Het wachtwoord stond in geen enkele
laagbron. Met de service-weg en de CA **niet** in de systeemopslag is de laag ongeldig met `SSL error: certificate
verify failed`: de controle is niet zwakker dan met het tijdelijke bestand.

Andere wegen, niet gekozen:

- PKI-methoden (`PKI-Paths`, `PKI-PKCS#12`, `Identity-Cert`) schrijven voor PostgreSQL ook tijdelijke bestanden
  (`tmppki_<uuid>.pem`, code gelezen) die `QgsPostgresConn` direct wist; dezelfde fout, en ze vragen een
  clientcertificaat.
- De Basic-configuratie kent geen parameter voor de wortels of de bewaartijd van het bestand.
- `PGSSLROOTCERT` (een pad of `system`) helpt niet: QGIS geeft bij `verify-*` altijd een expliciete `sslrootcert`
  mee, en `PQreset` herhaalt die (code gelezen). Met `system` mislukken bovendien disable/allow/require van andere
  verbindingen (gemeten, zie boven); met een pad gaat `sslmode=require` volgens de documentatie van libpq ook het
  certificaat controleren (niet gemeten).
- Zelf de kapotte verbinding opruimen (lagen opnieuw laden als QGIS "connection still bad after reset" logt): de
  gedeelde verbinding verdwijnt pas als geen enkele laag haar meer heeft, de melding is vertaald, en het loginvenster
  van `hasSpatialIndex` blijft.

**Gekozen: de service-weg** (`motomo/core/tls.py`, `motomo/core/layers.py`). `ensure_db_authcfg` maakt naast de
auth-configuratie een service `motomo-<authcfg-id>` in `<QGIS-profiel>/motomo/pg/pg_service.conf` met host, poort,
`sslmode` uit de login en `sslrootcert=<QGIS-profiel>/motomo/pg/wortels.pem`, een blijvend bestand met dezelfde
wortels als de Basic-methode meegeeft (`QgsAuthManager.trustedCaCerts()`, ook wat de gebruiker in QGIS toevoegde;
niet `system`, omdat dat afhangt van de OpenSSL-paden van de libpq die QGIS meelevert). De laagbron wordt
`dbname='…' service='motomo-…' authcfg=…` zonder host, poort en `sslmode`; zonder `sslmode` in de bron schrijft de
Basic-methode geen tijdelijk bestand en zet ze alleen gebruiker en wachtwoord in de verbinding. `ensure_tls_roots`
(initGui, vóór een project bij het starten opengaat) schrijft de wortels en het servicebestand opnieuw en zet
`PGSYSCONFDIR` op die map. Het wachtwoord staat in geen van die bestanden.

`PGSYSCONFDIR` en de andere verbindingen van de gebruiker (zonder `authcfg`, login in de bron):

| verbinding van de gebruiker                                          | zonder PGSYSCONFDIR | met PGSYSCONFDIR, alleen de eigen services | na `ensure_tls_roots` van de plugin |
| -------------------------------------------------------------------- | ------------------- | ----------------------------------------- | ----------------------------------- |
| `sslmode=disable` en zonder `sslmode`, server zonder TLS             | geldig              | geldig                                    | geldig                              |
| `sslmode=require` en `prefer`, certificaat van een onbekende CA      | geldig              | geldig                                    | geldig                              |
| `sslmode=verify-full`, certificaat van een onbekende CA              | ongeldig (root.crt) | ongeldig (root.crt)                       | ongeldig (root.crt)                 |
| `service=…` uit het systeembrede `pg_service.conf` van libpq         | geldig              | **ongeldig** ("definition of service not found") | geldig                       |

libpq leest eerst `PGSERVICEFILE` of `~/.pg_service.conf` van de gebruiker en pas daarna `$PGSYSCONFDIR/pg_service.conf`
in plaats van het systeembrede bestand in zijn ingebouwde map. Die map is in beide images gemeten (de leesbare
teksten in `/usr/lib/x86_64-linux-gnu/libpq.so.5`, waar QGIS tegen linkt): `/etc/postgresql-common`, naast
`%s/pg_service.conf`, `.pg_service.conf` en `PGSYSCONFDIR`; `sys.prefix` is `/usr`.
Daarom neemt de plugin het systeembrede bestand over achter de eigen services (`systeembrede_servicebestanden`): uit
`/etc/postgresql-common`, `/etc` en `<sys.prefix>/etc`, elk bestand dat er is, zonder dubbele. Dat is een kopie bij elke start van QGIS en bij elk "Zet
op". Bevat een map buiten deze lijst het bestand van de ingebouwde map (zoals mogelijk bij de libpq die QGIS op macOS
en Windows meelevert; niet gemeten), dan gaan die services verloren zolang `PGSYSCONFDIR` gezet is.

`PGSYSCONFDIR` staat in de omgeving van het QGIS-proces en wordt dus geërfd door elk proces dat QGIS start: een
tweede QGIS-profiel (de plugin herkent zijn eigen map aan het markeerbestand `.motomo-pg` en zet dan de map van het
eigen profiel), een processing-algoritme dat GDAL/ogr2ogr of psql aanroept, een terminal uit een plugin. Daar geldt
hetzelfde: een service in `~/.pg_service.conf` gaat voor, een service uit het systeembrede bestand komt uit de kopie.

Heeft de gebruiker zelf `PGSYSCONFDIR` gezet, kan de plugin niet in de profielmap schrijven, of is
`motomo-services.conf` onleesbaar (dat wordt dan niet overschreven), dan blijft de omgeving zoals hij was, logt de
plugin waarom, en zet hij de lagen op de oude manier op (met de fout hierboven). "Zet op in QGIS" en "Toevoegen"
melden dat dan als regel bij het project en één keer per sessie in de berichtenbalk. Een service komt er alleen bij
`sslmode` `verify-ca` of `verify-full`; de bestanden zijn 0600 en de map 0700, omdat de kopie van het systeembrede
bestand een `password=` kan bevatten. Schrijven gaat via een uniek tijdelijk bestand en `os.replace`, met een paar
nieuwe pogingen als dat een `PermissionError` geeft (Windows, zolang libpq het bestand open heeft; niet gemeten).

**Bestaande projecten.** Lagen die al met de oude bron (`host=… sslmode=verify-full authcfg=…`) in een project staan,
houden die: "Zet op in QGIS" en "Toevoegen" voegen alleen ontbrekende lagen toe en wijzigen geen bestaande laag. Wie
het herstel wil, haalt de groep van het motomo-project (of de lagen) weg en zet ze opnieuw op: "Zet op in QGIS" biedt
weggehaalde lagen opnieuw aan ("Toevoegen"); daarna opslaan. Eigen stijlwijzigingen aan die lagen gaan dan verloren.
Een project dat met de nieuwe bron is opgeslagen, opent alleen met de plugin aan (de service komt van de plugin), net
zoals `authcfg` alleen werkt in het QGIS-profiel waar de auth-configuratie staat.

## Proef op de echte omgeving

Gedaan door de eigenaar op 2026-12-16 met QGIS 3.44.8 uit de macOS-installer, tegen een gehoste database van motomo,
met de plugin zoals op de branch: inloggen en de sessie hervatten werkten; "Zet op in QGIS" gaf 5 geldige lagen met
`sslmode=verify-full`, zonder `PGSSLROOTCERT` in de omgeving, met `authcfg` in de bron en zonder wachtwoord; de stijl
tekende; een tweede "Zet op" voegde niets dubbel toe. Op macOS geeft Qt de systeemwortels dus door aan QgsAuthManager
(de weg uit "TLS" werkt daar).

Wat de proef verder opleverde (opgelost in fix-ronde 1): de lagen kwamen in een dubbele groep (het bronproject heeft
een hoofdgroep met de projectnaam), één gevulde entiteit had geen laag in het project van motomo zonder dat de plugin
dat zei, en zonder gekozen project waren de knoppen grijs zonder uitleg.

Daarna, ook door de eigenaar op 2026-12-16, met **QGIS 4.4.0 uit de macOS-installer** tegen dezelfde gehoste
database: 5 geldige lagen met `sslmode=verify-full` zonder `PGSSLROOTCERT`, de stijl tekende, een tweede "Zet op"
voegde niets dubbel toe. Eén fout: in een nieuw, onaangeroerd project (0 lagen, EPSG:4326) bleef het project-CRS
EPSG:4326 in plaats van EPSG:28992 (opgelost in fix-ronde 2, zie hieronder).

### Het CRS van een leeg project (fix-ronde 2)

Gemeten met `scripts/meting/meet-crs.sh`: een echt gestarte QGIS (`xvfb-run qgis --code meet-crs.py`) in
`qgis/qgis:4.4.0` en `3.44.16`, met de plugin gestart via `classFactory` + `initGui`, een PostGIS onder de hostnaam
van de fixture zodat de lagen geldig worden, en de fixture `zonder-when` opgezet in een nieuw project (0 lagen,
EPSG:4326, `isDirty()` onwaar, standaardinstelling "CRS van de eerste laag" = `UseCrsOfFirstLayerAdded`). Elke
`crsChanged` is vastgelegd met de Python-stapel.

| weg | QGIS vraagt welke transformatie | direct na Zet op | na 3 s | na een eigen laag (EPSG:3857) |
| --- | --- | --- | --- | --- |
| zoals vóór de fix | ja (venster, met OK gesloten) | EPSG:4326 | EPSG:4326 | EPSG:4326 |
| zoals vóór de fix | nee | EPSG:28992 | **EPSG:4326** | EPSG:4326 |
| met de fix | ja | EPSG:28992 | EPSG:28992 | EPSG:28992 |
| met de fix | nee | EPSG:28992 | EPSG:28992 | EPSG:28992 |

Gelijk in beide versies. Met de instelling "vooraf ingesteld CRS" (`UsePresetCrs`) bleef EPSG:28992 ook zonder fix.

**Oorzaak:** de plugin zette het CRS goed (`setCrs(EPSG:28992)`), maar de brug tussen lagenboom en kaart van QGIS
(`QgsLayerTreeMapCanvasBridge`, `autoSetupOnFirstLayer`) neemt bij de eerste lagen in een leeg project uitgesteld,
in de volgende ronde van de event loop, het CRS van de eerste laag over (de lagen van motomo staan in EPSG:4326) en
overschrijft daarmee het CRS van het motomo-project; de `crsChanged` naar EPSG:4326 komt met een lege Python-stapel,
dus uit C++. Opent QGIS een venster voor de transformatie, dan draait die ronde al binnen `setCrs`. In de tests zat
geen kaart, dus daar bleef het groen.

**Fix:** "Zet op" zet `autoSetupOnFirstLayer` van de brug uit tijdens het opzetten en pas na die uitgestelde ronde
weer aan (`zonder_crs_van_eerste_laag` in `motomo/ui/projects_tab.py`; de plugin geeft
`iface.layerTreeCanvasBridge` door). Een project met lagen van de gebruiker houdt zijn CRS: daar zet de plugin geen
CRS en heeft de brug zijn eerste lagen al gehad. Getest met een echte brug en kaart in `tests/qgis/test_zet_op.py`.

Bijvangst: in een vers profiel vraagt QGIS bij de eerste laag in een ander CRS welke transformatie (RD ↔ WGS 84);
dat venster hoort bij QGIS en blijft.

## Ronde met de zip (2026-12-17)

De zip uit `bash scripts/package.sh` (de stand van `main`, commit 5ad680d), geïnstalleerd via **Plug-ins → Plug-ins
beheren en installeren → Installeren vanuit ZIP**, op macOS tegen de echte omgeving.

| Stap | QGIS 3.44 | QGIS 4.4 |
|---|---|---|
| Installeren uit ZIP; de plugin geldt als compatibel | goed | goed |
| Register doorzoeken zonder in te loggen | goed | goed |
| Toegang aanvragen opent een e-mail | goed | goed |
| Inloggen, Mijn projecten | goed | goed |
| Zet op in QGIS in een leeg project; het project krijgt EPSG:28992 | goed | goed |
| Tweede keer: er komt niets bij | goed | goed |
| AHN-uitsnede voor het kaartbeeld | goed | goed |
| Uitloggen via "wissel…" | goed | goed |

De uitkomsten per stap zijn van de eigenaar, die de ronde deed. Dit is de eerste ronde op de echte omgeving met de
herschreven netwerkweg (`QgisTransport.request` rechtstreeks over `QgsNetworkAccessManager`) en met
`qgisMaximumVersion=4.99`.

**Netwerkcache.** Na de ronde is de schijfcache van beide versies nageteld met een script dat alleen telt: geen enkel
item van de API of de raster-dienst, geen antwoord met het veld `password`, geen verzoekkop met een bearer en geen
GeoTIFF. Ook de items van vóór het herstel waren weg; het opruimen bij het laden werkt dus op een echte cache van
tienduizenden items.

## Een laag die niet laadt (2026-12-19, motomoio/core#4431)

Gemeten met 0.1.3 in `qgis/qgis:3.44.16` en `qgis/qgis:4.4.0`, tegen de PostGIS van `scripts/ci/postgis-tls.sh`
(een login die alleen leest, de service van de plugin, `verify-full`), met het referentieproject waarin Meetpunt naar een tabel
`motomo_data.drone` wijst die er niet is. In beide versies hetzelfde:

| geval | `added` | in het project | tijd op de hoofdthread |
| --- | --- | --- | --- |
| tabel `drone` bestaat niet, de rest wel | alle 3 | Drones ongeldig, Perceel en Eigendom geldig | 0,6 s (4.4: 0,9 s) |
| daarna de tabel gemaakt, opnieuw Zet op | niets; alle 3 in `skipped_present` | Drones blijft ongeldig | 0,0 s |
| verkeerd wachtwoord | alle 3 | alle 3 ongeldig | 0,6 s |
| poort dicht | alle 3 | alle 3 ongeldig | 0,07 s |
| poort neemt verbindingen aan en antwoordt nooit | alle 3 | alle 3 ongeldig | 90 s: 30 s per laag |

QGIS zet in het logboek (PostGIS, niveau waarschuwing) bij de ontbrekende tabel "Unable to determine table access
privileges for the "motomo_data"."drone" relation ... relation "motomo_data.drone" does not exist", en bij een
verbinding die mislukt "Connection to database failed" met de tekst van libpq. `keys_in` telde de ongeldige laag als
aanwezig, `missing_layers` gaf hem niet meer, en de knop "Toevoegen" stond op "staat al in het project". Wat het
venster van QGIS daarbij laat zien (de waarschuwing bij de laag in de lagenboom, een balk) is niet gemeten: de images
draaien zonder QGIS-venster.

De controle die 0.1.4 vooraf doet (`layers.check_database`: `createConnection` van de PostgreSQL-provider met dezelfde
service en `authcfg` als de lagen, en één `executeSql` op `pg_class`), gemeten in een QgsTask: geeft de tabellen in
0,2 s; verkeerd wachtwoord en dichte poort geven `QgsProviderConnectionException` in 0,06 en 0,0 s; een poort die
niet antwoordt geeft die fout na 30 s, in de werkthread. Een verkeerd wachtwoord en een onbereikbare database zijn
daarbij niet uit elkaar te houden zonder de tekst van libpq te lezen: de melding noemt ze samen.

### Een ongeldige laag ter plekke herstellen (2026-12-19)

Een ongeldige laag die er al staat wordt niet vervangen maar hersteld met `setDataSource(bron, naam, provider,
ProviderOptions(), loadDefaultStyleFlag)` op dezelfde laag, met de bron opnieuw door `_met_authcfg`. Gemeten in beide
images tegen dezelfde database (`n2-4431/meet3.py`): Perceel opgezet, door de "gebruiker" rood gemaakt, labels op
`gemeente`, filter `gemeente = 'Utrecht'`, verplaatst naar een eigen groep; opgeslagen; geopend zonder `PGSYSCONFDIR`
(de service van de plugin onvindbaar): ongeldig, met renderer, kleur, labels, id en plek nog in de laag, het filter
leeg. Daarna hersteld:

| | 3.44.16 | 4.4.0 |
| --- | --- | --- |
| `loadDefaultStyleFlag=False`: id, renderer, kleur, labels, filter, groep, plek | alles gelijk, geldig, 1 rij | alles gelijk, geldig, 1 rij |
| `loadDefaultStyleFlag=True` | kleur wordt een willekeurige standaardkleur | idem |
| laag uit 0.1.3 (ongeldig binnengekomen, daarna tabel gemaakt) | geldig, zelfde id en stijl uit het project | idem |
| tabel ontbreekt nog | blijft ongeldig, niets veranderd | idem |

De plugin gebruikt dus `False`. Het filter staat in de bron (`sql=`) en komt daarmee terug.

Niet gemeten: verwijzingen naar het laag-id buiten de laag (lay-outs, kaartthema's, joins, relaties). Het id blijft
gelijk, dus ze zouden moeten blijven kloppen.

De controle verbindt eerst met `SELECT 1` en vraagt daarna de tabellen; mislukt alleen de tweede, dan geldt de
database als bereikbaar met een onbekende tabellenlijst (alles laden, de controle na het laden beslist). De time-out
van een verbinding is die van QGIS (Instellingen, `PostgreSQL/default_timeout`, standaard 30 s); met 3 s duurde de
controle tegen een poort die niet antwoordt 3,0 s, in de werkthread, terwijl de hoofdthread elke 50 ms een timer
afhandelde.

Herstel raakt alleen een laag die nog op dezelfde tabel en verbinding staat als de bron in het projectbestand van
motomo: schema, tabel, geometriekolom en database altijd gelijk (filter en sleutelkolom mogen afwijken), en als
verbinding de ruwe bron of die met de huidige service en het huidige authcfg, de service van de plugin met een ander
id (`motomo-<id>` met authcfg `<id>`, zonder host, poort of gebruiker; kent dit profiel die service, dan alleen als
host en poort gelijk zijn aan die van de huidige login), of de oude hostvorm met host en poort van de ruwe bron,
zonder gebruiker (herstelronde 3). Een eigen service, een andere host, een service met een authcfg dat er niet bij
hoort of een bekende motomo-service van een andere database blijven onaangeroerd. Blijft de laag na de nieuwe bron ongeldig, dan krijgt hij de oude bron terug. Gemeten in beide images
(`n2-4431/meet4.py`, een laag op een tabel die niet bestaat): `setDataSource` met dezelfde bron, met de ruwe bron
uit het projectbestand en terug naar de service-bron kostte elk 0,000 tot 0,003 s, en zette `isDirty()` van het project
in geen van de gevallen. Bij een database die niet antwoordt zou het terugzetten zo lang duren als de time-out; de
plugin zet de bron daarom alleen opnieuw na een controle die de tabel zag.

## Eigen standaard bij Zet op (2026-12-29, motomoio/core#4780)

Gemeten in `qgis/qgis:3.44.16` en `qgis/qgis:4.4.0`, tegen de PostGIS van `scripts/ci/postgis-tls.sh` met de stijlopslag
van een klantdatabase (`scripts/ci/stijlen.sql`: `motomo_stijlen.layer_styles` met rijbeveiliging en de view
`public.layer_styles`). De login `schrijver` heeft voor `motomo_data.perceel` (`geometry`) een stijl "rood" met
`useasdefault`: een effen vulling `#ff0000`. De plugin leest als `meting`, die alleen leest. Zet op met het
referentieproject; in beide versies hetzelfde:

| plugin | actieve stijl van Perceel | stijlen op de laag | vulling |
| --- | --- | --- | --- |
| 0.1.12 (vóór) | `standaard` | `standaard`, `status` | `#c80000`, uit het project van motomo |
| deze wijziging (na) | `rood` | `rood`, `standaard`, `status` | `#ff0000`, de eigen standaard |

Vóór deze wijziging kreeg de laag dus de stijl uit het project van motomo, ook als de database een eigen standaard
had: de lagen komen uit het projectbestand en QGIS laadt daarbij geen standaardstijl uit de database. Dat was uit de
code afgeleid en is hiermee gemeten. De test die dit vasthoudt is `tests/qgis/test_eigen_stijl.py`
(`test_zet_op_met_eigen_standaard`), in de CI-job `herverbinden`.

Wat de meting verder liet zien:

- `executeSql` van de PostgreSQL-provider geeft een `timestamp` als `QDateTime` en een NULL als `QVariant`, niet als
  tekst of `None`. Als tekst sorteert een `QDateTime` fout (september na december). De query geeft `update_time`
  daarom als tekst van vaste breedte (`to_char`).
- `importNamedStyle` zet de eigenschappen uit de QML op de laag, ook als de stijlsoort "eigenschappen"
  (`CustomProperties`) is uitgesloten. QGIS schrijft de eigenschappen van de laag mee in de QML die het in
  `layer_styles` bewaart, dus een stijl die op een laag van motomo is gemaakt, draagt `motomo/project` en `motomo/key`
  van die laag. De plugin zet zijn eigenschappen daarom na de eigen stijl opnieuw.
- De stijlbeheerder bewaart de stijl van motomo op het moment dat de eigen stijl de actieve wordt, met de
  eigenschappen die de laag dan heeft, en zet die bij terugschakelen op de laag. Stonden `motomo/project` en
  `motomo/key` er toen nog niet op, dan zijn ze na terugschakelen weg en zet de volgende Zet op een tweede laag neer.
  De plugin zet ze daarom ook vóór de eigen stijl.
- Een QML voor punten op een vlakkenlaag weigert `importNamedStyle` (`False`); de laag houdt dan de stijl van motomo.
- `QgsMapLayerStyleManager.styles()` geeft de namen op alfabet, niet in de volgorde van toevoegen.

In QGIS-desktop (3.44.8 op macOS, 2026-12-29), met de code van deze wijziging geladen naast de geïnstalleerde plugin
en dezelfde testdatabase op een poort van de eigen machine (`sslmode=require`): Perceel komt geldig in een project
dat al lagen had, met `rood` als actieve stijl en getekend in `#ff0000`; terugschakelen naar `standaard` tekent
`#c80000` en laat `motomo/key` en `motomo/project` staan; een tweede Zet op voegt dan niets toe. De lagen die er al
stonden zijn niet geraakt.

Niet gemeten: een echte klantdatabase, het tabblad "Mijn projecten" in het venster (de meting riep `import_layers`
rechtstreeks aan), en wat het stijlmenu van de laag laat zien.

## Stijlen lezen en toepassen (2026-12-29, motomoio/core#4781)

Gemeten in `qgis/qgis:3.44.16` en `qgis/qgis:4.4.0`, tegen dezelfde PostGIS als hierboven, met
`md = QgsProviderRegistry.instance().providerMetadata("postgres")`; in beide versies hetzelfde:

- **Verbinden zonder laag.** `QgsDataSourceUri.setConnection(host, poort, database, "", "", decodeSslMode("verify-full"),
  authcfg)` en daarna de service van de plugin (`layers._met_authcfg`) geeft
  `dbname='klant' service='motomo-<id>' authcfg=<id>`: een bron zonder tabel, host of login.
  `md.createConnection(QgsDataSourceUri(bron).connectionInfo(False), {})` verbindt daarmee in een werkthread.
- **Eén QML ophalen.** `md.getStyleById(bron, str(id), "")` geeft de QML als tekst, ook met een bron zonder tabel. Het
  derde argument is in Python verplicht. Een id dat niet bestaat en een rij zonder QML geven een lege tekst.
- **Eén QML ophalen zonder verbinding.** Bij een geweigerde login geeft `getStyleById` ook een lege tekst, zonder
  exception: niet te onderscheiden van een verwijderde stijl. `lees_qml` maakt daarom eerst een verbinding en draait
  `SELECT 1`, zoals `lees`, en geeft `Onbereikbaar` als dat niet lukt.
- **Een ander lid op hetzelfde profiel.** De plugin heeft één auth-configuratie per database, dus de verbindingstekst is
  voor elk lid gelijk, en QGIS deelt een open verbinding op die tekst. Na een wissel van `meting` naar `schrijver` gaf
  `select current_user` nog `meting`, ook na 40 s; pas na 100 s zonder gebruik `schrijver`. `lees` vergelijkt de
  eigenaar van een stijl daarom zelf met de naam van de login, en gebruikt `owner = current_user` niet.
- **Waarden uit `executeSql`.** Een `timestamp` komt als `QDateTime` en NULL als `QVariant` (zie "Eigen standaard bij
  Zet op"); `stijlen.STIJLEN_SQL` houdt daar al rekening mee.
- **Eigenschappen van de laag.** `importNamedStyle` zet altijd de eigenschappen uit de QML op de laag, en de
  stijlbeheerder bewaart de eigenschappen bij een stijl zodra een andere de actieve wordt en zet ze bij terugschakelen
  terug (zie "Eigen standaard bij Zet op"). `pas_toe` zet `motomo/project`, `motomo/key` en `motomo/entity` daarom na
  het inlezen terug naar wat ze waren.

De tests die dit vasthouden staan in `tests/qgis/test_stijlopslag.py`, in de CI-job `herverbinden`.

## Stijlen schrijven (2026-12-29, motomoio/core#4782)

Gemeten in `qgis/qgis:3.44.16` en `qgis/qgis:4.4.0`, tegen dezelfde PostGIS als hierboven, met
`md = QgsProviderRegistry.instance().providerMetadata("postgres")` en `bron` = de verbindingstekst met
`setDataSource("motomo_data", tabel, geometriekolom)`, zonder sleutelkolom of srid; in beide versies hetzelfde:

1. **Bewaren.** `md.saveStyle(bron, qml, sld, naam, "", "", useAsDefault, "")` werkt in een werkthread en geeft
   True of False; het laatste argument is in Python verplicht. Een nieuwe naam geeft een rij met `owner` = de login. Een
   lege SLD geeft False (de kolom is xml); `<sld/>` werkt. `type` komt uit de bron: zonder type wordt het
   `Unknown geometry`, met `setWkbType(laag.wkbType())` het soort geometrie (`Polygon`), net als bij
   `saveStyleToDatabase` van de laag zelf. QGIS zoekt een bestaande stijl op dat type of een lege `type`. Met
   `Unknown geometry` vindt `md.loadStyle(laag.source(), "")` de stijl dus niet, en geeft overschrijven van een stijl
   die QGIS zelf bewaarde een tweede rij met dezelfde naam. `bewaar` vraagt daarom het type van de laag.
2. **Een naam die al bestaat.** Dan doet `saveStyle` op die laag een UPDATE, van wie de rij ook is. Is ze van een
   ander, dan raakt die UPDATE door de rijbeveiliging nul rijen en geeft `saveStyle` toch True: er is niets bewaard.
   Hetzelfde geldt voor `md.deleteStyleById(bron, id, "")`. De naam wordt daarom vooraf beoordeeld, en verwijderen
   gaat met eigen SQL.
3. **Een eigen rij overschrijven** vervangt de QML, zet `useasdefault` op het meegegeven argument en laat
   `update_time` staan.
4. **`useAsDefault=True`** haalt de vlag van de andere eigen rijen van die laag; rijen van anderen blijven. `bewaar`
   geeft daarom altijd False mee en zet de vlag van een overschreven standaard zelf terug.
5. **Zonder schrijfrecht** (`meting`) geeft `saveStyle` False. De eigen SQL geeft dan een fout van de database, en dus
   `Onbereikbaar`.
6. **`update ... returning id` en `delete ... returning id`** via `executeSql` geven `[[id]]` als de rij geraakt is en
   `[]` als de rijbeveiliging het tegenhield, zonder fout.
7. **Een id meegeven.** `executeSql` kent geen parameters. Eén aanroep met twee opdrachten werkt en geeft het resultaat
   van de laatste: `select set_config('motomo.stijl', '<id>', true);` en daarna de vaste opdracht met
   `current_setting('motomo.stijl')::int`.

De SLD komt uit `exportSldStyleV3` (vanaf 3.44): `exportSldStyle` is verouderd en geeft zijn foutmelding in Python niet
terug. De tekst is dezelfde. `exportSldStyleV3` meldt een fout bij symbologie die SLD niet kent (een verloop, een
warmtekaart), maar geeft dan toch een bruikbaar document.

**Na een wissel van lid** (2026-12-30; eerst `schrijver`, daarna `vuller` in dezelfde auth-configuratie) gaf
`select current_user` nog `schrijver`, maar `saveStyle` schreef meteen als `vuller`: het gebruikt niet de gedeelde
verbinding van `executeSql`, maar een eigen. De controle vooraf (`AndereLogin`) kijkt naar de gedeelde verbinding. Ze
houdt het nieuwe lid tegen zolang die nog van het vorige is, maar ziet niet dat de auth-configuratie al van een ander
is dan de naam die `bewaar` meekrijgt.

De tests die dit vasthouden staan in `tests/qgis/test_stijlen_schrijven.py`, in de CI-job `herverbinden`.

## Open

- **QGIS op Windows** (installer): niet gemeten. Te proberen zonder `PGSSLROOTCERT` in de omgeving: geeft "Zet op in
  QGIS" geldige lagen? Dat hangt af van of Qt daar de systeemwortels aan QgsAuthManager doorgeeft (Instellingen →
  Opties → Authenticatie → Certificaatbeheer → Authorities moet de systeemwortels tonen). Lukt het niet: de uitweg is
  een CA-bundel in de plugin, via `ensure_tls_roots` (zie hierboven), niet `PGSSLROOTCERT`. Daar ook nagaan dat een
  nieuw project EPSG:28992 krijgt.
- De versie van de gebundelde libpq op Windows en macOS.
- **De service-weg op macOS en Windows** (zie "Na een verbroken verbinding"): gemeten alleen in de Linux-images. Op
  de echte omgeving na te gaan: na "Zet op" heeft de bron `service='motomo-…'`; de laageigenschappen openen zonder
  loginvenster; na slaap of een andere wifi blijven de lagen tekenen. Op Windows ook: werkt een `sslrootcert` met
  backslashes en spaties in `pg_service.conf`, en zet het OSGeo4W- of MSI-pakket zelf `PGSYSCONFDIR` (dan valt de
  plugin terug op de oude bron). De ingebouwde map van de libpq van QGIS op macOS en Windows is niet bekend (te meten
  met `strings` op de meegeleverde libpq, zoals hierboven voor de images); staat het systeembrede servicebestand niet
  op een van de kandidaatplekken, dan neemt de plugin het niet over.

## Niet gemeten

- Windows-paden met niet-ASCII-tekens (bijvoorbeeld een gebruikersnaam met een accent) in `PGSYSCONFDIR` en in
  `sslrootcert` van `pg_service.conf`: niet te meten in de Linux-images. Of libpq op Windows die paden goed leest,
  hangt af van de codering die het daar gebruikt.

- Relaties: geen van de drie wegen neemt ze over (0 van 2). Een aspecttabel staat er dus zonder de relatie naar zijn
  kaartlaag; het formulier toont de eigendommen van een perceel dan niet.
- Editor-widgets (`ValueMap` op `aard`): de meting las ze niet betrouwbaar uit (ook niet bij het bronproject zelf).
- Het kaartbeeld uit het bronproject: de schrijver van core zet geen `<ProjectViewSettings>` met een standaardbeeld,
  dus er valt niets over te nemen; alleen het CRS (EPSG:28992) gaat mee naar een leeg project.
