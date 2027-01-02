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

## Offline kopie naar een GeoPackage (2026-12-30, motomoio/core#4837)

De meting vóór de bouw van stap 4 (offline werken met een lokale kopie, epic motomoio/core#4296). Geen plugincode:
alleen wat QGIS en GDAL doen. Gemeten in QGIS 3.44.8 en 4.4.0 op macOS (arm64), zonder venster met de Python van de
app zelf (`QT_QPA_PLATFORM=offscreen /Applications/<app>/Contents/MacOS/python`), één keer in de draaiende
QGIS-desktop 3.44.8, en voor punt 2 ook in `qgis/qgis:3.44.16` en `qgis/qgis:4.4.0` (Linux). **Windows was niet
beschikbaar en is niet gemeten.**

```sh
# eigen PostGIS met de fixtures (filters, alle kolomtypes, gebogen en gemengde geometrie, 1 miljoen vlakken)
docker run -d --name motomo-qgis-meting-kopie-pg -e POSTGRES_PASSWORD=... -e POSTGRES_DB=klant -p 127.0.0.1:55433:5432 postgis/postgis:17-3.6-alpine
psql -h 127.0.0.1 -p 55433 -U postgres -d klant -f scripts/meting/kopie-fixtures.sql
export MEET_HOST=127.0.0.1 MEET_POORT=55433 MEET_DB=klant MEET_GEBRUIKER=postgres MEET_WACHTWOORD=... QT_QPA_PLATFORM=offscreen
PY=/Applications/QGIS.app/Contents/MacOS/python
$PY scripts/meting/meet-kopie.py kopie groot geometrie id /tmp/meting        # punt 1
$PY scripts/meting/meet-kopie.py vervang /tmp/meting                         # punt 2
$PY scripts/meting/meet-kopie.py trouw typeproef geometrie id /tmp/meting    # punt 3
$PY scripts/meting/meet-kopie.py filters /tmp/meting                         # punt 3
scripts/meting/meet-wissel.sh $PY /tmp/meting lees                           # punt 4 (ook: open, kopie groot)
```

Tegen een klantdatabase is alleen gelezen (`kopie`, `alles` en `trouw`, met `default_transaction_read_only=on`): de
database van één organisatie, met BGT-, BAG- en plantabellen van een gemeente. De verbinding liep door een tunnel en
niet over de weg van een lid (publieke route, eigen login); de tijden hieronder zeggen dus niets over die route. De
foutmelding van QGIS bij een mislukte verbinding bevat de hele verbindingsregel met het wachtwoord: `meet-kopie.py`
toont die melding daarom nooit.

In alle metingen gaven 3.44 en 4.4 dezelfde uitkomst, op de tijden na.

### 1. Tijd, grootte en of QGIS bruikbaar blijft

De grootste tabel van de klantdatabase is klein (`grondgebruik`, 36.384 rijen); een grote tabel is daarom nagemaakt in
de eigen PostGIS (`groot`: 1 miljoen vlakken van 17 punten met vijf kenmerken, 452 MB met indexen, zelfde machine).

| wat | rijen | GeoPackage | 3.44 | 4.4 |
| --- | --- | --- | --- | --- |
| `groot`, `QgsVectorFileWriterTask` | 1.000.000 | 512 MB | 12,5 s | 16,0 s |
| `groot`, `writeAsVectorFormatV3` in een `QgsTask` in Python | 1.000.000 | 512 MB | 12,6 s | 16,7 s |
| `groot`, `gdal.VectorTranslate` in een `QgsTask` in Python | 1.000.000 | 512 MB | 7,5 s | 7,5 s |
| `groot` in de QGIS-desktop, `QgsVectorFileWriterTask` | 1.000.000 | 512 MB | 13,3 s | niet gemeten |
| klantdatabase, `grondgebruik`, `QgsVectorFileWriterTask` | 36.384 | 30 MB | 4,4 s | 3,8 s |
| klantdatabase, alle 16 tabellen na elkaar in één bestand | 196.804 | 186 MB | 36 s | 35 s |

- Het GeoPackage is ongeveer zo groot als de tabel met indexen in PostgreSQL (452 MB wordt 512 MB; 30 MB blijft
  30 MB). De ruimtelijke index zit erin.
- QGIS blijft bruikbaar. Tijdens elke kopie liepen twee timers van 20 ms mee op de hoofddraad, één met een slot in C++
  en één in Python. In alle runs kwam 99,9 tot 100% van de tikken door en was het grootste gat 21 tot 34 ms, ook
  als de schrijver vanuit een taak in Python wordt aangeroepen (die houdt de GIL dus niet vast). In de desktop: 663
  van 663 tikken, grootste gat 25 ms, en de vier lagen van het open project bleven onaangeroerd (de laag is niet aan
  het project toegevoegd).
- De 36 s voor de klantdatabase is inclusief het openen van elke laag door de tunnel (ongeveer een seconde per nieuwe
  verbinding); het schrijven zelf kostte 0,05 tot 4,3 s per tabel.

### 2. Een tabel vervangen terwijl het project hem open heeft

Een GeoPackage met de tabellen `a` (5.000 rijen) en `b`, beide als laag in `QgsProject.instance()`. Daarna `a`
vervangen door 7.000 rijen met een kolom erbij, op twee manieren: de tabel overschrijven
(`CreateOrOverwriteLayer`) of een nieuw bestand ernaast schrijven en dat met `os.replace` over het oude zetten.
macOS en Linux, 3.44 en 4.4: overal hetzelfde.

| toestand van laag `a` | tabel overschrijven | heel bestand vervangen |
| --- | --- | --- |
| open, niemand leest | lukt | lukt |
| een iterator halverwege | lukt; de lopende lezer krijgt 4.864 van de 5.000 rijen en geen fout | lukt; de lopende lezer leest de oude 5.000 rijen uit |
| in bewerking, met een niet-opgeslagen wijziging | lukt; opslaan daarna lukt ook en de wijziging komt in de nieuwe tabel terecht | **het bestand is kapot** (`database disk image is malformed`), de laag wordt ongeldig |

- Na het vervangen leest de open laag de nieuwe rijen, maar `featureCount()` blijft 5.000 tot
  `dataProvider().reloadData()`, en de nieuwe kolom verschijnt pas na `setDataSource(...)` met dezelfde bron.
  Verversen moet de laag dus opnieuw laten laden, en bij een gewijzigde kolommenlijst de bron opnieuw zetten.
- De andere laag in hetzelfde bestand (`b`) merkt niets. `PRAGMA integrity_check` is `ok` in alle gevallen behalve
  het kapotte.
- Een laag in bewerking zet het bestand in WAL-modus. Het hele bestand vervangen is dan onveilig; de tabel
  overschrijven niet. Verversen per tabel past dus, en een laag in bewerking moet eerst worden opgeslagen of
  teruggedraaid voordat hij ververst wordt (anders belandt een oude wijziging in nieuwe data).
- Windows houdt een open bestand anders vast dan macOS en Linux; wat daar gebeurt is hier niet gemeten.

### 3. Filters, geometrie en kolomtypes

**Laagfilters.** Negentien filters in de vormen die `toSqlFilter` van core schrijft
(`stack/lib/styles/src/project/filter.ts`), op de PostGIS-laag en op dezelfde tabel in een GeoPackage. Alle negentien
worden aangenomen, achttien geven dezelfde rijen: `=`, `<>` met `OR ... IS NULL`, `IN`, `NOT IN`, `>=` en `<`,
`= TRUE` en `= FALSE`, `IS NULL`, een naam met een dubbel aanhalingsteken erin, en `LIKE` met `\%`, `\_` en `\\`.
Het verschil: **`LIKE` let in een GeoPackage niet op hoofdletters.** `"naam" LIKE 'ab%'` geeft in PostGIS alleen
`abc`, in het GeoPackage ook `ABC`, `Abd` en `AB groot`. Een filter uit `starts_with` kan offline dus meer rijen
tonen dan online.

**Geometrie.** Vergeleken per rij: de WKB uit de kopie tegen `ST_AsBinary` uit de database, byte voor byte.

- `bgt_wegdeel` uit de klantdatabase (kolom `geometry(Geometry, 4326)`, 12.635 `POLYGON` en 2.619 `CURVEPOLYGON`, 2.426 met
  bogen): alle 15.254 rijen byte-gelijk, met de schrijver van QGIS en met GDAL, en de 2.426 bogen zijn bogen gebleven.
- De fixture met `CURVEPOLYGON`, `MULTISURFACE`, `MULTICURVE`, `POLYGON` en `MULTIPOLYGON` in één kolom: byte-gelijk
  als de laag met een enkelvoudig type wordt gevraagd of GDAL de tabel schrijft.
- Een PostGIS-laag zonder `type=` op zo'n gemengde kolom is ongeldig zodra er vlakken en lijnen in staan. Met
  `type=` geeft QGIS de hele familie: `type=Polygon` en `type=CurvePolygon` geven allebei alle vlakken (ook
  `MULTISURFACE` en `MULTIPOLYGON`), `type=MultiCurve` de lijnen.
- **De schrijver van QGIS verandert het type als de laag een meervoudig type heeft.** Een laag met
  `type=MultiPolygon` of `type=MultiSurface` schrijft een `POLYGON` weg als `MULTIPOLYGON` (2 van de 4 rijen in de
  fixture). De vorm is dezelfde, het type niet. Met `type=Polygon` of `type=CurvePolygon` gebeurt dat niet; GDAL
  waarschuwt dan wel dat een `MULTISURFACE` in een tabel van type `CURVEPOLYGON` niet volgens de standaard is.
- GDAL (`gdal.VectorTranslate` uit PostGIS, in beide apps aanwezig) schrijft de kolom als `GEOMETRY` en laat elke rij
  zoals hij is. QGIS opent die ene tabel per soort met `|layername=<tabel>|geometrytype=<Soort>`; de sublagen die QGIS
  zelf vindt zijn per familie (`MultiCurve`, `MultiSurface`). Vraag je daarbij een meervoudig type, dan maakt QGIS bij
  het lezen van een `POLYGON` een `MULTIPOLYGON`; het bestand zelf blijft ongewijzigd.
- **Een tabel met meer dan één geometriekolom.** QGIS geeft de andere geometriekolommen (`kruinlijn`,
  `geometrie_punt`: alle tabellen van de klantdatabase hebben er minstens één) als kenmerk van het type `geometry`, en de
  schrijver weigert de hele laag: `Unsupported type for field kruinlijn`. Met die kenmerken uitgesloten
  (`SaveVectorOptions.attributes`) lukt het. Een tabel in een GeoPackage heeft één geometriekolom; de andere komen
  alleen mee als eigen tabel.

**Kolomtypes.** Wat er van elke kolom wordt, met de schrijver van QGIS en met GDAL (waarden vergeleken per rij):

| PostgreSQL | in het GeoPackage | QGIS leest | waarden |
| --- | --- | --- | --- |
| `text`, `varchar(n)` | `TEXT`, `TEXT(n)` | String | gelijk |
| `integer`, `smallint` | `MEDIUMINT` (GDAL: `SMALLINT` voor `smallint`) | Integer | gelijk |
| `bigint` | `INTEGER` | Integer64 | gelijk, ook boven 2^53 |
| `double precision`, `real` | `REAL` (GDAL: `FLOAT` voor `real`) | Real | gelijk |
| `numeric`, `numeric(10,2)` | `REAL` | Real | een getal met meer dan 15 cijfers verliest de rest (al bij het lezen uit PostGIS) |
| `boolean` | `BOOLEAN` | Boolean | gelijk |
| `date` | `DATE` | Date | gelijk |
| `timestamp`, `timestamptz` | `DATETIME` | DateTime | milliseconden, geen microseconden; `timestamptz` staat er als UTC |
| `time` | **`TEXT`** | String | `12:34:56` |
| `uuid` | **`TEXT`** | String | gelijk |
| `json`, `jsonb` | **`TEXT`** (subtype JSON) | JSON | gelijk |
| `text[]`, `integer[]` | **`TEXT`** (subtype JSON) | JSON (lijst) | gelijk; GDAL maakt van een lege lijst `NULL` |
| `bytea` | `BLOB` | Binary | gelijk |
| `interval` | QGIS: **kolom ontbreekt** (ook al in de PostGIS-laag); GDAL: `TEXT` | String | `1 day 02:03:04` |
| tweede `geometry`-kolom | komt niet mee (zie boven) | | |

In de tabellen van de klantdatabase komen voor: `text`, `timestamptz`, `double precision`, `date`, `integer`, `boolean`,
`text[]`, `jsonb` en `numeric`. Het GeoPackage krijgt een eigen sleutelkolom `fid`; de sleutel van de tabel
(`gml_id`, of een samengestelde) blijft een gewone kolom.

### 4. Een leesvraag tegenover de verversing van dezelfde tabel

Nagebootst tegen de eigen PostGIS, niet met de echte materializer: `meet-wissel.sh` doet wat `runSwap` in
`stack/apps/materializer/src/swap.ts` van core doet (nieuwe versietabel bouwen, de view omzetten met
`lock_timeout = '5s'` en hoogstens drie pogingen, de oude versie weggooien) terwijl QGIS de view leest.

- QGIS leest met een cursor in één transactie (`FETCH FORWARD 2000 FROM qgis_1`, sessie `idle in transaction`) en
  houdt zolang een `AccessShareLock` op de view en op de versietabel erachter. Dat is gezien bij een gewone
  leesvraag en bij de schrijver van QGIS tijdens een kopie.
- **Zolang die leesvraag loopt, mislukt de wissel.** Bij een leesvraag van een minuut: drie pogingen van 5,1 s,
  alle drie `canceling statement due to lock timeout`, de view wijst nog naar de oude versie. Direct nadat QGIS klaar
  is lukt de wissel in 0,1 s.
- De leesvraag zelf wordt niet afgebroken: QGIS las alle 100.000 rijen, zonder fout, uit de oude versie.
- Een nieuwe lezer die binnenkomt terwijl de wissel op het slot wacht, wacht mee: zijn `count(*)` kwam na 4,1 s terug
  in plaats van direct. Elke mislukte poging zet nieuwe lezers dus hoogstens 5 s stil.
- Een laag die alleen open staat in een project (geen leesvraag bezig) houdt niets vast: de wissel lukt in 0,1 s, de
  oude versie gaat weg, en de laag leest daarna zonder fout de nieuwe versie.
- Tijdens een echte kopie van `groot` (12,5 s in 3.44, 16 s in 4.4) mislukte poging 1 in 3.44 en lukte poging 2 na
  2,5 s; in 4.4 mislukten poging 1 en 2 en lukte poging 3 na 2,1 s. De drie pogingen overbruggen samen ongeveer 15 s:
  een kopie die korter duurt kost de verversing alleen wachttijd, een langere kost een ronde.

Wat een mislukte ronde betekent, gelezen in de code van core (niet gemeten):

- De laag faalt en de oude data blijft staan en geserveerd; de fout wordt gelogd als
  `materializer_layer_refresh_failed` (`refresh-block.ts:196-202`).
- De volgende poging kiest hetzelfde versienummer en begint met `DROP TABLE IF EXISTS` op de net gebouwde tabel
  (`swap.ts:80`, `swap.ts:141-145`): elke mislukte ronde kost een hele COPY, en tot die tijd staan twee versies
  naast elkaar.
- De volgende poging komt bij de eerstvolgende tik van de scheduler, standaard 60 s (`scheduler.ts:208`); een
  mislukte laag blijft aan de beurt, de gelukte lagen van hetzelfde blok niet (`refresh-block.ts:237-241`).

De slotsom voor punt 4: kopiëren breekt niets en de lezer merkt niets, maar **een kopie die langer duurt dan ongeveer
15 s houdt de verversing van die ene tabel op tot hij klaar is**, en de materializer bouwt in die tijd de nieuwe
versie telkens opnieuw. Voor de tabellen van de gemeten klantdatabase (hoogstens 4,3 s per tabel) blijft dat binnen de drie pogingen.

### Wat dit voor het ontwerp betekent

- Punt 1 pakt goed uit: geen waarschuwing vooraf nodig om QGIS bruikbaar te houden; `state.rows` blijft nuttig om de
  duur en de schijfruimte te noemen.
- Punt 2 pakt goed uit: verversen per tabel kan, met `reloadData()` of `setDataSource()` erna. Niet het hele bestand
  vervangen, en een laag in bewerking niet verversen.
- Punt 3: geometrie past ongewijzigd in een GeoPackage, mits de laag met een enkelvoudig type wordt geschreven of
  GDAL schrijft. Drie dingen gaan niet vanzelf goed: tweede geometriekolommen komen niet mee, `LIKE` wordt
  hoofdletterongevoelig, en `time`, `uuid`, `json`, lijsten en `interval` worden tekst.
- Punt 4 is voorgelegd aan Coen en blijft binnen het ontwerp (akkoord op 2026-12-30): een kopie die langer duurt dan
  ongeveer 15 s kost de verversing van die tabel een ronde, en dat is aanvaard.

### Niet gemeten

- Windows, voor alle vier de punten. Wat er voor het verversen nog op Windows geprobeerd moet worden, staat onder
  "Een tabel verversen in een open GeoPackage", **Niet gemeten**.
- De publieke route met TLS en de login van een lid; een tabel van meer dan een miljoen rijen over het netwerk.
- De echte materializer: punt 4 is een nabootsing van de wissel, en wat er na een mislukte ronde gebeurt is uit de
  code gelezen. Upsert-lagen (zonder view-wissel) en de DDL van de catalogus-sync (`catalogus/sync.ts`, zelfde 5 s)
  zijn niet nagebootst.
- QGIS 4.0.2, en de desktop van 4.x (de desktopmeting is alleen in 3.44.8 gedaan).
- Hoe core een kolom met gemengde geometrie nu in het `.qgz` zet (welk `type=` per laag); dat bepaalt of de
  schrijver van QGIS het type verandert.

## Een tabel verversen in een open GeoPackage (2027-01-01, motomoio/core#4840)

De meting vóór de bouw van het verversen van een offline map (epic motomoio/core#4296). Geen plugincode: alleen wat
QGIS en GDAL doen als één tabel van een GeoPackage wordt vervangen terwijl het project hem open heeft. Er is geen
database bij nodig: de "bron" is een tweede GeoPackage in de werkmap.

```sh
# macOS, zonder venster, met de Python van de app (QGIS 3.44.8 met GDAL 3.12.0, QGIS 4.4.0 met GDAL 3.13.3)
QT_QPA_PLATFORM=offscreen /Applications/<app>/Contents/MacOS/python scripts/meting/meet-verversen.py /tmp/meting
# Linux (QGIS 3.44.16 en 4.4.0, beide met GDAL 3.12.2)
docker run --rm -e QT_QPA_PLATFORM=offscreen -v "$PWD/scripts/meting:/w:ro" qgis/qgis:3.44.16 python3 /w/meet-verversen.py /tmp/m
docker run --rm -e QT_QPA_PLATFORM=offscreen -v "$PWD/scripts/meting:/w:ro" qgis/qgis:4.4.0 python3 /w/meet-verversen.py /tmp/m
# één punt: meet-verversen.py <werkmap> 3
```

Per geval een vers GeoPackage zoals de kopietaak het maakt: `a` (5.000 rijen, vlakken en punten in één kolom van het
type `GEOMETRY`, ruimtelijke index), `b`, `t` (zonder geometrie) en `motomo_kopie`. Het staat open in
`QgsProject.instance()`, in een groep: een laag op `a` met `|geometrytype=Polygon|subset="id" % 2 = 0`, een eigen
symbool en alleen-lezen; een tweede laag op `a` met `|geometrytype=Point` en een ander filter; lagen op `b`, `t` en
`motomo_kopie` ("Gekopieerde tabellen"). De nieuwe inhoud heeft 7.000 rijen, de kolom `weg` eraf, `extra` erbij en
`soort` van getal naar tekst. Ze komt met `gdal.VectorTranslate` als `a__motomo_nieuw` in hetzelfde bestand en wordt
dan met een tweede GDAL-verbinding gewisseld, op twee manieren:

- **hernoemen**: `StartTransaction()`, `DROP TABLE "a"`, `ALTER TABLE "a__motomo_nieuw" RENAME TO "a"`, `UPDATE
  motomo_kopie`, `CommitTransaction()`;
- **vullen**: in één transactie de kolommen bijwerken (`ALTER TABLE ... DROP COLUMN` en `ADD COLUMN`), `DELETE FROM
  "a"`, `INSERT INTO "a" ... SELECT ... FROM "a__motomo_nieuw"`, de uitsnede in `gpkg_contents` overnemen, `DROP TABLE
  "a__motomo_nieuw"` en de `UPDATE`. Ook gemeten met nieuwe inhoud die dezelfde kolommen heeft.

**De vier runs (macOS 3.44.8 en 4.4.0, Linux 3.44.16 en 4.4.0) gaven in alle 43 gevallen dezelfde uitkomst**, op de
tijden, een paar pagina's bestandsgrootte en het aantal beeldpunten van het standaardsymbool na. In de tabellen
staan daarom alleen de tijden van macOS per versie naast elkaar; Linux zat er steeds vlakbij.
**In de draaiende QGIS-desktop (met een kaartvenster) is het meetscript voor punt 2, 3 en 4 niet gedraaid.** Wel is
de plugin daar geprobeerd (macOS, 3.44.8, een kopie van vier tabellen, de grootste 93.128 vlakken, alle lagen zichtbaar):
tijdens het verversen van drie tabellen is de kaart 25 keer in- en uitgezoomd. Geen laag werd ongeldig, elke laag
telde na afloop het aantal rijen van de bron, het logboek bleef leeg op de slotmelding na en de hoofdthread haperde
nooit langer dan 0,04 s. Een laag die tijdens het verversen in bewerking ging, hield haar tabel tegen; de al ververste
lagen telden daarna het goede aantal (in een test in docker telden ze 0; de oorzaak staat onder "Telling op 0 en een
taak die nooit start").
**Windows was niet beschikbaar en is niet gemeten.**

### 1. Commit, rollback en een afgebroken kopie

Gelezen met `sqlite3`, buiten QGIS en GDAL om, terwijl het project het bestand open heeft.

| geval | hernoemen | vullen | 3.44 | 4.4 |
| --- | --- | --- | --- | --- |
| commit | 7.000 rijen, nieuwe kolommen, nieuwe rij in `motomo_kopie` | hetzelfde | 0,01 s / 0,04 s | 0,01 s / 0,05 s |
| rollback | 5.000 rijen, oude kolommen, oude rij in `motomo_kopie`; de aanbouwtabel staat er nog (7.000 rijen) | hetzelfde | 0,01 s / 0,04 s | 0,01 s / 0,05 s |
| aanbouwtabel weggooien na de rollback (`DROP TABLE`) | lukt, niets blijft achter | hetzelfde | | |
| `VectorTranslate` afgebroken op de helft (callback geeft 0), ook met `-gt 1000` | er is geen aanbouwtabel; `a` is onaangeroerd | n.v.t. | | |

(De tijden zijn hernoemen / vullen.)

- Na de commit klopt alles, bij beide wisselwijzen: `gpkg_contents` noemt `a` één keer met de nieuwe uitsnede,
  `gpkg_geometry_columns` één keer (`geometrie`, `GEOMETRY`, 28992), `gpkg_ogr_contents` zegt 7.000,
  `gpkg_extensions` noemt `gpkg_rtree_index` één keer, `rtree_a_geometrie` heeft 7.000 rijen en zijn zeven triggers
  en de twee tellertriggers heten naar `a`. Niets in `sqlite_master` of de `gpkg_`-tabellen noemt nog
  `a__motomo_nieuw`. `PRAGMA integrity_check` is `ok` in elk geval van deze meting.
- GDAL doet het bijwerken van de `gpkg_`-tabellen en de rtree zelf: `ExecuteSQL` herkent `DROP TABLE` en `ALTER TABLE
  ... RENAME TO`. Bij vullen moet de uitsnede in `gpkg_contents` met de hand mee.
- Een afgebroken `VectorTranslate` laat niets achter, ook niet als hij per 1.000 rijen vastlegt: de tabel zelf wordt
  teruggedraaid. Opruimen moet dus tegen een aanbouwtabel kunnen die er niet is (`DROP TABLE` geeft dan een fout).
  Met `gdal.UseExceptions()` komt er bij het afbreken een `RuntimeError` met een tekst over een trigger; die tekst
  zegt niets over de oorzaak.

### 2. De open laag na de wissel

De wissel zelf maakt het project niet vuil, en geen van de drie herlaadwijzen doet dat (`isDirty()` blijft `False`).
Hernoemen en vullen geven dezelfde tabel. **3.44 en 4.4 gaven, op macOS en op Linux, in elke cel dezelfde waarde**;
de duur verschilt en staat er per versie. Ook de bestandsgrootte (een paar pagina's) en het absolute aantal beeldpunten
van het standaardsymbool verschillen per versie.

| de laag op `a` (verwacht: 2.800 rijen, 440 in het nieuwe deel) | zonder herladen | `dataProvider().reloadData()` | `reload()` | `setDataSource(...)` met dezelfde bron |
| --- | --- | --- | --- | --- |
| `featureCount()` | 2.000 (oud) | 2.800 | 2.800 | 2.800 |
| rijen lezen met kenmerken | **0**, GDAL: `no such column: m.weg` | 2.800 | 2.800 | 2.800 |
| kolommen | oud | **oud** (`weg`, `soort` als getal) | nieuw | nieuw |
| ruimtelijke vraag op het nieuwe deel | 0 | 440 | 440 | 440 |
| `extent()` | oud | nieuw | nieuw | **oud** |
| een nieuwe tekening (zonder venster) | nieuwe inhoud | nieuwe inhoud | nieuwe inhoud | nieuwe inhoud |
| id, naam, filter, symbool, alleen-lezen, groep, plek, soort | | gelijk | gelijk | gelijk |
| duur voor drie lagen, 3.44 / 4.4 | | 3 ms / 3 ms | 3 ms / 4 ms | 8 ms / 8 ms |

- Alleen `reload()` zet aantal, kolommen en uitsnede alle drie goed. `reloadData()` houdt de oude kolommenlijst,
  `setDataSource` de oude uitsnede.
- **Zonder herladen is de laag stuk zodra de kolommen veranderd zijn**: hij tekent nog wel (de tekening vraagt geen
  kenmerken), maar elke leesvraag met kenmerken geeft nul rijen. In deze runs zonder venster schreef GDAL de fout
  alleen naar stderr; het logboek van QGIS bleef leeg. Herladen hoort dus direct op de wissel te volgen. Bij dezelfde kolommen leest de laag
  zonder herladen de nieuwe rijen, met het oude aantal in `featureCount()`.
- De tweede laag op `a` (punten, ander filter) gedraagt zich precies zo: 100 wordt 300 na `reload()`. Elke laag op de
  tabel moet dus herladen worden, niet alleen de eerste.
- De laag "Gekopieerde tabellen" toont de nieuwe rij van `motomo_kopie` al zonder herladen. De laag op `b` merkt niets.
- De tekening is hier een verse tekenopdracht zonder venster (`QgsMapRendererSequentialJob`): 1,4 keer zoveel
  gekleurde beeldpunten als ervoor, ook in het deel waar alleen nieuwe rijen liggen.

### 3. Een lezer tijdens de wissel

| geval | hernoemen | vullen | wissel 3.44 | wissel 4.4 |
| --- | --- | --- | --- | --- |
| een iterator van QGIS halverwege (100 van de 2.000 gelezen) | wissel lukt; de lezer krijgt nog 4 rijen en stopt, GDAL: `database disk image is malformed` | wissel lukt; de lezer krijgt nog 1.326 rijen, **oude en nieuwe door elkaar**, geen fout (1.368 bij dezelfde kolommen) | 0,01 s / 0,04 s | 0,01 s / 0,04 s |
| dezelfde iterator terwijl een andere laag in bewerking is (bestand in WAL) | wissel lukt; de lezer leest alle 1.900 oude rijen uit | hetzelfde | 0,01 s / 0,05 s | 0,01 s / 0,04 s |
| een andere verbinding houdt een leesslot (GDAL halverwege de tabel, of `sqlite3` met een open transactie) | **mislukt** in `CommitTransaction` (`database is locked`) | **mislukt**, op dezelfde plek | 5,3 s / 48 tot 54 s | 5,4 s / 48 tot 54 s |
| de wissel opnieuw nadat het slot weg is | lukt | lukt | 0,01 s / 0,05 s | 0,01 s / 0,05 s |
| de aanbouwtabel schrijven onder zo'n leesslot | mislukt; er is geen aanbouwtabel | n.v.t. | 10,7 s | 10,7 s |

- Een lezer van QGIS houdt de wissel niet tegen (0,01 s), een lezer van GDAL of `sqlite3` wel: QGIS leest een
  GeoPackage dat niet in WAL staat kennelijk zonder leesslot. De keerzijde is dat zo'n lezer halverwege afbreekt. Het
  bestand is heel, er kwam in deze runs zonder venster geen melding in het logboek van QGIS (alleen op stderr), en na
  `reload()` leest de laag alle 2.800 rijen.
- **Vullen houdt de lopende lezer niet heel**: hij krijgt zonder fout een mengsel van oude en nieuwe rijen, ook als
  de kolommen gelijk blijven. Dat is slechter dan afbreken.
- Na een mislukte commit is het bestand onveranderd (5.000 rijen, oude rij in `motomo_kopie`, de aanbouwtabel staat
  er nog) en `RollbackTransaction()` geeft zelf een fout (`Transaction not established`): de verbinding sluiten is
  genoeg. De houder van het slot las zijn 4.900 rijen gewoon uit.
- GDAL wacht zelf ongeveer 5 s op een bezet bestand. Bij hernoemen is dat één keer wachten; bij vullen duurt het
  mislukken bijna een minuut (waarom zo veel langer is niet uitgezocht).

### 4. Een laag in bewerking met een niet-opgeslagen wijziging

Zodra een laag in bewerking gaat, staat het bestand in WAL (`journal_mode` `wal`). De laag op `a` is hier niet
alleen-lezen; de wijziging zet `soort` van één rij op 9, een waarde die in de oude en de nieuwe inhoud niet voorkomt.
3.44 en 4.4 gaven, op macOS en op Linux, in elke cel dezelfde uitkomst.

| bewerking op | wissel | opslaan daarna | gevolg |
| --- | --- | --- | --- |
| `a`, de tabel die gewisseld wordt | lukt (0,01 s in 3.44 en 4.4) | lukt, zonder waarschuwing | **de oude wijziging staat in de nieuwe inhoud**: de rij met dezelfde `fid` heeft 9 in `soort` |
| `b`, een andere tabel in hetzelfde bestand | lukt (0,01 s in 3.44 en 4.4) | lukt | de wijziging staat in `b`; `a` heeft na `reload()` 2.800 rijen |

Hernoemen en vullen doen hier hetzelfde, ook vullen met dezelfde kolommen. Er kwam in geen van beide gevallen een melding in het logboek. (In de hele
meting kwam er één melding in het logboek van QGIS, alleen in 4.4.0 op macOS bij de eerste tekening: `SpatiaLite: no
such table: tbl_srs`. Die gaat over de eigen CRS-database van QGIS, niet over het GeoPackage.)

### 5. Een tabel zonder geometrie

`t` (50 rijen) vervangen door 80 rijen met andere kolommen. 3.44 en 4.4 gaven, op macOS en op Linux, dezelfde
uitkomst: de wissel lukt met beide
wisselwijzen, `gpkg_contents` houdt `t` als `attributes`, er is geen rtree. De laag gedraagt zich als in punt 2:
zonder herladen nul rijen, na `reloadData()` 80 rijen met de oude kolommen, na `reload()` 80 rijen met de nieuwe.

### 6. `ExecuteSQL` tegenover `DeleteLayer` en `OGRLayer.Rename`

| | GDAL 3.12.0 (3.44.8) | GDAL 3.12.2 (3.44.16 en 4.4.0, Linux) | GDAL 3.13.3 (4.4.0, macOS) |
| --- | --- | --- | --- |
| `ExecuteSQL` met `DROP TABLE` en `ALTER TABLE ... RENAME TO`, commit en rollback | werkt | werkt | werkt |
| `DeleteLayer` en `Rename` binnen `StartTransaction()`, commit en rollback | werkt | werkt | werkt |

De uitkomst in het bestand is dezelfde als in punt 1, ook na een rollback. `ODsCTransactions`, `ODsCDeleteLayer` en
`OLCRename` zijn in alle drie de versies waar.

### 7. De bestandsgrootte na drie verversingen

Het bestand begint op 1,2 MB (5.000 rijen); elke ronde schrijft 7.000 rijen als aanbouw en wisselt.

| na ronde | hernoemen, 3.44 | hernoemen, 4.4 | vullen, 3.44 | vullen, 4.4 |
| --- | --- | --- | --- | --- |
| 1 | 2,65 MB | 2,66 MB | 3,06 MB | 3,06 MB |
| 2 | 3,08 MB | 3,09 MB | 3,06 MB | 3,06 MB |
| 3 | 3,08 MB | 3,09 MB | 3,06 MB | 3,06 MB |

Het bestand krimpt niet en groeit in deze drie rondes van gelijke grootte na de tweede ook niet meer. Vrije pagina's
na de wissel, in 3.44 op macOS (4.4 en Linux: één of twee pagina's meer): bij hernoemen 256 van 648 na ronde 1 en
361 van 753 na ronde 2 en 3; bij vullen 360 van 747 na elke ronde. De volgende aanbouw gebruikt die ruimte. Rondes
van oplopende grootte zijn niet gemeten.

### Wat dit voor de bouw betekent

- **(a) wisselwijze: `hernoemen`.** Beide wisselwijzen zijn atomair in 3.44 en 4.4 (punt 1), het terugvalpad
  `bestand` is dus niet nodig en niet gemeten. Vullen laat de lopende lezer niet heel (punt 3: een mengsel zonder
  fout), is trager, moet de uitsnede zelf bijwerken en wacht bijna een minuut op een bezet bestand.
- **(b) herlaadwijze: `reload()`**, op elke laag op de tabel, direct na de wissel. `reloadData()` laat de oude
  kolommen staan, `setDataSource` de oude uitsnede (punt 2). Tot het herladen geeft een laag met gewijzigde kolommen
  geen rijen.
- **(c) pogingen: 1.** GDAL wacht zelf al ongeveer 5 s op een bezet bestand, en QGIS houdt zelf geen leesslot vast
  (punt 3). Mislukt de commit, dan is het bestand onveranderd: de verbinding sluiten (niet nog eens
  `RollbackTransaction()`), de aanbouwtabel weggooien en de tabel als mislukt melden. Ook het schrijven van de
  aanbouwtabel kan op een bezet bestand mislukken (na ongeveer 10 s) en laat dan niets achter.
- **(d) API: `ExecuteSQL`.** Beide werken in GDAL 3.12.0, 3.12.2 en 3.13.3 (punt 6); `ExecuteSQL` is ook nodig voor de
  `UPDATE` op `motomo_kopie`, dus de hele wissel blijft bij één aanroep.
- **(e) in bewerking:** een tabel waar een laag op in bewerking is, wordt niet gewisseld. De wissel zou lukken, maar
  opslaan daarna zet de oude wijziging zonder waarschuwing in de nieuwe inhoud (punt 4). Een laag in bewerking op een
  **andere** tabel van hetzelfde bestand houdt niets tegen: de wissel lukt, het opslaan van die laag ook.

Verder, voor de taken die de wissel en het opruimen bouwen:

- Opruimen van aanbouwtabellen moet eerst kijken of de tabel er is: na een afgebroken kopie is hij er niet (punt 1).
- Wat een tekening doet die loopt op het moment van de wissel is **nog niet gemeten** (punt 3 meet een iterator,
  geen tekenopdracht); dat hoort bij de meting in de desktop. Of de laag na `reload()` opnieuw getekend moet worden,
  volgt daaruit.
- Geen `VACUUM` nodig in wat gemeten is: bij drie verversingen van gelijke grootte groeit het bestand na de tweede
  niet meer (punt 7).

### Niet gemeten

- **Windows**, voor alle zeven de punten. Windows houdt een open bestand anders vast dan macOS en Linux, en QGIS
  leest daar mogelijk niet zonder slot. Vóór de uitgave moet op Windows met de Python van QGIS
  `scripts/meting/meet-verversen.py` gedraaid worden, en daarin vooral: lukt de wissel terwijl het project de laag
  open heeft (punt 1 en 2), wat doet een iterator halverwege (punt 3: houdt hij de wissel tegen, en hoe lang),
  een laag in bewerking op een andere tabel (punt 4, het bestand staat dan in WAL met een `-shm`-bestand), en of de
  vrije ruimte wordt hergebruikt (punt 7). Houdt een open laag de wissel daar tegen, dan gelden (a) en (c) op
  Windows niet zonder meer.
- Het terugvalpad `bestand` (kopie als `.gpkg.part` en `os.replace`): niet nodig, want beide wisselwijzen werken.
- Een grote tabel: de wissel is gemeten met 7.000 rijen. Hernoemen verplaatst geen rijen; hoe lang vullen duurt bij
  een miljoen rijen is niet gemeten.
- Een tweede QGIS die hetzelfde bestand open heeft, en een netwerkschijf.
- Herladen terwijl de taak al aan de volgende tabel schrijft. Bij de bouw meldde QGIS één keer (docker, 4.4.0, in een
  test) dat het GeoPackage niet te openen was: "gpkg_contents is missing", terwijl de taak de volgende tabel schreef.
  Een laag die op dat moment herlaadt kan zo ongeldig worden. De oorzaak is niet bewezen. De taak wacht daarom na elke
  wissel tot de lagen herladen zijn; sindsdien is de melding niet meer gezien.
- QGIS 4.0.2.

## Telling op 0 en een taak die nooit start (2027-01-02, motomoio/core#4904)

Twee dingen die bij de bouw van het verversen zijn gezien en toen niet verklaard. Beide komen uit QGIS zelf; de
plugin maakt de kans erop groter. Gemeten op Linux (docker, QGIS 3.44.16 en 4.4.0, GDAL 3.12.2); punt 1 ook in
QGIS-desktop op macOS (3.44.8, GDAL 3.12.0), met dezelfde uitkomst.

### 1. Een laag telt 0 rijen nadat een andere laag in bewerking ging

```sh
docker run --rm -e QT_QPA_PLATFORM=offscreen -v "$PWD/scripts/meting:/w:ro" qgis/qgis:3.44.16 python3 /w/meet-telling.py
docker run --rm -e QT_QPA_PLATFORM=offscreen -v "$PWD/scripts/meting:/w:ro" qgis/qgis:4.4.0 python3 /w/meet-telling.py
```

**Oorzaak.** QGIS opent een GeoPackage om te lezen zonder vergrendeling (`CPL_DEBUG=ON`: "open in nolock mode"). Gaat
een laag in dat bestand in bewerking, dan zet QGIS het bestand in WAL. Een verbinding die zonder vergrendeling open
stond kan daarna niet meer lezen: GDAL meldt `unable to open database file`. Alleen GDAL, zonder QGIS:

| geopend met | na de overgang naar WAL, dezelfde verbinding | een nieuwe verbinding |
|---|---|---|
| `NOLOCK=NO` | leest alle rijen | leest alle rijen |
| `NOLOCK=YES` | **`unable to open database file`** | leest alle rijen |

De rijen van een laag leest QGIS met een andere verbinding; die blijven komen. Het aantal rijen en de uitsnede rekent
QGIS uit met de vastgelopen verbinding, en een fout daarbij wordt een antwoord: 0 rijen bij een laag met
`|geometrytype=` (QGIS telt dan rij voor rij), -1 bij een laag met alleen een filter, een lege uitsnede bij beide. Een
laag op de hele tabel heeft er geen last van: die leest het aantal uit `gpkg_ogr_contents`. Wat al was uitgerekend
blijft goed; het gaat om wat ná de overgang wordt uitgerekend. Een laag zes rijen, waarvan vier punten:

| laag op `a` | volgorde | `featureCount()` | rijen gelezen | uitsnede |
|---|---|---|---|---|
| `geometrytype=Point` | `reload()`, niet geteld, laag op `b` in bewerking | **0** | 4 | goed |
| `geometrytype=Point` | `reload()`, geteld, laag op `b` in bewerking | 4 | 4 | goed |
| `geometrytype=Point` | laag op `b` in bewerking en terug, dan `reload()` | **0** | 4 | **leeg** |
| alleen een filter | `reload()`, niet geteld, laag op `b` in bewerking | **-1** | 6 | **leeg** |
| alleen een filter | `reload()`, geteld, laag op `b` in bewerking | 6 | 6 | goed |
| alleen een filter | laag op `b` in bewerking en terug, dan `reload()` | **-1** | 6 | **leeg** |
| hele tabel | alle drie | 6 | 6 | goed |

Het vervangen van de tabel speelt geen rol: de tabel hierboven is zonder vervangen gemeten. `reload()` doet het:
die gooit het aantal en de uitsnede weg, en de verbinding blijft dezelfde.

**Wat de plugin ermee te maken heeft.** Na elke vervangen tabel roept de plugin `reload()` aan op de lagen erop
(`motomo/core/offline_lezen.py`, `herlaad`). Twee wegen leiden dan naar een verkeerd aantal:

- een laag gaat in bewerking nadat een tabel ververst is en voordat QGIS de lagen erop opnieuw heeft geteld (rij 1 en
  4). In `tests/qgis/test_offline_ververs_taak.py`, `test_laag_in_bewerking_tijdens_het_verversen` gebeurt precies
  dat. Met `laag.featureCount()` en `laag.extent()` direct na `reload()` in `herlaad` telde die test weer goed (als
  proef gedraaid, niet ingebouwd);
- in dezelfde sessie van QGIS is eerder een laag in het bestand in bewerking gezet en weer uitgezet, en daarna wordt
  ververst (rij 3 en 6). Tellen direct na `reload()` helpt hier niet: de verbinding is dan al vastgelopen.

In QGIS-desktop bleef de telling bij de proef van stap 4 goed omdat de lagen daar geteld waren voordat de laag in
bewerking ging. De drie rijen met `geometrytype=Point` zijn ook in de Python-console van die desktop gemeten, met
dezelfde uitkomst.

**Herstel.** Zolang de laag die in bewerking was bestaat, herstelt niets wat geprobeerd is de laag: `reload()`,
`dataProvider().reloadData()`, `setDataSource()` met dezelfde bron, en de provider in en uit de bewerkstand zetten
gaven alle vier weer 0. Is die andere laag weg, dan telt de laag na elk van de vier weer 4. Het project opnieuw
openen is dus de weg terug.

**Niet gemeten.** Wat een gebruiker ervan ziet in de attributentabel, bij "Toon aantal objecten" en bij "Zoom naar
laag". Waarom de volgorde "in bewerking, wijziging opslaan, dan `reload()`" in een losse proef wel goed telde. Of de
melding "gpkg_contents is missing" uit de meting van stap 4 (onder "Niet gemeten") dezelfde oorzaak heeft: een
verbinding zonder vergrendeling geeft na de overgang naar WAL ook die tekst als ze de tabellenlijst nog moest lezen.
Windows.

### 2. Een taak die in de wachtrij blijft staan

In CI viel `tests/qgis/test_offline_ververs_ui.py::test_kapot_filter_van_een_laag[False]` één keer om (QGIS 4.4.0):
na de klik op "Ververs verouderde lagen" kwam de taak niet. Het is geen traagheid. In het image `qgis/qgis:4.4.0`,
op twee kernen, is dat testbestand herhaald: in 17 van ongeveer 860 runs (60 tests per run) viel er één test om,
telkens een andere, en de taak kwam dan ook na twee minuten niet. Gewoonlijk start ze binnen 0,1 s (2.430 keer
gemeten, ook in de hele testreeks op één kern).

**Wat er dan te zien is.** De taak `motomo: leesrechten nagaan` (één keer `motomo: projecten laden`) staat in de
taakbeheerder van QGIS met de status `Queued`, de draadpool van de taakbeheerder heeft geen enkele draad aan het
werk, en een proefrunnable die op dat moment aan dezelfde pool wordt gegeven loopt meteen. De taak staat dus niet meer
in de rij van de pool.

**Oorzaak.** `QgsTaskManager` bewaart per taak een pointer naar de runnable die hij aan de pool gaf
(`TaskInfo::runnable`). De pool gooit die runnable weg zodra hij gelopen heeft; de pointer blijft staan. Bij elke
statuswijziging van de taak en bij het opruimen roept de taakbeheerder `QThreadPool::tryTake` aan met die pointer
(`taskStatusChanged`, `cleanupAndDeleteTask` in `src/core/qgstaskmanager.cpp`; gelezen in `release-3_44`,
`release-4_0` en `master`, op dit punt gelijk). Voegt de afronding van taak A (`on_finished`) taak B toe, dan krijgt
de runnable van B soms het geheugenadres dat net van A is vrijgekomen. Ruimt de taakbeheerder daarna A op, dan haalt
`tryTake` met het oude adres de runnable van B uit de rij, als geen draad hem intussen had opgepakt. B wordt nooit
opnieuw aangeboden.

Vastgelegd met `scripts/meting/taak-uit-de-rij.c`, dat `QThreadPool::start` en `tryTake` onthoudt. In 124 runs
bleef twee keer een taak hangen, en beide keren waren dit de laatste twee aanroepen:

```
start   0x39c09f0                       +297.658 ms    (de runnable van de nieuwe taak, op het adres van de vorige)
tryTake 0x39c09f0 UIT DE RIJ GEHAALD    +297.686 ms
```

**Wat de plugin ermee te maken heeft.** De plugin start op veel plekken een taak vanuit de afronding van de vorige
(`TaakBeheer.start` in `motomo/ui/taken.py`): projecten laden, vergelijken, en bij het verversen
`verversen voorbereiden`, dan `leesrechten nagaan`, dan de taak zelf. Blijft er een hangen, dan komt zijn afronding
nooit. Bij het verversen blijft het paneel dan op "voorbereiden" staan, zonder knop om te stoppen.

**Geprobeerd.** Het toevoegen uitstellen tot na de afronding (`QTimer.singleShot(0, …)` rond `addTask`), naast
elkaar gedraaid met de gewone code: met uitstellen bleef in 135 runs één keer een taak hangen, zonder ook één keer
in 135. Uitstellen sluit het dus niet uit, en dat het helpt is niet aangetoond. Een kale keten van twee taken
zonder de plugin gaf het in 50.000 rondes per versie niet.

**Opgelost in 0.3.3 (motomoio/core#4910).** `tryTake` loopt alleen op de hoofdthread, en een taak die een draad al
heeft opgepakt staat niet meer in de rij. `voeg_toe` in `motomo/ui/taken.py` geeft de taak daarom aan de
taakbeheerder en blijft op de hoofdthread, zonder events te verwerken, tot de taak niet meer `Queued` is (hooguit
0,05 s; gemeten over 1.000 taken per versie in docker: mediaan 0,5 ms, langste 7 ms). Daarmee: 424 runs van hetzelfde testbestand in `qgis/qgis:4.4.0`,
geen enkele taak bleef hangen. Is er geen draad vrij, dan blijft de taak in de rij en kan het nog steeds; dat is niet
gemeten.

**Niet gemeten.** Hoe vaak het in QGIS-desktop gebeurt, en of het op QGIS 3.44.16 even vaak gebeurt (24 runs, geen
enkele keer; de code van QGIS is op dit punt gelijk). macOS en Windows. De ene keer dat het met uitstellen toch
gebeurde, is niet met het meetlaagje vastgelegd: langs welke weg de taak daar uit de rij ging, is niet bekend.
