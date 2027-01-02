# Wijzigingen

Het formaat volgt [Keep a Changelog](https://keepachangelog.com/nl/1.1.0/); versies volgen [SemVer](https://semver.org/lang/nl/).

## 0.3.3

- Opgelost: soms begon een stap van de plugin nooit. Mijn projecten bleef dan laden, of het verversen van een offline
  map bleef op "voorbereiden" staan zonder knop om te stoppen, tot je het project opnieuw opende of QGIS herstartte.
  De oorzaak zit in de taakbeheerder van QGIS, die een taak in zeldzame gevallen uit zijn wachtrij haalt voordat hij
  begonnen is. De plugin wacht nu tot elke taak is begonnen voordat hij verdergaat.

## 0.3.2

- Nieuwe knop "Ververs verouderde lagen" bij een offline map in Mijn projecten: haalt de stand van nu op voor de lagen
  die "verouderd" tonen. Je hebt er een sessie en verbinding voor nodig. Met de rechtermuisknop op een laag ververs je
  alleen die laag ("Ververs deze laag"). Dat kan ook als hij niet verouderd is. De knop neemt alleen lagen die
  "verouderd" tonen; een laag die "onbekend" of "momentopname van …" toont, ververs je per laag met de rechtermuisknop.
- De stijl, het filter en de plek van een laag in je project blijven zoals ze zijn. Lagen die dezelfde tabel tonen,
  worden samen ververst.
- Bij een fout of na annuleren houdt een laag die nog niet klaar was zijn oude inhoud en datum. Afbreken gaat per tabel:
  wat al ververst was, blijft ververst.
- Sluit je het paneel van motomo, log je uit of open je een ander QGIS-project, dan stopt het verversen; wat al ververst
  was, blijft ververst.
- Is een laag in bewerking, dan wordt zijn tabel overgeslagen, ook voor de andere lagen op die tabel. Dat geldt ook als je
  de laag in bewerking zet terwijl het verversen loopt en zijn tabel nog niet ververst is. Sla eerst op of draai je
  wijzigingen terug.
- Werkt het filter van een laag niet meer op de nieuwe inhoud, bijvoorbeeld omdat een kolom weg is, dan wordt die tabel
  niet ververst: alle lagen erop houden hun oude inhoud, ook een laag zonder filter. Dat geldt ook als het filter op een
  laag staat die je zelf hebt toegevoegd. De slotmelding noemt welke laag het is.
- Blijkt bij het verversen dat een tabel er in de database niet meer is of dat je hem niet meer mag lezen, dan wordt die
  tabel niet ververst; de slotmelding noemt de reden. Een laag die al "bron niet meer beschikbaar" toont, kun je niet
  verversen.
- Lagen die niet meer zo in het motomo-project staan, worden niet ververst; ze tonen wel nieuwe inhoud als een andere
  laag dezelfde tabel ververst. De slotmelding noemt ze. De knop noemt ook lagen uit het motomo-project die niet in je
  kopie zitten; maak een nieuwe offline map om die mee te nemen.
- Het GeoPackage wordt door verversen niet kleiner, en groeit tijdens het verversen. Wil je een klein bestand, maak dan
  een nieuwe offline map.

## 0.3.1

- Nieuwe knop "Maak offline map…" in Mijn projecten: maakt een map met een kopie van het geopende QGIS-project en een
  GeoPackage met de data van de lagen van motomo, om zonder verbinding mee te werken. Vooraf zie je welke lagen mee
  gaan, welke niet mee kunnen en welke een verbinding nodig houden, en kies je waar de map komt. Je ziet de voortgang
  per tabel en kunt annuleren; er blijft dan geen map achter. Je geopende project blijft zoals het is.
- Van elke laag gaat alle data mee die je mag zien, ook wat een filter verbergt. Het filter zelf blijft op de laag staan.
- De kopie is alleen-lezen: de lagen van motomo in het offline project kun je bekijken en bevragen, niet bewerken.
- Open je een offline map, dan zie je in Mijn projecten per laag wanneer hij is gekopieerd en, als je bent ingelogd, of
  de bron nieuwer is. Lagen toevoegen en herstellen staat in een offline project uit; dat doe je in het online project.
- Een offline map verversen kan nog niet; dat komt in een latere versie. Maak tot dan een nieuwe map.
- Lagen uit een andere database dan die van je login gaan niet mee; het overzicht en de slotmelding noemen ze.
- Lagen met een filter dat offline niet werkt gaan niet mee; de slotmelding noemt ze.
- Lagen die je toevoegt terwijl de kopie loopt gaan niet mee; de slotmelding noemt ze.
- Het kaartbeeld van het offline project kan anders zijn dan dat van je geopende project.

## 0.2.0

- Zet op geeft een laag de eigen standaardstijl uit de database als die er is; de stijl van motomo blijft als tweede
  stijl op de laag staan.
- Nieuw tabblad Stijlen: per laag de stijlen van motomo, van jou en van collega's uit de database, met welke de
  standaard is. Toepassen zet de gekozen stijl op de laag in je project.
- Tabblad Stijlen: sla de stijl van een laag op als eigen stijl in de database, kies welke eigen stijl de standaard is,
  zet de standaard uit of verwijder een eigen stijl. Stijlen van motomo en van collega's kun je toepassen maar niet
  wijzigen.

## 0.1.12

- "Gebied aanpassen…": bij het opslaan stuurt de plugin nu mee welke stand van het project je zag en van welke
  entiteiten je het verlies van data bevestigde. motomo toetst dat op het moment van schrijven. Wijzigt een collega
  het project in de seconden tussen de laatste controle van de plugin en het opslaan, of verdwijnt er daardoor meer
  dan je bevestigde, dan slaat motomo niets op: je ziet het project zoals het nu is, of je bekijkt de gevolgen
  opnieuw. Voorheen schreef de plugin in dat korte venster over de wijziging van de collega heen.
- "Nieuw project…": met "Gebieden uit de lijst van motomo" zonder gekozen gebied staat "Aanmaken" nu aan en zegt een
  klik "Kies eerst een gebied uit de lijst: zoek op naam en vink het aan.", net als bij een laag zonder selectie. De
  knop stond uit, zonder melding.
- Een melding over het gebied ("Selecteer eerst een of meer vlakken in …") verdwijnt zodra de selectie, het
  kaartbeeld of de gebiedskeuze verandert. Hij bleef staan tot de volgende klik op "Aanmaken".
- Gebieden zoeken: bij een zoekterm van twee tekens of meer staat er meteen "Zoeken…", ook na het kiezen van een
  andere soort. Tijdens de korte pauze na het typen stond er nog "Typ minstens 2 tekens om te zoeken." of de telling
  van de vorige zoekopdracht.
- Haal je de laag weg die bij "De geselecteerde vlakken van een laag" gekozen staat, dan toont de keuzelijst een lege
  regel tot je zelf een laag kiest. De lijst toonde al de volgende laag, die je nog eens moest aanklikken. Dit geldt
  ook in "Gebied aanpassen…".

## 0.1.11

- De bevestiging vóór loskoppelen en vóór een gebied opslaan waarbij data verdwijnt, verschijnt nu met de focus op
  "Annuleren". Op macOS stond de focus op de knop die de actie uitvoert: spatie bevestigde dan, en bij loskoppelen
  (sinds 0.1.7) bevestigden ook Return en Enter. Enter kiest nu in beide bevestigingen altijd "Annuleren"; wie met
  het toetsenbord wil bevestigen, gaat zelf naar de knop en drukt op spatie.

## 0.1.10

- "Gebied aanpassen…" in Mijn projecten, bij een project dat je mag wijzigen: de plugin haalt eerst het huidige gebied
  vers op bij motomo (niet uit de lijst van Mijn projecten, die oud kan zijn); het venster zegt dat gebied in
  woorden en biedt dezelfde gebiedskeuze als "Nieuw project…" (kaartbeeld, selectie of de lijst van motomo). Een
  gebied uit de lijst staat er al in, ook meer dan 500, zodat je er gebieden af of bij kunt halen; een eigen vorm of
  een gebied dat de plugin niet precies kan overnemen staat er alleen in woorden en je kiest zelf een nieuw gebied.
- "Bekijk gevolgen" zegt welke gebieden je weghaalt, of dat je het hele huidige gebied vervangt, en vraagt motomo een
  proefstand (alleen lezen): welke entiteiten het gebied raakt, of je abonnement het opslaan tegenhoudt, en duidelijk
  of er data kan verdwijnen. Kies je dezelfde gebieden als nu, dan is er niets op te slaan. Opslaan kan pas na een geslaagde proefstand van
  precies dat gebied, en precies wat de proefstand kreeg, gaat byte voor byte naar motomo. Elke verandering van de
  keuze, de selectie of het kaartbeeld laat de proefstand vervallen. Een mislukte proefstand zegt nooit dat er niets
  verdwijnt.
- Kan er data verdwijnen, dan eerst een bevestiging met de entiteiten erin (de data gaat uit de database van je
  organisatie, ook voor je collega's); Annuleren is de standaard en Enter bevestigt nooit. Vlak voor het opslaan
  haalt de plugin het project en de proefstand nog eens op; heeft iemand anders het gebied intussen gewijzigd, dan
  slaat hij niet op en toont hij het gebied zoals het nu is, en is alleen de proefstand anders, dan vraagt hij je de
  gevolgen opnieuw te bekijken. Een weigering van motomo laat het venster open; zonder duidelijk antwoord zegt de plugin dat hij het
  niet zeker weet en ververst hij Mijn projecten, zonder het nog eens te proberen. Het werkgebied pas je aan op
  motomo.nl.

## 0.1.9

- "Nieuw project…" kan als gebied ook gebieden uit de lijst van motomo nemen: zoek op naam naar een gemeente,
  provincie, wijk, buurt, postcodegebied of een andere soort (eventueel alleen die soort) en vink een of meer treffers
  aan. Elke treffer toont de soort en, waar dat helpt, de gemeente of de provincie, zodat gelijknamige gebieden te
  onderscheiden zijn; hebben twee gebieden ook dan dezelfde tekst (twee woonplaatsen Hengelo), dan staat de code van
  motomo erbij. Zonder soort geeft motomo hoogstens 8 treffers per soort, met een soort 20. Enter in de lijsten of de
  soortkeuze maakt nooit het project: op een treffer vinkt Enter aan of uit. Gekozen gebieden blijven staan als je
  opnieuw zoekt en zijn weer weg te halen; de regel "Gebied: …" noemt ze. Ze gaan naar motomo zoals motomo ze noemde,
  hoogstens 500.
- Zoeken begint na een korte pauze in het typen, vanaf twee tekens, buiten de hoofdthread; een laat antwoord op een
  oudere zoekterm wordt genegeerd. Zoeken leest alleen en vraagt dus nooit toestemming om je catalogus te wijzigen.
  Krijgt motomo te veel zoekopdrachten, dan vraagt de plugin even te wachten en zoekt hij niet vanzelf opnieuw; bij geen
  verbinding of een storing zegt hij dat, en het kaartbeeld en de selectie blijven bruikbaar.

## 0.1.8

- Mijn projecten: met "Nieuw project…" maak je een project vanuit QGIS. Je geeft een naam, eventueel een omschrijving,
  en kiest als gebied het kaartbeeld (ook als de kaart gedraaid is: dan het gedraaide vlak) of de geselecteerde vlakken
  van een laag. De plugin rekent de vorm om naar WGS84 met de transformatie-instellingen van je project, meet het
  oppervlak op de ellipsoïde en toont dat na het aanmaken. Daarna ververst Mijn projecten en staat het nieuwe project
  gekozen; entiteiten voeg je toe vanuit het Register.
- Heb je vlakken geselecteerd (in de actieve laag, of anders in een andere laag), dan staan die als gebied gekozen;
  anders het kaartbeeld. Onder de keuze zegt een regel "Gebied: …" wat Aanmaken nu verstuurt, bijvoorbeeld "3
  geselecteerde vlakken uit Gemeenten".
- Het venster is niet modaal: je kunt met het venster open nog zoomen of vlakken selecteren, en de regel "Gebied: …"
  loopt mee. Tot je zelf een laag kiest, volgt de laagkeuze de laag waarin je selecteert. Haal je de gekozen laag uit
  het project, dan zegt het venster dat en staat Aanmaken uit tot je opnieuw kiest. Wat er staat op het moment dat je op
  Aanmaken klikt, telt.
- Wat motomo niet zou aannemen, gaat niet weg: een laag zonder selectie, lijnen of punten in plaats van vlakken, een
  laag of kaart zonder geldig coördinatenstelsel, een ongeldig vlak, een vorm zonder oppervlak of buiten het bereik van
  WGS84, en een vorm boven de grens van motomo (40.000 punten, 900 kB). Een selectie van meer dan 400.000 punten wordt
  geweigerd vóór het samenvoegen, zodat QGIS niet lang vastzit. Je krijgt dan een melding in het venster, met wat je
  kunt doen (de vlakken eerst vereenvoudigen of de geometrie herstellen); de plugin verandert de vorm niet zelf.
- Weigert motomo het project, dan blijft het venster open met de melding; laat je abonnement het niet toe, dan staat er
  een knop "Naar je abonnement". Kon motomo het gebied tijdelijk niet verwerken (vóór het aanmaken), dan blijft het
  venster ook open, met de tekst van motomo. Komt er geen of geen duidelijk antwoord, dan zegt de plugin dat het niet
  zeker is, sluit hij het venster en ververst hij Mijn projecten; kijk daar eerst voordat je het opnieuw probeert. De
  plugin probeert het niet zelf opnieuw, zodat er geen tweede project komt. Sluit je het dock of log je uit met het venster open, dan gaat het dicht en wordt er niets verstuurd.
- De eerste keer vraagt de plugin toestemming om je catalogus te wijzigen (zie 0.1.5).

## 0.1.7

- Mijn projecten: kies een entiteit in een project en klik op "Loskoppelen…". De plugin vraagt eerst aan motomo wat
  er daardoor uit de catalogus van je organisatie verdwijnt en toont dat in de bevestiging: verlaat de entiteit de
  catalogus, dan staat erbij dat die data uit de database van je organisatie verdwijnt, ook voor je collega's; houdt
  een ander project haar, dan zegt de bevestiging dat er geen data verdwijnt. Annuleren is de standaard. Na
  Loskoppelen ververst Mijn projecten.
- Kan de plugin niet nagaan wat er verdwijnt, dan vraagt hij niets en koppelt hij niets los. Is er intussen iets
  veranderd (een collega haalde de entiteit uit een ander project), dan weigert motomo het en ververst Mijn projecten,
  zodat je opnieuw ziet wat er verdwijnt. Komt er geen of geen duidelijk antwoord, dan zegt de plugin dat het niet zeker
  is en ververst hij; sluit je het dock terwijl het loopt, dan ververst Mijn projecten zodra je het weer opent.
- De knop staat alleen bruikbaar bij een project waarop je mag wijzigen; de eerste keer vraagt de plugin toestemming
  om je catalogus te wijzigen (zie 0.1.5). Een heel project verwijderen gaat op motomo.nl.

## 0.1.6

- Register: ingelogd staat in het detailgedeelte van een entiteit de knop "Voeg toe aan project…". Je kiest uit de
  projecten waarop je mag wijzigen (volgens motomo; het werkgebied eerst) en klikt op Toevoegen. Het item krijgt meteen
  "in je catalogus" en Mijn projecten toont de entiteit met de stand van de vulling ("wacht op vulling"); de data komt
  daarna binnen. Lagen zet de plugin niet uit zichzelf in je QGIS-project. Mag je in geen enkel project wijzigen, of
  staat de entiteit al in elk project waarop je mag wijzigen, dan zegt de plugin dat, met een link naar Mijn projecten
  op motomo.nl.
- De eerste keer vraagt de plugin toestemming om je catalogus te wijzigen (zie 0.1.5); daarna gaat het toevoegen door.
- Weigert motomo het toevoegen, dan zie je de melding van motomo en is er niets gewijzigd. Laat je abonnement het niet
  toe (je database is vol), dan staat er een knop "Naar je abonnement". Komt er geen of geen duidelijk antwoord (ook
  een omleiding), dan zegt de plugin dat het niet zeker is en ververst hij Mijn projecten; sluit je het dock terwijl
  het loopt, dan ververst Mijn projecten zodra je het weer opent. Log je uit terwijl het loopt, dan stopt het en blijft
  er niets staan. Twee keer klikken voegt één keer toe.
- Aspecten kiezen gaat op motomo.nl: na het toevoegen staat er een link naar de entiteit. Een project aanmaken, een
  entiteit loskoppelen en het gebied wijzigen kan nog niet vanuit QGIS.

## 0.1.5

- Voorbereiding op het wijzigen van je catalogus vanuit QGIS (een project of entiteit toevoegen komt in een volgende
  versie). Inloggen vraagt nog steeds alleen toestemming om te lezen; wie alleen leest merkt niets en hoeft niet
  opnieuw in te loggen. De eerste keer dat een actie je catalogus wil wijzigen, vraagt de plugin daar één keer
  toestemming voor: "motomo vraagt toestemming om je catalogus te wijzigen", met Doorgaan en Annuleren. Na Doorgaan
  bevestig je het in je browser, zoals bij het inloggen; daarna gaat de actie door. Annuleer je, weiger je in de
  browser of duurt het te lang, dan wordt er niets gewijzigd, zegt de plugin dat, en blijf je ingelogd zoals je was.
- De toestemming moet van dezelfde persoon en organisatie komen als waarmee je in de plugin bent ingelogd. Is in je
  browser iemand anders ingelogd, of kies je daar een andere organisatie, dan gebeurt er niets en blijf je ingelogd
  zoals je was. Log je in QGIS uit of opnieuw in terwijl de toestemming loopt, dan stopt die en wordt er niets
  gewijzigd. Een toestemming die niet wordt gebruikt, trekt de plugin bij motomo weer in.
- Een installatie van vóór deze versie meldt zich bij die eerste toestemming opnieuw aan bij motomo, omdat de oude
  aanmelding het recht om te wijzigen niet kan vragen. Nieuwe installaties hoeven dat niet.

## 0.1.4

- "Zet op in QGIS" en "Toevoegen" zetten geen nieuwe laag meer in je project die QGIS niet kan laden. De melding zegt wat
  er is overgeslagen en waarom, bijvoorbeeld "2 lagen toegevoegd; 1 overgeslagen omdat de data nog niet in je database
  staat: Drones". Een overgeslagen laag wordt de volgende keer gewoon opnieuw geprobeerd, ook met "Toevoegen".
- Is de database niet bereikbaar (of weigert hij de login), dan zet de plugin niets op en zegt dat. Dat wordt eerst op
  de achtergrond nagegaan: QGIS bevriest niet meer een halve minuut per laag. Lagen die niet op die database staan
  (een GeoPackage, een WMS, een subquery, een andere database) worden zoals voorheen geladen.
- Een laag van motomo die al in je project staat maar niet laadt (bijvoorbeeld omdat je het project zonder netwerk
  opende, of omdat hij uit 0.1.3 komt) wordt nooit vervangen of weggehaald. "Zet op in QGIS" en "Herstellen" (op de
  plek van "Toevoegen") verbinden hem opnieuw; stijl, labels, filter, groep en plek blijven zoals ze waren. Laadt hij
  dan nog niet, dan blijft hij staan met zijn oude bron en zegt de melding dat. Dat geldt ook voor een laag uit een
  projectbestand van een ander QGIS-profiel of van een collega (een motomo-login die dit profiel niet kent) en voor een
  laag met de oude verbinding op host en poort: die krijgt je huidige login. Een laag die je zelf naar een andere
  bron wees (een andere database, tabel, host, eigen service of login) wordt nooit aangeraakt. Mijn projecten toont zulke lagen als
  "niet geladen", niet als nieuw.

## 0.1.3

- Mijn projecten: bij het gekozen project staat bij elke gevulde entiteit die nog niet in je QGIS-project staat de knop
  "Toevoegen". Die zet alleen de laag van die entiteit (en van haar gevulde aspecten) in het geopende project, met
  dezelfde stijl, groep en verbinding als "Zet op in QGIS". Een entiteit die nog niet gevuld is krijgt geen knop; de
  stand zegt waarom. Staat de laag er al, dan staat er "staat al in het project"; heeft het QGIS-project van motomo
  er geen laag voor, dan "geen laag". "Zet op in QGIS" werkt als voorheen.

## 0.1.2

- Register: met het pijltje voor een item klap je de details uit: licentie, bronhouder en verstrekker, thema's,
  hoe vaak de bron ververst en hoe actueel de data bij motomo is, historie, afwijkende dekking en de verwante
  bronnen of entiteiten. Een klik op een verwant item zoekt dat item op. De details komen uit hetzelfde zoekantwoord;
  uitklappen doet geen extra verzoek.
- Links en e-mailadressen in die teksten zijn aanklikbaar, alleen als `https:` of `mailto:`.

## 0.1.1

Dezelfde inhoud als 0.1.0, dat op plugins.qgis.org door de beveiligingsscan werd geweigerd op meerdere Bandit-bevindingen:
een vast "wachtwoord" bij de OAuth-registratie, het lezen van XML met ElementTree, een assert, een lege except en het
aanroepen van pg_config. Die zijn weggenomen zonder het gedrag te veranderen.

## 0.1.0

Eerste experimentele versie. Gemeten op macOS met QGIS 3.44 en 4.4; Windows is nog niet gemeten.

- Inloggen met je motomo-account via OAuth in je browser; met "wissel…" log je in met een ander account.
- Register: het Register van motomo doorzoeken, ook zonder in te loggen. "Toegang aanvragen" opent een e-mail aan info@motomo.nl.
- Mijn projecten: de projecten van je organisatie, met wat erin zit en hoe ver de vulling is.
- Zet op in QGIS: voegt de lagen van een project als PostGIS-lagen toe aan je QGIS-project. Het databasewachtwoord komt in de authenticatieopslag van QGIS, niet in het project. Er worden alleen lagen toegevoegd; bestaande lagen blijven staan en een tweede keer zet niets dubbel neer.
- AHN-uitsnede: een GeoTIFF van het AHN voor het kaartbeeld of voor het gebied van het project, hoogstens 0,5 GB en één uitsnede tegelijk.
- Zet op in QGIS: de lagen blijven verbinden nadat de verbinding met de database wegviel (slaap, andere wifi, een
  verbinding die de server sloot), en de laageigenschappen vragen niet om een login ("root.crt does not exist").
  Host, poort en de controle van het certificaat staan nu in een eigen PostgreSQL-service in het QGIS-profiel.
- Een project met deze lagen opent alleen goed met de plugin aan, in hetzelfde QGIS-profiel. Zonder de plugin meldt
  QGIS `definition of service "motomo-…" not found`: zet de plugin aan, of doe in het andere profiel eerst "Zet op in
  QGIS" voor dat project, en open het project opnieuw.
- Kan de plugin de service niet maken (eigen `PGSYSCONFDIR`, profielmap niet schrijfbaar), dan zet hij de lagen op de
  oude manier op en meldt dat bij het project en één keer in de berichtenbalk.
- Relaties tussen lagen komen nog niet mee.
