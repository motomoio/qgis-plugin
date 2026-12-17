# Wijzigingen

Het formaat volgt [Keep a Changelog](https://keepachangelog.com/nl/1.1.0/); versies volgen [SemVer](https://semver.org/lang/nl/).

## Nog niet uitgebracht

- Zet op in QGIS: de lagen verbinden weer nadat de verbinding met de database wegviel (slaap, andere wifi, een
  verbinding die de server sloot), en de laageigenschappen vragen niet meer om een login ("root.crt does not exist").
  Host, poort en de controle van het certificaat staan nu in een eigen PostgreSQL-service in het QGIS-profiel. Lagen
  die al in een project staan houden hun oude bron: haal de groep van het motomo-project weg en zet hem opnieuw op.

## 0.1.0

Eerste experimentele versie. Gemeten op macOS met QGIS 3.44 en 4.4; Windows is nog niet gemeten.

- Inloggen met je motomo-account via OAuth in je browser; met "wissel…" log je in met een ander account.
- Register: het Register van motomo doorzoeken, ook zonder in te loggen. "Toegang aanvragen" opent een e-mail aan info@motomo.nl.
- Mijn projecten: de projecten van je organisatie, met wat erin zit en hoe ver de vulling is.
- Zet op in QGIS: voegt de lagen van een project als PostGIS-lagen toe aan je QGIS-project. Het databasewachtwoord komt in de authenticatieopslag van QGIS, niet in het project. Er worden alleen lagen toegevoegd; bestaande lagen blijven staan en een tweede keer zet niets dubbel neer.
- AHN-uitsnede: een GeoTIFF van het AHN voor het kaartbeeld of voor het gebied van het project, hoogstens 0,5 GB en één uitsnede tegelijk.
- Relaties tussen lagen komen nog niet mee.
