# SPDX-License-Identifier: GPL-2.0-or-later
"""Het tabblad "Mijn projecten": de projecten van de organisatie met hun entiteiten, de stand van de vulling
en het gebied. Alleen met een sessie; zonder toont het de uitleg en de knoppen om in te loggen.

Bij een gekozen entiteit staat "Loskoppelen…" (#4428): eerst de voorvertoning van wat de catalogus verlaat, dan een
bevestiging met die lijst, dan het loskoppelen via `SchrijfActie` (schrijven.py), daarna ververst het tabblad.

"Nieuw project…" (#4426) opent het venster van nieuw_project_venster.py; dat legt bij Aanmaken naam, omschrijving en
gebied vast. De POST loopt via `SchrijfActie`; daarna ververst het tabblad en staat het nieuwe project gekozen. Een
onzeker antwoord sluit het venster en ververst, zonder tweede poging (die kan een tweede project maken).

"Maak offline map…" (#4838) geldt voor het geopende QGIS-project, niet voor het gekozen project: login en leesrechten
nagaan, het overzicht van offline_venster.py, de kopietaak (tasks/offline_kopie.py) en dan het offline project
(core/offline_project.py). Mislukt of stopt er iets, dan blijft er geen map achter.

Is het geopende QGIS-project zelf zo'n offline map (#4839), dan staat bovenaan het paneel van offline_paneel.py, ook
zonder sessie. Met sessie vergelijkt `vernieuwen` de kopie met de catalogus; lukt dat niet, dan staan er alleen datums
en komt er over de verbinding geen melding. Daarna vraagt `_leesrecht_controleren` de database welke tabellen het lid
nog mag lezen: de catalogus noemt ook tabellen die dat niet mag. Lagen toevoegen of herstellen en een offline map maken
staan dan uit (`OFFLINE_TIP`): dat hoort in het online project. De namen hiervan: `kopie_paneel`, `_kopie_nummer`,
`_offline_standen`, `_offline_regel`, `_offline_bijwerken`, `_offline_vergelijken`, `_leesrecht_controleren` en
`_offline_terugzetten`; alle andere `offline`-namen zijn van "Maak offline map…".

In dat paneel kan het lid verouderde lagen verversen (#4840), met de knop of per laag. Alles met `kopie_ververs` in de
naam hoort daarbij (`ververs_als_nodig` en `_ververs_bij_tonen` gaan over het tabblad zelf).
`_kopie_ververs_voorbereiden` haalt alles vers op en gaat de organisatie na, `_kopie_ververs_controleren` vraagt de
database om de leesrechten, `_kopie_ververs_starten` maakt het plan opnieuw en start de taak
(tasks/offline_verversen.py), `_kopie_ververs_klaar` meldt de uitkomst. Elk einde loopt via `_kopie_ververs_rust`; een
laat antwoord herkent zichzelf aan `_kopie_ververs_nummer`."""

from __future__ import annotations

import html
import os
import threading
from collections.abc import Collection, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Callable
from urllib.parse import quote

from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsFeature,
    QgsGeometry,
    QgsMessageLog,
    QgsProject,
    QgsRectangle,
    QgsTask,
    QgsVectorLayer,
)
from qgis.PyQt import sip
from qgis.PyQt.QtCore import Qt, QTimer
from qgis.PyQt.QtGui import QBrush, QColor
from qgis.PyQt.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .. import config
from ..api import catalog, gebieden, links
from ..api.catalog import Delivery, Entity, Project, kan_entiteit_zijn
from ..api.client import ApiClient
from ..api.errors import ApiError, NotLoggedIn
from ..api.raster import Cutout
from ..auth.schrijfrecht import ACTIE_AFGEBROKEN, NietUitgevoerd, Schrijfrecht
from ..core import gebied_aanpassen as ga
from ..core import layers, loskoppelen, stijlopslag, tls
from ..core import nieuw_project as np
from ..core.fill_state import fill_label, klare_tabellen
from ..core.geometry import geojson_to_wkt
from ..core.offline_inventaris import Brontabel, Inventaris, NietMee, heeft_motomo_lagen, inventaris, zonder
from ..core.offline_kopie import Paden, gpkg_tabel, paden
from ..core.offline_lezen import (
    gebruikt,
    in_bewerking,
    is_offline,
    kandidaten,
    kopie_bestand,
    lagen_op,
    offline_lagen,
    offline_projecten,
)
from ..core.offline_project import schrijf_offline_project
from ..core.offline_stand import NIET_BESCHIKBAAR, VEROUDERD, OfflineLaag, bronnen_nu, standen
from ..core.offline_verversen import REDEN_IN_BEWERKING, Overgeslagen, Verversplan, verversplan
from ..tasks import offline_verversen
from ..tasks.ahn import MAP_ONTBREEKT, AhnTask, UitsnedeFout, laagnaam
from ..tasks.offline_kopie import Gekopieerd, KopieFout, OfflineKopieTask, leesbaar, ruim_map_op
from ..tasks.offline_verversen import Uitkomst, VerversTask
from . import offline_paneel as op
from . import offline_venster as ov
from .ahn_dialog import KAARTBEELD_ONBEKEND, AhnDialog, AhnKeuze, ahn_foutmelding, standaard_map
from .bevestigvraag import Bevestigvraag
from .gebied_aanpassen_venster import GebiedVenster, Vastgelegd
from .gebied_aanpassen_venster import open_venster as open_gebied_venster
from .gebied_zoeker import Zoeken
from .login_panel import open_url_in_browser
from .nieuw_project_venster import NieuwProjectVenster, open_venster
from .offline_paneel import ANDERE_ORGANISATIE, LEESRECHT_ONBEKEND, NIET_VERGELEKEN, VERGELEKEN, OfflinePaneel
from .schrijven import SchrijfActie, vraag_in_venster
from .taken import TaakBeheer, afgeschermd

UITLEG = "Log in om de projecten van je organisatie te zien, met wat er in elk project zit en hoe ver de vulling is."
BEZIG = "Bezig met laden…"
GEEN_PROJECTEN = "Je organisatie heeft nog geen projecten."
ONVERWACHT = "Je projecten laden is mislukt."
ONVERWACHT_GEBIED = "Het gebied tonen is mislukt."
GEEN_GEBIED_TIP = "Dit project heeft geen gebied"
GEEN_GEBIED_MELDING = "Dit project heeft geen gebied om te tonen."
KIES_EERST = "Kies eerst een project."
KIES_REGEL = "Kies een project."
WERKGEBIED = "werkgebied"

LEVERING = {
    "no-database": "Je organisatie heeft nog geen gehoste database. Lagen laden kan daarom niet.",
    "no-right": "Je abonnement levert geen catalogus.",
    "organization-off": "Je organisatie staat uit.",
}
LEVERING_ONBEKEND = "De catalogus wordt op dit moment niet geleverd."
LEVERING_WACHT = "De catalogus past nog niet in je database en wordt geleverd zodra hij past."

AHN = "AHN"
AHN_TIP = "Vraag een AHN-hoogtemodel aan voor het gekozen project"
ZET_OP = "Zet op in QGIS"
TOEVOEGEN = "Toevoegen"
EEN_LAAG_TIP = (
    "Zet alleen deze laag in het geopende QGIS-project, met dezelfde stijl, groep en verbinding als Zet op in QGIS."
)
OFFLINE_TIP = "Dit is een offline kopie. Open het online project om lagen toe te voegen of te herstellen."
OFFLINE_NIET_TOEGEVOEGD = "Geen lagen toegevoegd: het open project is een offline kopie."
AL_IN_PROJECT = "staat al in het project"
# Kort: een langere tekst drukt bij 340 px de projectkolom weg (QGIS 3.44). De uitleg staat in de tooltip.
GEEN_LAAG = "geen laag"
GEEN_LAAG_TIP = "Het QGIS-project van motomo heeft hier (nog) geen laag voor."
GEEN_LAAG_VOOR = "Het QGIS-project van motomo heeft nog geen laag voor {}."
ZET_OP_MISLUKT = "Zet op in QGIS is mislukt."
# Een weigering bij "Zet op in QGIS", op het veld `code` van het foutlichaam (nooit op status of tekst).
ZET_OP_UITLEG = {
    catalog.NO_DATABASE: LEVERING["no-database"],
    catalog.NO_QGIS_PROJECT: "Het QGIS-project verschijnt zodra de eerste data is ontvangen.",
    catalog.DB_UNAVAILABLE: "De database is nu niet bereikbaar. Probeer het straks opnieuw.",
    catalog.NO_DB_LOGIN: "Je hebt nog geen eigen login op deze database. Vraag je beheerder.",
}

EIGENSCHAP = "motomo/gebied_project"  # waaraan we de eigen gebiedslaag herkennen, niet aan de naam
KLEUREN = {
    "ok": "#2e7d32",
    "bezig": "#1565c0",
    "wacht": "#8a6100",
    "stil": "#616161",
    "fout": "#c62828",
    "leeg": "#616161",
}
PROJECT_ID = Qt.ItemDataRole.UserRole
# De naam van de entiteit op haar regel. PyQt6 geeft een enum zonder optelling, PyQt5 een int.
ENTITEIT = int(getattr(PROJECT_ID, "value", PROJECT_ID)) + 1
STAND_KOLOM = 1  # de stand, of bij het gekozen project de knop "Toevoegen" van een gevulde entiteit


def project_url(project_id: str) -> str:
    """De projectpagina op motomo.nl. Het oude adres stuurt door naar het project bij de actieve organisatie."""
    return f"{config.WEB_URL}/mijn-data/projecten/{quote(project_id, safe='')}"


def levering_tekst(levering: Delivery) -> str:
    if levering.state == "not-delivering":
        return LEVERING.get(levering.reason or "", LEVERING_ONBEKEND)
    if levering.state == "waiting":
        return LEVERING_WACHT
    return ""


def foutmelding(fout: BaseException) -> str:
    if isinstance(fout, ApiError):
        return catalog.uitleg(fout)
    if isinstance(fout, NotLoggedIn):
        return fout.message
    return ONVERWACHT


def geen_verbinding(fout: BaseException) -> bool:
    """Er is geen sessie, of er kwam geen antwoord van de server."""
    return isinstance(fout, NotLoggedIn) or (isinstance(fout, ApiError) and fout.status == 0)


def los_venster(parent: QWidget | None, tekst: loskoppelen.Bevestiging) -> tuple[QMessageBox, object]:
    """Het bevestigingsvenster met wat de voorvertoning gaf; Annuleren is de standaard (ook Escape en sluiten) en
    heeft de focus als de vraag verschijnt (`Bevestigvraag`). De namen komen van de dienst: de vraag als platte
    tekst, de uitleg ontsnapt (die zet Qt anders zelf als HTML)."""
    box = Bevestigvraag(parent)
    box.setIcon(QMessageBox.Icon.Warning if tekst.verlaat else QMessageBox.Icon.Question)
    box.setText(tekst.vraag)
    # Altijd met <p>, zodat Qt het als HTML leest en de ontsnapte tekens niet letterlijk toont.
    box.setInformativeText("<p>" + html.escape(tekst.uitleg, quote=False).replace("\n", "<br>") + "</p>")
    return box, box.zet_knoppen(BEVESTIG_LOS, ANNULEER_LOS)


def zet_op_foutmelding(fout: BaseException) -> str:
    if isinstance(fout, ApiError) and fout.code in ZET_OP_UITLEG:
        return ZET_OP_UITLEG[fout.code]
    if isinstance(fout, (ApiError, NotLoggedIn)):
        return foutmelding(fout)
    if isinstance(fout, (layers.ProjectFileError, layers.AuthStoreError)):
        return str(fout)
    return ZET_OP_MISLUKT


@dataclass(frozen=True)
class Foutteksten:
    """De vaste teksten van één handeling op de database (`fouttekst`)."""

    onbereikbaar: str
    andere_login: str
    mislukt: str
    logboek: str  # het begin van de regel in het logboek
    dienst: str = "{reden}"  # om de tekst van de dienst van motomo heen


OFFLINE_MAKEN = Foutteksten(ov.ONBEREIKBAAR, ov.ANDERE_LOGIN, ov.MISLUKT, "offline map")
OFFLINE_VERVERSEN = Foutteksten(  # vóór de taak: dan is er nog niets ververst
    offline_verversen.GEEN_VERBINDING,
    offline_verversen.ANDERE_LOGIN,
    op.VOORBEREIDEN_MISLUKT,
    "offline map verversen",
    op.NIETS_VERVERST_REDEN,
)


def fouttekst(fout: BaseException, teksten: Foutteksten) -> str:
    """Een vaste tekst, of die van de dienst van motomo; nooit de tekst van QGIS, GDAL of de database."""
    if isinstance(fout, KopieFout):
        return fout.tekst
    if isinstance(fout, stijlopslag.Onbereikbaar):
        return teksten.onbereikbaar
    if isinstance(fout, stijlopslag.AndereLogin):
        return teksten.andere_login
    if isinstance(fout, (ApiError, NotLoggedIn, layers.AuthStoreError)):
        return teksten.dienst.format(reden=zet_op_foutmelding(fout))
    QgsMessageLog.logMessage(f"{teksten.logboek}: {type(fout).__name__}", "motomo", Qgis.MessageLevel.Warning)
    return teksten.mislukt


ZONDER_SERVICE = (
    "De lagen zijn opgezet zonder vaste certificaatinstelling; na een verbroken verbinding kan QGIS om "
    "inloggegevens vragen. Zie het logboek."
)
ZONDER_SERVICE_REGEL = "Zonder vaste certificaatinstelling (zie het logboek)."


# Een laag die niet geladen kon worden komt niet in het project, en een ongeldige laag die er al staat wordt hersteld,
# nooit vervangen (motomoio/core#4431); de melding zegt wat er gebeurde.
ONBEREIKBAAR = "Geen lagen toegevoegd: de database is niet bereikbaar of weigerde de login. Probeer het later opnieuw."
REDEN_ONBEREIKBAAR = "de database is niet bereikbaar of weigerde de login. Probeer het later opnieuw"
REDEN_GEEN_TABEL = "de data staat nog niet in je database"
REDEN_ONGELDIG = "QGIS kon de laag niet laden (zie het logboek)"
REDEN_LAADT_NIET = "de laag staat er nog maar laadt niet"
AFGEBROKEN = "Zet op in QGIS is afgebroken; er is niets veranderd."
EIGEN_STIJL_EEN = "1 laag met je eigen stijl"
EIGEN_STIJL_MEER = "{n} lagen met je eigen stijl"
EIGEN_STIJL_MISLUKT_EEN = "De eigen stijl van 1 laag kon niet worden gelezen; die laag heeft de stijl van motomo."
EIGEN_STIJL_MISLUKT_MEER = (
    "De eigen stijl van {n} lagen kon niet worden gelezen; die lagen hebben de stijl van motomo."
)
HERSTELLEN = "Herstellen"
LOSKOPPELEN = "Loskoppelen…"
LOSKOPPELEN_TIP = "Haal {entiteit} uit {project}. Eerst zie je wat er uit de catalogus van je organisatie verdwijnt."
NIET_WIJZIGEN_TIP = "Je mag dit project niet wijzigen."
NIEUW_PROJECT = "Nieuw project…"
NIEUW_PROJECT_TIP = "Maak een project met als gebied het kaartbeeld of de geselecteerde vlakken van een laag."
# Een fout in de plugin nadat de POST de deur uit kan zijn: dan is niet bekend of het project er is.
NIEUW_NA_VERSTUREN_MISLUKT = (
    "Er ging iets mis in de plugin (zie het logboek). Mijn projecten wordt ververst; kijk daar of het project er is."
)
GEBIED_AANPASSEN = "Gebied aanpassen…"
GEBIED_OP_WEB = "Gebied aanpassen op motomo.nl"
GEBIED_TIP = (
    "Kies een nieuw gebied voor dit project. Vóór het opslaan zie je welke gebieden je weghaalt, welke entiteiten het "
    "raakt en of er data verdwijnt."
)
WERKGEBIED_TIP = "Het werkgebied pas je aan op motomo.nl, als eigenaar of beheerder van je organisatie."
BEVESTIG_LOS = "Loskoppelen"
ANNULEER_LOS = "Annuleren"
HERSTEL_TIP = (
    "De laag staat al in je QGIS-project maar laadt niet. Herstellen verbindt hem opnieuw; stijl, filter en plek "
    "blijven zoals ze zijn."
)
TOEVOEGEN_EN_HERSTEL_TIP = (
    "Zet de lagen van deze entiteit die nog ontbreken in het geopende QGIS-project, en verbindt de lagen die er al "
    "staan maar niet laden opnieuw (stijl, filter en plek blijven)."
)


def namen_tekst(namen: list[str]) -> str:
    """ "A, B, C en 2 andere": hooguit drie namen, elk hooguit 40 tekens."""
    korte = [korte_titel(n) for n in namen]
    if len(korte) > 3:
        return f"{', '.join(korte[:3])} en {len(korte) - 3} andere"
    return ", ".join(korte)


def lagen_hersteld(n: int) -> str:
    return "1 laag hersteld" if n == 1 else f"{n} lagen hersteld"


def mislukt(uitkomst: layers.ImportResult) -> bool:
    """Of er iets niet lukte: dan een waarschuwing in plaats van een succesmelding."""
    return bool(
        uitkomst.missing_table
        or uitkomst.not_valid
        or uitkomst.unreachable
        or uitkomst.still_invalid
        or uitkomst.still_missing_table
        or uitkomst.own_style_failed
    )


def overgeslagen_tekst(uitkomst: layers.ImportResult, namen: dict[str, str]) -> str:
    """Wat er werd overgeslagen of niet laadt, en waarom, of leeg. `namen`: de laagnaam per sleutel uit het .qgz."""

    def lijst(sleutels: tuple[str, ...]) -> str:
        return namen_tekst([namen.get(k, k) for k in sleutels])

    delen = []
    if uitkomst.missing_table:
        n = len(uitkomst.missing_table)
        delen.append(f"{n} overgeslagen omdat de data nog niet in je database staat: {lijst(uitkomst.missing_table)}")
    if uitkomst.not_valid:
        n = len(uitkomst.not_valid)
        delen.append(
            f"{n} overgeslagen omdat QGIS {'de laag' if n == 1 else 'ze'} niet kon laden: {lijst(uitkomst.not_valid)}"
            " (zie het logboek)"
        )
    if uitkomst.still_invalid:
        n = len(uitkomst.still_invalid)
        werkwoord = "staat er nog maar laadt niet" if n == 1 else "staan er nog maar laden niet"
        delen.append(f"{n} {werkwoord}: {lijst(uitkomst.still_invalid)}")
    if uitkomst.still_missing_table:
        n = len(uitkomst.still_missing_table)
        werkwoord = "staat er nog maar laadt niet" if n == 1 else "staan er nog maar laden niet"
        delen.append(
            f"{n} {werkwoord} omdat de data nog niet in je database staat: {lijst(uitkomst.still_missing_table)}"
        )
    return "; ".join(delen)


def zet_op_tekst(uitkomst: layers.ImportResult, namen: dict[str, str], weggehaald: bool = False) -> str:
    """De uitkomst van Zet op: "2 lagen toegevoegd; 1 hersteld; 1 overgeslagen omdat de data nog niet in je database
    staat: Drones." Zonder iets bijzonders als voorheen (`lagen_toegevoegd`). Kregen nieuwe lagen de eigen
    standaardstijl, dan staat erbij hoeveel; een eigen stijl die niet te lezen was, komt als zin erachter."""
    if uitkomst.unreachable:
        return ONBEREIKBAAR
    delen = [f"{len(uitkomst.repaired)} hersteld"] if uitkomst.added and uitkomst.repaired else []
    overgeslagen = overgeslagen_tekst(uitkomst, namen)
    if overgeslagen:
        delen.append(overgeslagen)
    if uitkomst.own_style:
        n = len(uitkomst.own_style)
        delen.append(EIGEN_STIJL_EEN if n == 1 else EIGEN_STIJL_MEER.format(n=n))
    if uitkomst.added:
        kop = lagen_toegevoegd(len(uitkomst.added))
    elif uitkomst.repaired:
        kop = lagen_hersteld(len(uitkomst.repaired))
    elif delen:
        kop = "Geen lagen toegevoegd"
    else:
        return lagen_toegevoegd(0, weggehaald)
    tekst = f"{kop}; {'; '.join(delen)}." if delen else kop
    if uitkomst.own_style_failed:
        n = len(uitkomst.own_style_failed)
        zin = EIGEN_STIJL_MISLUKT_EEN if n == 1 else EIGEN_STIJL_MISLUKT_MEER.format(n=n)
        tekst = f"{tekst} {zin}" if tekst.endswith(".") else f"{tekst}. {zin}"
    return tekst


def entiteit_tekst(titel: str, uitkomst: layers.ImportResult, namen: dict[str, str]) -> str:
    """De uitkomst van "Toevoegen" of "Herstellen" bij één entiteit."""
    if not mislukt(uitkomst):
        if uitkomst.repaired and not uitkomst.added:
            return f"{titel}: {lagen_hersteld(len(uitkomst.repaired))}"
        if uitkomst.added and (uitkomst.repaired or uitkomst.own_style):
            return f"{titel}: {zet_op_tekst(uitkomst, namen)}"
        return entiteit_toegevoegd(titel, len(uitkomst.added))
    if uitkomst.added or uitkomst.repaired:
        return f"{titel}: {zet_op_tekst(uitkomst, namen)}"
    redenen = [
        r
        for r, ja in (
            (REDEN_ONBEREIKBAAR, uitkomst.unreachable),
            (REDEN_GEEN_TABEL, uitkomst.missing_table or uitkomst.still_missing_table),
            (REDEN_ONGELDIG, uitkomst.not_valid),
            (REDEN_LAADT_NIET, uitkomst.still_invalid),
        )
        if ja
    ]
    # Het werkwoord volgt wat de knop deed: ging het om een laag die er nog niet stond, dan "toevoegen".
    nieuw = set(uitkomst.unreachable + uitkomst.missing_table + uitkomst.not_valid) - set(uitkomst.skipped_present)
    werkwoord = "niet toegevoegd" if nieuw else "niet hersteld"
    return f"{titel}: {werkwoord}; {'; '.join(redenen)}."


def niet_geladen_tekst(n: int) -> str:
    return "1 laag niet geladen" if n == 1 else f"{n} lagen niet geladen"


class _Afgebroken(Exception):
    """De controle van de database is in de taakbeheerder afgebroken."""


def lagen_toegevoegd(n: int, weggehaald: bool = False) -> str:
    """`weggehaald`: er ontbreken lagen die de gebruiker eerder weghaalde (daar is de knop om ze terug te zetten)."""
    if n == 0:
        return "Geen lagen toegevoegd." if weggehaald else "Geen lagen toegevoegd; ze staan er al."
    return "1 laag toegevoegd" if n == 1 else f"{n} lagen toegevoegd"


def sleutels_per_tabel(bronnen: Iterable[layers.SourceLayer]) -> dict[str, frozenset[str]]:
    """Per tabel de sleutels van de lagen erop: één tabel kan meer lagen hebben (ander filter of geometrie)."""
    uit: dict[str, set[str]] = {}
    for s in bronnen:
        uit.setdefault(s.table, set()).add(s.key)
    return {t: frozenset(k) for t, k in uit.items()}


def entiteit_toegevoegd(titel: str, n: int) -> str:
    """De uitkomst van "Toevoegen" bij één entiteit."""
    return f"{titel}: {lagen_toegevoegd(n)}" if n else f"{titel} {AL_IN_PROJECT}."


TITEL_MAX = 40


def korte_titel(titel: str, maximum: int = TITEL_MAX) -> str:
    """Een titel van hooguit `maximum` tekens; is hij langer, dan afgebroken met "…" vóór een dubbele punt of op een
    woordgrens, en midden in een woord alleen als er geen woordgrens is."""
    if len(titel) <= maximum:
        return titel
    ruimte = titel[: maximum - 1]
    dubbele_punt = ruimte.find(":")
    if dubbele_punt >= 12:  # "BAG: …" wordt niet "BAG…"
        return ruimte[:dubbele_punt].rstrip() + "…"
    spatie = len(ruimte) if titel[maximum - 1] == " " else ruimte.rfind(" ")
    if spatie > 0:
        return ruimte[:spatie].rstrip(" ,;:-") + "…"
    return ruimte + "…"


def zonder_laag_tekst(titels: list[str]) -> str:
    """ "Nog geen laag voor: A, B, C en 2 andere." of leeg; elke titel hooguit 40 tekens."""
    if not titels:
        return ""
    korte = [korte_titel(t) for t in titels]
    if len(korte) > 3:
        return f"Nog geen laag voor: {', '.join(korte[:3])} en {len(korte) - 3} andere."
    tekst = f"Nog geen laag voor: {', '.join(korte)}"
    return tekst if tekst.endswith("…") else f"{tekst}."


def terugzetten_tekst(m: int) -> str:
    return "1 eerder verwijderde laag terugzetten" if m == 1 else f"{m} eerder verwijderde lagen terugzetten"


def nieuwe_lagen_tekst(n: int) -> str:
    return "1 nieuwe laag beschikbaar" if n == 1 else f"{n} nieuwe lagen beschikbaar"


@contextmanager
def zonder_crs_van_eerste_laag(brug) -> Iterator[None]:
    """Zet op kiest zelf het CRS van een leeg project. De brug tussen lagenboom en kaart van QGIS neemt bij de eerste
    lagen in een leeg project uitgesteld (na een ronde van de event loop) het CRS van de eerste laag over, met de
    standaardinstelling "CRS van de eerste laag"; dat overschreef het CRS van het motomo-project. Zet dat gedrag
    uit tijdens Zet op en pas weer aan nadat de uitgestelde ronde van de brug gelopen heeft."""
    if brug is None or not brug.autoSetupOnFirstLayer():
        yield
        return
    brug.setAutoSetupOnFirstLayer(False)
    try:
        yield
    finally:
        # Na de timer van de brug (die liep al in de wachtrij toen de lagen erbij kwamen).
        QTimer.singleShot(0, lambda: brug.setAutoSetupOnFirstLayer(True))


def zoom_naar_wgs84(canvas, extent: QgsRectangle) -> None:
    """Zoomt de kaart naar een rechthoek in EPSG:4326, met wat marge."""
    doel = canvas.mapSettings().destinationCrs()
    bron = QgsCoordinateReferenceSystem("EPSG:4326")
    if doel.isValid() and doel != bron:
        extent = QgsCoordinateTransform(bron, doel, QgsProject.instance()).transformBoundingBox(extent)
    extent = QgsRectangle(extent)
    extent.scale(1.1)
    canvas.setExtent(extent)
    canvas.refresh()


@dataclass(frozen=True)
class _Opgehaald:
    """Wat motomo nu over een offline kopie zegt, vlak voor het verversen."""

    database_id: str
    login: catalog.DbLogin
    entiteiten: tuple[Entity, ...]
    # Per project-id de (sleutel, naam) van de lagen in het motomo-project; None als het niet op te halen is.
    bronlagen: dict[str, tuple[tuple[str, str], ...] | None]


@dataclass(frozen=True)
class _Verversing:
    """Een plan met wat de taak en de melding erover nodig hebben."""

    plan: Verversplan
    gpkg: str
    tabellen: tuple[Brontabel, ...]
    op_tabel: dict[str, tuple[tuple[str, str], ...]]  # per `gpkg_tabel` de (naam, filter) van elke laag erop
    namen: dict[str, tuple[str, ...]]  # per `gpkg_tabel`, zonder de overgeslagen lagen
    tabel_van: dict[str, str]  # per laag-id van motomo in `gpkg`


class ProjectsTab(QWidget):
    def __init__(
        self,
        client: ApiClient,
        melding: Callable[[str], None],
        ingelogd: Callable[[], bool],
        inloggen: Callable[[], None] = lambda: None,
        in_catalogus: Callable[[frozenset[str]], None] = lambda ids: None,
        toon_op_kaart: Callable[[QgsRectangle], None] = lambda extent: None,
        kaartbeeld: Callable[[], tuple[float, float, float, float] | None] = lambda: None,
        open_url: Callable[[str], None] = open_url_in_browser,
        succes: Callable[[str], None] | None = None,
        kaartbrug: Callable[[], object | None] = lambda: None,
        parent: QWidget | None = None,
        schrijfrecht: Schrijfrecht | None = None,
        kaart: Callable[[], object | None] = lambda: None,
        open_project: Callable[[str], object] | None = None,
    ):
        super().__init__(parent)
        self._kaart = kaart  # de QgsMapCanvas van QGIS, of None; pas gelezen bij Aanmaken
        self._kaartbrug = kaartbrug  # de QgsLayerTreeMapCanvasBridge van QGIS, of None
        self._client = client
        self._melding = melding
        self._zonder_service_gemeld = False
        self._succes = succes or melding
        self._ingelogd = ingelogd
        self._in_catalogus = in_catalogus
        self._toon_op_kaart = toon_op_kaart
        self._kaartbeeld = kaartbeeld
        self._open_url = open_url
        self._open_project = open_project or (lambda pad: QgsProject.instance().read(pad))
        self._beheer = TaakBeheer()
        self._volgnummer = 0  # alleen het antwoord op de laatste aanvraag mag de boom bijwerken
        self._geladen = False
        self._was_ingelogd: bool | None = None
        self._projecten: dict[str, Project] = {}
        self._entiteiten: tuple[Entity, ...] = ()
        self._nieuw: dict[str, int] = {}  # per opgezet project: het aantal nieuwe lagen in het .qgz
        self._opnieuw: dict[str, tuple[str, ...]] = {}  # per project: weggehaalde lagen uit de laatste Zet op
        self._regel: dict[str, str] = {}  # per project: de uitkomst van de laatste actie of een stille weigering
        # Per project, uit het laatst opgehaalde .qgz: per tabel de sleutels van de lagen erop.
        self._bron_sleutels: dict[str, dict[str, frozenset[str]]] = {}
        self._controle_nummer = 0
        self.bezig = False
        self.gebied_bezig = False
        self.zet_op_bezig = False
        self.controle_bezig = False
        self.ahn_bezig = False
        self._ahn: tuple[Project, AhnDialog, AhnTask, AhnKeuze] | None = None  # de lopende uitsnede
        self._ahn_aangenomen = False  # de dienst heeft de aanvraag aangenomen; het venster is dan dicht
        # Loskoppelen: de ene ingang voor de schrijfactie (toestemming en één herhaling); zonder schrijfrecht geen knop.
        self._schrijven = (
            SchrijfActie(self._beheer, schrijfrecht, vraag_in_venster(self)) if schrijfrecht is not None else None
        )
        self.los_stand = "rust"  # "rust", "voorvertoning", "bevestigen" of "schrijven"; hoogstens één tegelijk
        self.los_venster: QMessageBox | None = None
        self._ververs_bij_tonen = False  # er werd iets afgebroken: bij het volgende tonen opnieuw ophalen
        self._beheer.bij_annuleren(self._sluit_los_venster)
        # Nieuw project: "rust", "invullen" (venster open) of "schrijven" (de POST loopt); hoogstens één tegelijk.
        self.nieuw_stand = "rust"
        self.nieuw_venster: NieuwProjectVenster | None = None
        self._kies_na_laden: str | None = None  # het id dat na het verversen gekozen moet staan
        self._beheer.bij_annuleren(self._sluit_nieuw_venster)
        # Gebied aanpassen: "rust", "invullen" (venster open) of "schrijven" (het opslaan loopt); hoogstens één.
        self.gebied_stand = "rust"  # ook "openen": het project wordt vers opgehaald
        self.gebied_venster: GebiedVenster | None = None
        self._gebied_nummer = 0
        self._gebied_stop = threading.Event()
        self._beheer.bij_annuleren(self._sluit_gebied_venster)
        # Offline map: "rust", "voorbereiden" (login en leesrechten), "kiezen" (venster open) of "kopieren".
        self.offline_stand = "rust"
        self.offline_venster: ov.OfflineVenster | None = None
        self.offline_vraag: ov.OpenenVraag | None = None  # na afloop: het offline project openen?
        self._offline: tuple[OfflineKopieTask, Paden, Inventaris] | None = None  # de lopende kopie
        self._offline_nummer = 0  # telt elke voorbereiding die vervalt; een laat antwoord doet dan niets
        self._offline_gewisseld = False  # tijdens de kopie ging een ander QGIS-project open
        self._beheer.bij_annuleren(self._sluit_offline_vensters)
        # Het geopende project is een offline kopie: de stand per laag-id, of None als er niet is vergeleken.
        self._offline_standen: dict[str, str] | None = None
        self._offline_regel = NIET_VERGELEKEN
        self._kopie_nummer = 0  # telt elke vergelijking die vervalt; een ouder antwoord raakt het paneel niet
        self._leesrecht_nummer: int | None = None  # het `_kopie_nummer` van de leesrechtcontrole die nu loopt
        self._offline_gelezen: tuple[OfflineLaag, ...] = ()  # de lagen die het paneel nu toont
        # De kopie verversen: "rust", "voorbereiden" (ophalen en leesrechten) of "verversen" (de taak loopt).
        self.kopie_ververs_stand = "rust"
        self._kopie_ververs: VerversTask | None = None
        # De laatste taak en haar GeoPackage, tot haar einde: ook als het tabblad haar losliet, schrijft ze nog even.
        self._kopie_schrijver: tuple[VerversTask, str] | None = None
        self._kopie_ververs_nummer = 0  # telt elke verversing die eindigt; een laat antwoord doet dan niets
        self._kopie_ververs_gewisseld = False  # tijdens de taak ging een ander QGIS-project open

        self.kopie_paneel = OfflinePaneel(self)
        self.uitleg = QLabel(UITLEG, self)
        self.uitleg.setWordWrap(True)
        self.inloggen = QPushButton("Inloggen", self)
        self.toegang = QPushButton("Toegang aanvragen", self)
        self.levering = QLabel(self)
        self.levering.setWordWrap(True)
        self.nieuw_project = QPushButton(NIEUW_PROJECT, self)
        self.nieuw_project.setToolTip(NIEUW_PROJECT_TIP)
        self.status = QLabel(self)
        self.boom = QTreeWidget(self)
        self.boom.setColumnCount(2)
        self.boom.setHeaderLabels(["Project", "Stand"])
        self.boom.setSelectionMode(QTreeWidget.SelectionMode.SingleSelection)
        self.boom.setRootIsDecorated(True)
        kop = self.boom.header()
        kop.setStretchLastSection(False)
        kop.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        kop.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.vernieuwen_knop = QPushButton("Vernieuwen", self)
        self.toon_gebied = QPushButton("Toon gebied", self)
        self.gebied_aanpassen = QPushButton(GEBIED_OP_WEB, self)
        self.ahn = QPushButton(AHN, self)
        self.zet_op = QPushButton(ZET_OP, self)
        self.nieuw = QLabel(self)
        self.toevoegen = QPushButton(TOEVOEGEN, self)
        self.terugzetten = QPushButton(self)
        self.loskoppelen = QPushButton(LOSKOPPELEN, self)
        self.offline = QPushButton(ov.KNOP_OFFLINE, self)
        self.offline_regel = QLabel(self)
        self.offline_regel.setWordWrap(True)
        self.offline_annuleren = QPushButton(ov.ANNULEREN, self)
        self.kies_regel = QLabel(KIES_REGEL, self)
        self.regel = QLabel(self)
        self.regel.setWordWrap(True)

        uit = QHBoxLayout()
        uit.setContentsMargins(0, 0, 0, 0)
        uit.addWidget(self.inloggen)
        uit.addWidget(self.toegang)
        uit.addStretch(1)
        self._uit = QWidget(self)
        self._uit.setLayout(uit)
        knoppen = QHBoxLayout()
        knoppen.setContentsMargins(0, 0, 0, 0)
        knoppen.addWidget(self.vernieuwen_knop)
        knoppen.addWidget(self.toon_gebied)
        knoppen.addWidget(self.gebied_aanpassen)
        knoppen.addWidget(self.ahn)
        self._knoppen = QWidget(self)
        self._knoppen.setLayout(knoppen)
        opzetten = QHBoxLayout()
        opzetten.setContentsMargins(0, 0, 0, 0)
        opzetten.addWidget(self.zet_op)
        opzetten.addWidget(self.nieuw)
        opzetten.addWidget(self.toevoegen)
        opzetten.addWidget(self.terugzetten)
        opzetten.addWidget(self.loskoppelen)
        opzetten.addStretch(1)
        offline = QHBoxLayout()  # een eigen regel: ernaast zou de knop het dock breder maken
        offline.addWidget(self.offline)
        offline.addStretch(1)
        opzetregels = QVBoxLayout()
        opzetregels.setContentsMargins(0, 0, 0, 0)
        opzetregels.addLayout(opzetten)
        opzetregels.addLayout(offline)
        self._opzetten = QWidget(self)
        self._opzetten.setLayout(opzetregels)
        voortgang = QHBoxLayout()
        voortgang.setContentsMargins(0, 0, 0, 0)
        voortgang.addWidget(self.offline_regel, 1)
        voortgang.addWidget(self.offline_annuleren)
        self._offline_rij = QWidget(self)
        self._offline_rij.setLayout(voortgang)
        bovenaan = QHBoxLayout()
        bovenaan.setContentsMargins(0, 0, 0, 0)
        bovenaan.addWidget(self.nieuw_project)
        bovenaan.addStretch(1)
        self._bovenaan = QWidget(self)
        self._bovenaan.setLayout(bovenaan)
        kolom = QVBoxLayout(self)
        kolom.addWidget(self.kopie_paneel)
        kolom.addWidget(self.uitleg)
        kolom.addWidget(self._uit)
        kolom.addWidget(self.levering)
        kolom.addWidget(self._bovenaan)
        kolom.addWidget(self.status)
        kolom.addWidget(self.boom, 1)
        kolom.addWidget(self.kies_regel)
        kolom.addWidget(self._knoppen)
        kolom.addWidget(self._opzetten)
        kolom.addWidget(self._offline_rij)
        kolom.addWidget(self.regel)

        self.inloggen.clicked.connect(lambda: inloggen())
        self.toegang.clicked.connect(lambda: self._open_url(config.REQUEST_MAILTO))
        self.vernieuwen_knop.clicked.connect(self.vernieuwen)
        self.toon_gebied.clicked.connect(self._toon_gebied)
        self.gebied_aanpassen.clicked.connect(self._gebied_aanpassen)
        self.ahn.clicked.connect(self._ahn_openen)
        self.zet_op.clicked.connect(lambda: self._zet_op())
        self.toevoegen.clicked.connect(lambda: self._zet_op())
        self.terugzetten.clicked.connect(self._terugzetten)
        self.loskoppelen.clicked.connect(self._loskoppelen)
        self.nieuw_project.clicked.connect(lambda: self._nieuw_afgeschermd(self._nieuw_project_openen))
        self.offline.clicked.connect(lambda: self._offline_afgeschermd(self._offline_voorbereiden))
        self.offline_annuleren.clicked.connect(self._offline_annuleren)
        self.kopie_paneel.ververs_gevraagd.connect(
            lambda laag_ids: self._kopie_ververs_afgeschermd(self._kopie_ververs_voorbereiden, laag_ids)
        )
        self.kopie_paneel.annuleren_gevraagd.connect(self._kopie_ververs_annuleren)
        self.boom.itemSelectionChanged.connect(self._knoppen_bijwerken)
        self.boom.currentItemChanged.connect(lambda *_: self._knoppen_bijwerken())
        self.destroyed.connect(self._beheer.sluit)
        # Een laag die de gebruiker weghaalt of toevoegt verandert wat "Toevoegen" bij een entiteit kan. Een project
        # openen geeft één signaal per laag: de timer maakt van alle signalen uit één ronde één bijwerking.
        self._lagen_timer = QTimer(self)
        self._lagen_timer.setSingleShot(True)
        self._lagen_timer.setInterval(0)
        self._lagen_timer.timeout.connect(self._lagen_bijwerken)
        QgsProject.instance().layersAdded.connect(self._lagen_gewijzigd)
        QgsProject.instance().layersRemoved.connect(self._lagen_gewijzigd)
        QgsProject.instance().cleared.connect(self._project_gewisseld)
        self._weergave_bijwerken()
        self._offline_bijwerken()
        self._knoppen_bijwerken()

    # -- sessie en laden ---------------------------------------------------------------------------------

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._geladen and self._ingelogd():
            self._geladen = True
            self.vernieuwen()
        self.ververs_als_nodig()

    def sessie_bijgewerkt(self) -> None:
        """Aanroepen als de sessie kan zijn gewijzigd: laadt bij inloggen, ruimt op bij uitloggen. Een verversing
        van het token (zelfde toestand) doet niets."""
        ingelogd = self._ingelogd()
        if ingelogd == self._was_ingelogd:
            return
        self._was_ingelogd = ingelogd
        if ingelogd:
            # Altijd laden, ook onzichtbaar: het Register heeft de ids voor "in je catalogus" nodig.
            self._geladen = True
            self.vernieuwen()
        else:
            self.annuleer()
            self._geladen = False
            self._ververs_bij_tonen = False  # uitgelogd: er is niets te verversen
            self._wissen()
            self._offline_terugzetten()
            self._in_catalogus(frozenset())
        self._weergave_bijwerken()
        self._offlineknop_bijwerken()
        self._verversknop_bijwerken()

    def vernieuwen(self) -> None:
        if not self._ingelogd():
            return
        self._ververs_bij_tonen = False
        self._volgnummer += 1
        volgnummer = self._volgnummer
        self._kopie_nummer += 1
        kopie_nummer = self._kopie_nummer
        self.bezig = True
        self._zet_status(BEZIG)
        self._regel = {}
        self.vernieuwen_knop.setEnabled(False)
        client = self._client

        def werk(task: QgsTask):
            # Buiten de hoofdthread: geen widgets aanraken.
            return catalog.projects(client), catalog.entities(client), catalog.delivery(client)

        def klaar(fout: BaseException | None, resultaat) -> None:
            self._klaar(volgnummer, kopie_nummer, fout, resultaat)

        self._beheer.start("motomo: projecten laden", werk, klaar)

    def annuleer(self) -> None:
        """Lopende taken afbreken (dock gesloten); een latere terugroep raakt het tabblad niet meer."""
        self._beheer.annuleer()  # een lopende AHN-uitsnede blijft lopen: hij is lang en eenmalig
        controle_loopt = self._leesrecht_nummer == self._kopie_nummer
        self._leesrecht_nummer = None
        if (self.bezig or controle_loopt) and is_offline(QgsProject.instance()):
            self._ververs_bij_tonen = True  # het paneel zou anders blijven staan zonder te zijn vergeleken
        self._volgnummer += 1
        self._kopie_nummer += 1
        self.bezig = False
        self.gebied_bezig = False
        self.zet_op_bezig = False
        self.controle_bezig = False
        self._controle_nummer += 1
        if self.los_stand == "schrijven":
            self._ververs_bij_tonen = True  # misschien is ze al losgekoppeld: bij het volgende tonen verversen
        self.los_stand = "rust"
        if self.nieuw_stand == "schrijven":
            self._ververs_bij_tonen = True  # misschien is het project er al: bij het volgende tonen verversen
        self.nieuw_stand = "rust"
        if self.gebied_stand == "schrijven":
            self._ververs_bij_tonen = True  # misschien is het gebied al aangepast: bij het volgende tonen verversen
        self.gebied_stand = "rust"
        self.offline_stand = "rust"  # een lopende kopie is geannuleerd en ruimt haar map zelf op
        self._offline = None
        if self.kopie_ververs_stand != "rust":
            # Een lopende taak is geannuleerd en herlaadt zelf wat al gewisseld was; zie ook `_kopie_taak_voorbij`.
            self._ververs_bij_tonen = True
            self._kopie_ververs_rust()
        if not self._projecten:
            self._geladen = False
        self._zet_status("")
        self.vernieuwen_knop.setEnabled(True)
        self._knoppen_bijwerken()

    def ververs_als_nodig(self) -> None:
        """Een loskoppeling of het vergelijken van een offline kopie werd afgebroken (dock dicht): zodra het dock weer
        zichtbaar is de stand ophalen."""
        if self._ververs_bij_tonen and self._ingelogd():
            self.vernieuwen()

    def sluit(self) -> None:
        """Bij unload: annuleren en daarna nooit meer een terugroep uitvoeren."""
        self._beheer.sluit()
        self._lagen_timer.stop()
        project = QgsProject.instance()
        for signaal, ontvanger in (
            (project.layersAdded, self._lagen_gewijzigd),
            (project.layersRemoved, self._lagen_gewijzigd),
            (project.cleared, self._project_gewisseld),
        ):
            try:
                signaal.disconnect(ontvanger)
            except (TypeError, RuntimeError):
                pass

    def _klaar(self, volgnummer: int, kopie_nummer: int, fout: BaseException | None, resultaat) -> None:
        # Op de hoofdthread. Een oudere aanvraag is ingehaald: zijn antwoord en zijn fout zijn niet meer van belang.
        if volgnummer != self._volgnummer:
            return
        self.bezig = False
        self.vernieuwen_knop.setEnabled(True)
        self._zet_status("")
        kies, self._kies_na_laden = self._kies_na_laden, None
        offline = is_offline(QgsProject.instance())
        if fout is not None or resultaat is None:  # zonder fout en zonder resultaat: de taak is afgebroken
            self._offline_terugzetten()
            # Een offline kopie werkt ook zonder verbinding: daar is dat geen fout, en het paneel zegt het al.
            if fout is not None and not (offline and geen_verbinding(fout)):
                self._melding(foutmelding(fout))
            return
        projecten, entiteiten, levering = resultaat
        self._weergeven(projecten, entiteiten, levering, kies)
        self._in_catalogus(frozenset(e.entity for e in entiteiten))
        if not offline:
            self._controleer()
        elif kopie_nummer == self._kopie_nummer and not self._kopie_wordt_geschreven():
            if self._offline_vergelijken(projecten, entiteiten):
                self._leesrecht_controleren(projecten, entiteiten, levering)

    # -- weergave ----------------------------------------------------------------------------------------

    def _weergave_bijwerken(self) -> None:
        ingelogd = self._ingelogd()
        for widget in (self.uitleg, self._uit):
            widget.setVisible(not ingelogd)
        for widget in (self.boom, self._knoppen, self._opzetten):
            widget.setVisible(ingelogd)
        nieuw = ingelogd and self._schrijven is not None
        self.nieuw_project.setVisible(nieuw)
        self._bovenaan.setVisible(nieuw)
        # Een leeg label neemt geen ruimte in.
        self.status.setVisible(ingelogd and bool(self.status.text()))
        self.levering.setVisible(ingelogd and bool(self.levering.text()))

    def _zet_status(self, tekst: str) -> None:
        self.status.setText(tekst)
        self.status.setVisible(self._ingelogd() and bool(tekst))

    def _wissen(self) -> None:
        self.boom.clear()
        self._projecten = {}
        self._entiteiten = ()
        self._nieuw = {}
        self._opnieuw = {}
        self._regel = {}
        self._bron_sleutels = {}
        self.levering.setText("")
        self._zet_status("")

    def _weergeven(
        self, projecten: Iterable[Project], entiteiten: Iterable[Entity], levering: Delivery, kies: str | None = None
    ) -> None:
        entiteiten = tuple(entiteiten)
        per_naam = {e.entity: e for e in entiteiten}
        gekozen = kies or self._gekozen_id()
        nieuw, opnieuw, regel, bron = self._nieuw, self._opnieuw, self._regel, self._bron_sleutels
        self._wissen()
        self._entiteiten = entiteiten
        self._nieuw, self._opnieuw, self._regel, self._bron_sleutels = nieuw, opnieuw, regel, bron
        self.levering.setText(levering_tekst(levering))
        for project in projecten:
            self._projecten[project.id] = project
            item = QTreeWidgetItem(self.boom, [project.name, self._projectstand(project)])
            item.setData(0, PROJECT_ID, project.id)
            if project.description:
                item.setToolTip(0, project.description)
            for naam in project.entities:
                self._entiteit_item(item, naam, per_naam.get(naam))
            item.setExpanded(True)
            if project.id == gekozen:
                self.boom.setCurrentItem(item)
        if self.boom.currentItem() is None and self.boom.topLevelItemCount() > 0:
            # De knoppen werken op het gekozen project: zonder keuze het eerste.
            self.boom.setCurrentItem(self.boom.topLevelItem(0))
        self._zet_status("" if self._projecten else GEEN_PROJECTEN)
        self._weergave_bijwerken()
        self._knoppen_bijwerken()

    def _entiteit_item(self, ouder: QTreeWidgetItem, naam: str, entiteit: Entity | None) -> None:
        item = QTreeWidgetItem(ouder, [(entiteit.title if entiteit and entiteit.title else naam), ""])
        item.setData(0, ENTITEIT, naam)
        self._stand(item, entiteit.state if entiteit else None)
        if entiteit is None:
            return
        tips = [t for t in (entiteit.source, entiteit.table, entiteit.state and entiteit.state.updated_at) if t]
        item.setToolTip(0, "\n".join(tips))
        for aspect in entiteit.aspects:
            kind = QTreeWidgetItem(item, [aspect.title or aspect.aspect, ""])
            self._stand(kind, aspect.state)

    @staticmethod
    def _stand(item: QTreeWidgetItem, state) -> None:
        tekst, soort = fill_label(state)
        item.setText(STAND_KOLOM, tekst)
        item.setToolTip(STAND_KOLOM, tekst)
        item.setForeground(STAND_KOLOM, QBrush(QColor(KLEUREN[soort])))

    # -- knoppen -----------------------------------------------------------------------------------------

    def _gekozen_id(self) -> str | None:
        items = self.boom.selectedItems() or ([self.boom.currentItem()] if self.boom.currentItem() else [])
        if not items:
            return None
        item = items[0]
        while item.parent() is not None:
            item = item.parent()
        waarde = item.data(0, PROJECT_ID)
        return waarde if isinstance(waarde, str) else None

    def _gekozen_project(self) -> Project | None:
        return self._projecten.get(self._gekozen_id() or "")

    def _knoppen_bijwerken(self) -> None:
        project = self._gekozen_project()
        nieuw = self._nieuw.get(project.id, 0) if project else 0
        opnieuw = self._opnieuw.get(project.id, ()) if project else ()
        offline = is_offline(QgsProject.instance())
        opzetbaar = not self.zet_op_bezig and not offline
        self.zet_op.setEnabled(project is not None and opzetbaar)
        self.zet_op.setToolTip(OFFLINE_TIP if offline else KIES_EERST if project is None else "")
        self.nieuw.setText(nieuwe_lagen_tekst(nieuw) if nieuw else "")
        self.nieuw.setVisible(bool(nieuw))
        self.toevoegen.setVisible(bool(nieuw))
        self.toevoegen.setEnabled(opzetbaar)
        self.toevoegen.setToolTip(OFFLINE_TIP if offline else "")
        self.terugzetten.setText(terugzetten_tekst(len(opnieuw)) if opnieuw else "")
        self.terugzetten.setVisible(bool(opnieuw))
        self.terugzetten.setEnabled(opzetbaar)
        self.terugzetten.setToolTip(OFFLINE_TIP if offline else "")
        ingelogd = self._ingelogd()
        self.kies_regel.setVisible(ingelogd and project is None and bool(self._projecten))
        regel = self._regel.get(project.id, "") if project else ""
        self.regel.setText(regel)
        self.regel.setVisible(ingelogd and bool(regel))
        self.ahn.setEnabled(project is not None and not self.ahn_bezig)
        self.nieuw_project.setEnabled(self.nieuw_stand == "rust")
        self.ahn.setToolTip(KIES_EERST if project is None else AHN_TIP)
        self._losknop_bijwerken(project)
        self._offlineknop_bijwerken()
        self._verversknop_bijwerken()
        self._entiteitknoppen_bijwerken(project)
        if project is None:
            self.toon_gebied.setEnabled(False)
            self.toon_gebied.setToolTip(KIES_EERST)
            self.gebied_aanpassen.setEnabled(False)
            self.gebied_aanpassen.setToolTip(KIES_EERST)
            return
        geen_gebied = project.area_kind == "none"
        self.toon_gebied.setEnabled(not geen_gebied and not self.gebied_bezig)
        self.toon_gebied.setToolTip(GEEN_GEBIED_TIP if geen_gebied else "")
        if self._gebied_op_web(project):
            # Zonder schrijfrecht, of het werkgebied (dat de dienst als project weigert): de pagina op motomo.nl.
            self.gebied_aanpassen.setText(GEBIED_OP_WEB)
            self.gebied_aanpassen.setEnabled(True)
            self.gebied_aanpassen.setToolTip(WERKGEBIED_TIP if project.work_area else "")
            return
        # De dienst beslist; de plugin toont de knop alleen bruikbaar waar `level` wijzigen zegt.
        self.gebied_aanpassen.setText(GEBIED_AANPASSEN)
        self.gebied_aanpassen.setEnabled(project.mag_wijzigen and self.gebied_stand == "rust")
        self.gebied_aanpassen.setToolTip(GEBIED_TIP if project.mag_wijzigen else NIET_WIJZIGEN_TIP)

    def _gebied_op_web(self, project: Project) -> bool:
        return self._schrijven is None or project.work_area

    def _lagen_gewijzigd(self, *_) -> None:
        """Alleen de timer starten: het werk volgt één keer na deze ronde van de event loop."""
        if self._ingelogd() or is_offline(QgsProject.instance()):
            self._lagen_timer.start()

    def _lagen_bijwerken(self) -> None:
        self._offline_bijwerken()
        self._offlineknop_bijwerken()
        if self._ingelogd() and self._projecten:
            self._entiteitknoppen_bijwerken(self._gekozen_project())
            self._standen_bijwerken()

    def _entiteitknoppen_bijwerken(self, project: Project | None) -> None:
        """In de standkolom van elke entiteit van het gekozen project: de knop "Toevoegen" als ze gevuld is en er nog
        niet staat, "staat al in het project" als ze er staat, anders de stand (die zegt dan waarom). Bij de andere
        projecten altijd de stand. In een offline kopie staan de knoppen uit."""
        gekozen = project.id if project is not None else None
        per_naam = {e.entity: e for e in self._entiteiten}
        aanwezig = layers.valid_keys_in(QgsProject.instance(), gekozen) if gekozen else set()
        kapot = layers.invalid_keys_in(QgsProject.instance(), gekozen) if gekozen else set()
        offline = is_offline(QgsProject.instance())
        bruikbaar = not self.zet_op_bezig and self._ingelogd() and not offline
        for i in range(self.boom.topLevelItemCount()):
            ouder = self.boom.topLevelItem(i)
            pid = ouder.data(0, PROJECT_ID)
            for j in range(ouder.childCount()):
                item = ouder.child(j)
                naam = item.data(0, ENTITEIT)
                entiteit = per_naam.get(naam)
                soort = self._entiteitsoort(pid, entiteit, aanwezig, kapot) if pid == gekozen else None
                self._zet_entiteitstand(item, naam, entiteit, soort, bruikbaar, offline)

    def _entiteitsoort(
        self, project_id: str, entiteit: Entity | None, aanwezig: set[str], kapot: set[str] = frozenset()
    ) -> str | None:
        """None (niet gevuld), "knop", "herstel", "beide" (ontbrekende én ongeldige lagen), "erin" of "geen".
        `aanwezig`: sleutels met een geldige laag;
        `kapot`: sleutels met alleen ongeldige lagen. Met een bekend .qgz: de sleutels van de lagen op de klare
        tabellen tegen die in het project, en "geen" als het .qgz er geen laag voor heeft. Zonder (nog nooit
        opgehaald): op tabel, en de knop zolang niet elke klare tabel een laag heeft. "herstel" als wat ontbreekt er
        wel staat maar niet laadt."""
        tabellen = klare_tabellen(entiteit)
        if not tabellen:
            return None
        bekend = self._bron_sleutels.get(project_id)
        if bekend is None:

            def op_tabel(sleutels: set[str]) -> set[str]:
                return {k.split("|", 1)[0] for k in sleutels if isinstance(k, str)}

            geldig, alle = op_tabel(aanwezig), op_tabel(aanwezig | set(kapot))
            if all(t in geldig for t in tabellen):
                return "erin"
            if all(t in alle for t in tabellen):
                return "herstel"
            return "beide" if op_tabel(set(kapot)) & set(tabellen) else "knop"
        sleutels = {k for t in tabellen for k in bekend.get(t, ())}
        if not sleutels:
            return "geen"
        if sleutels <= aanwezig:
            return "erin"
        if sleutels <= aanwezig | set(kapot):
            return "herstel"
        return "beide" if sleutels & set(kapot) else "knop"

    def _zet_entiteitstand(
        self,
        item: QTreeWidgetItem,
        naam: str,
        entiteit: Entity | None,
        soort: str | None,
        bruikbaar: bool,
        offline: bool,
    ) -> None:
        bestaand = self.boom.itemWidget(item, STAND_KOLOM)
        if soort in ("knop", "herstel", "beide"):
            item.setText(STAND_KOLOM, "")  # de knop staat erop; de stand blijft in de tooltip
            if not isinstance(bestaand, QPushButton):
                bestaand = QPushButton(TOEVOEGEN)
                bestaand.setAutoDefault(False)
                bestaand.clicked.connect(lambda _=False, n=naam: self._entiteit_toevoegen(n))
                self.boom.setItemWidget(item, STAND_KOLOM, bestaand)
            # Dezelfde knop; de tekst zegt wat hij doet.
            bestaand.setText(HERSTELLEN if soort == "herstel" else TOEVOEGEN)
            tip = {"herstel": HERSTEL_TIP, "beide": TOEVOEGEN_EN_HERSTEL_TIP}.get(soort, EEN_LAAG_TIP)
            bestaand.setToolTip(OFFLINE_TIP if offline else tip)
            bestaand.setEnabled(bruikbaar)
            return
        if bestaand is not None:
            self.boom.removeItemWidget(item, STAND_KOLOM)
        if soort in ("erin", "geen"):
            item.setText(STAND_KOLOM, AL_IN_PROJECT if soort == "erin" else GEEN_LAAG)
            stand = fill_label(entiteit.state if entiteit else None)[0]
            item.setToolTip(STAND_KOLOM, stand if soort == "erin" else f"{stand}. {GEEN_LAAG_TIP}")
            item.setForeground(STAND_KOLOM, QBrush(QColor(KLEUREN["stil"])))
        else:
            self._stand(item, entiteit.state if entiteit else None)

    def _projectstand(self, project: Project) -> str:
        delen = [WERKGEBIED] if project.work_area else []
        if self._nieuw.get(project.id):
            delen.append(nieuwe_lagen_tekst(self._nieuw[project.id]))
        # Apart van "nieuw": een laag die er staat maar niet laadt is niet nieuw; Zet op herstelt hem ter plekke.
        niet_geladen = len(layers.invalid_keys_in(QgsProject.instance(), project.id)) if self._ingelogd() else 0
        if niet_geladen:
            delen.append(niet_geladen_tekst(niet_geladen))
        return " · ".join(delen)

    def _standen_bijwerken(self) -> None:
        for i in range(self.boom.topLevelItemCount()):
            item = self.boom.topLevelItem(i)
            project = self._projecten.get(item.data(0, PROJECT_ID))
            if project is not None:
                item.setText(1, self._projectstand(project))

    # -- loskoppelen ------------------------------------------------------------------------------------

    def _gekozen_entiteit(self) -> str | None:
        """De naam van de gekozen entiteit (ook als een aspect eronder gekozen is); None bij een project."""
        items = self.boom.selectedItems() or ([self.boom.currentItem()] if self.boom.currentItem() else [])
        item = items[0] if items else None
        while item is not None and item.data(0, ENTITEIT) is None:
            item = item.parent()
        naam = item.data(0, ENTITEIT) if item is not None else None
        return naam if isinstance(naam, str) else None

    def _titels(self) -> dict[str, str]:
        return {e.entity: e.title for e in self._entiteiten if e.title}

    def _losknop_bijwerken(self, project: Project | None) -> None:
        entiteit = self._gekozen_entiteit() if project is not None else None
        zichtbaar = self._schrijven is not None and self._ingelogd() and entiteit is not None
        self.loskoppelen.setVisible(zichtbaar)
        if not zichtbaar:
            return
        # De dienst beslist; de plugin toont de knop alleen bruikbaar waar `level` wijzigen zegt.
        mag = project.mag_wijzigen and kan_entiteit_zijn(entiteit)
        self.loskoppelen.setEnabled(mag and self.los_stand == "rust")
        naam = self._titels().get(entiteit) or entiteit
        tip = LOSKOPPELEN_TIP.format(entiteit=naam, project=project.name)
        self.loskoppelen.setToolTip(tip if mag else NIET_WIJZIGEN_TIP)

    def _loskoppelen(self) -> None:
        """Eerst de voorvertoning (een leesroute, buiten de hoofdthread); de bevestiging volgt op haar antwoord."""
        project, entiteit = self._gekozen_project(), self._gekozen_entiteit()
        if self._schrijven is None or self.los_stand != "rust" or project is None or entiteit is None:
            return
        if not project.mag_wijzigen or not self._ingelogd():
            return
        self.los_stand = "voorvertoning"
        self._knoppen_bijwerken()
        client, pid = self._client, project.id
        self._beheer.start(
            "motomo: nagaan wat de catalogus verlaat",
            # In een tupel: QgsTask.fromFunction geeft een leeg (onwaar) resultaat niet door.
            lambda _taak: (catalog.leaving(client, pid, entiteit),),
            lambda fout, uitkomst: self._los_afgeschermd(self._na_voorvertoning, project, entiteit, fout, uitkomst),
        )

    def _na_voorvertoning(self, project: Project, entiteit: str, fout: BaseException | None, uitkomst) -> None:
        if self.los_stand != "voorvertoning":
            return
        verlaat = uitkomst[0] if isinstance(uitkomst, tuple) and len(uitkomst) == 1 else None
        if fout is None and isinstance(verlaat, tuple) and verlaat not in ((), (entiteit,)):
            # De voorvertoning noemt iets anders dan de gekozen entiteit: daarop bevestigt de gebruiker niet.
            self.los_stand = "rust"
            self._knoppen_bijwerken()
            self._melding(loskoppelen.VOORVERTONING_ONBRUIKBAAR)
            self.vernieuwen()
            return
        if fout is not None or not isinstance(verlaat, tuple):
            # Zonder voorvertoning geen bevestiging, en dus geen loskoppeling.
            self.los_stand = "rust"
            self._knoppen_bijwerken()
            zin = loskoppelen.voorvertoning_mislukt(fout) if fout is not None else loskoppelen.NIETS_LOSGEKOPPELD
            self._melding(zin)
            return
        titels = self._titels()
        tekst = loskoppelen.bevestiging(project, entiteit, verlaat, titels)
        self.los_stand = "bevestigen"
        box, los = los_venster(self, tekst)
        self.los_venster = box

        def gesloten(_code: int = 0) -> None:
            if self.los_venster is not box:
                return  # het tabblad sloot het venster (annuleren, uitloggen): niemand antwoordde
            self.los_venster = None
            gekozen = box.clickedButton() is los
            box.deleteLater()
            if not gekozen or self.los_stand != "bevestigen" or not self._ingelogd():
                self.los_stand = "rust"
                self._knoppen_bijwerken()
                return
            self._schrijf_los(project, entiteit, tekst.verlaat, titels)

        box.finished.connect(lambda code=0: self._los_afgeschermd(gesloten, code))
        box.open()

    def _los_afgeschermd(self, stap: Callable[..., None], *args) -> None:
        """Een stap van het loskoppelen vóór de DELETE de deur uit is. Gooit hij een fout, dan blijft de stand niet
        hangen: venster dicht, knop weer aan, een melding. Gelogd als typenaam: een tekst kan een token bevatten."""
        try:
            stap(*args)
        except Exception as fout:
            QgsMessageLog.logMessage(f"loskoppelen mislukt: {type(fout).__name__}", "motomo", Qgis.MessageLevel.Warning)
            self._sluit_los_venster()
            self.los_stand = "rust"
            afgeschermd(self._knoppen_bijwerken)
            afgeschermd(self._melding, loskoppelen.MISLUKT_IN_PLUGIN)

    def _sluit_los_venster(self) -> None:
        box, self.los_venster = self.los_venster, None
        if box is not None:
            box.close()
            box.deleteLater()

    def _schrijf_los(self, project: Project, entiteit: str, bevestigd: bool, titels: dict[str, str]) -> None:
        if self._schrijven is None:
            return
        self.los_stand = "schrijven"
        self._knoppen_bijwerken()
        client, pid = self._client, project.id
        # Met `confirmed` alleen als de bevestiging zei dat er iets de catalogus verlaat; anders weigert de dienst
        # (409) als dat intussen anders is, in plaats van iets weg te halen dat de gebruiker niet zag.
        aanroep = lambda: catalog.remove_entity(client, pid, entiteit, confirmed=bevestigd)  # noqa: E731
        self._schrijven.start(
            "motomo: entiteit loskoppelen",
            aanroep,
            lambda fout, _resultaat: self._losgekoppeld(project, entiteit, titels, fout),
        )

    def _losgekoppeld(
        self, project: Project, entiteit: str, titels: dict[str, str], fout: BaseException | None
    ) -> None:
        if self.los_stand != "schrijven":
            return
        self.los_stand = "rust"
        if not self._ingelogd():
            self._knoppen_bijwerken()
            return  # intussen uitgelogd: niets melden, niets verversen
        if fout is None:
            afgeschermd(self._succes, loskoppelen.gelukt_tekst(project, entiteit, titels))
        else:
            afgeschermd(self._melding, loskoppelen.weigering(fout).tekst)
        if loskoppelen.bereikte_de_dienst(fout):
            self.vernieuwen()  # de stand van de dienst, ook als de uitkomst niet bekend is
        self._knoppen_bijwerken()

    # -- nieuw project -----------------------------------------------------------------------------------------

    def _nieuw_afgeschermd(self, stap: Callable[..., None], *args) -> None:
        """Een stap van het aanmaken. Gooit hij een fout, dan blijft niets hangen: het venster dicht, de knop weer aan,
        een melding en (de POST kan weg zijn) verversen. Gelogd als typenaam: een tekst kan een token bevatten."""
        try:
            stap(*args)
        except Exception as fout:
            QgsMessageLog.logMessage(
                f"nieuw project mislukt: {type(fout).__name__}", "motomo", Qgis.MessageLevel.Warning
            )
            verstuurd = self.nieuw_stand == "schrijven"
            self._sluit_nieuw_venster()
            self.nieuw_stand = "rust"
            afgeschermd(self._knoppen_bijwerken)
            afgeschermd(self._melding, NIEUW_NA_VERSTUREN_MISLUKT if verstuurd else np.MISLUKT_IN_PLUGIN)
            if verstuurd:
                afgeschermd(self.vernieuwen)

    def _nieuw_project_openen(self) -> None:
        if self._schrijven is None or self.nieuw_stand != "rust" or not self._ingelogd():
            return
        self.nieuw_stand = "invullen"
        self._knoppen_bijwerken()
        client = self._client
        # Zoeken op naam is een leesroute (catalog:read): rechtstreeks met de client, niet via de schrijfactie, dus
        # zonder toestemmingsvenster; buiten de hoofdthread via het TaakBeheer van dit tabblad.
        zoeken = Zoeken(self._beheer, lambda term, soort: gebieden.zoek(client, term, soort))
        self.nieuw_venster = open_venster(
            lambda invoer: self._nieuw_afgeschermd(self._maak_project, invoer),
            self._open_url, links.abonnement_url(), self._kaart, self, self._nieuw_venster_dicht, zoeken
        )

    def _nieuw_venster_dicht(self, venster: NieuwProjectVenster) -> None:
        """De gebruiker sloot het venster (Annuleren, Escape) of het tabblad deed dat na de uitkomst."""
        if self.nieuw_venster is not venster:
            return
        self.nieuw_venster = None
        venster.deleteLater()
        if self.nieuw_stand == "invullen":
            self.nieuw_stand = "rust"
        self._knoppen_bijwerken()

    def _sluit_nieuw_venster(self) -> None:
        """Het tabblad annuleert (dock dicht, uitgelogd, unload): het venster gaat dicht en er gaat niets weg."""
        venster, self.nieuw_venster = self.nieuw_venster, None
        if venster is not None:
            venster.sluit_zonder_antwoord()

    def _maak_project(self, invoer: np.Invoer) -> None:
        """Het venster legde de invoer vast en toetste hem; nu de POST, via de schrijfactie (toestemming, één
        herhaling na toestemming)."""
        venster = self.nieuw_venster
        if self._schrijven is None or self.nieuw_stand != "invullen" or venster is None or not self._ingelogd():
            if venster is not None:
                venster.fout(np.MISLUKT_IN_PLUGIN)
            return
        try:
            client, lichaam = self._client, np.lichaam(invoer)
            # Pas vlak vóór `start`: een fout hiervoor laat geen stand "schrijven" achter zonder aanvraag.
            self.nieuw_stand = "schrijven"
            self._schrijven.start(
                "motomo: project maken",
                lambda: catalog.create_project(client, lichaam),
                lambda fout, project: self._nieuw_afgeschermd(self._project_gemaakt, invoer, fout, project),
            )
        except Exception as fout:
            # De aanroep is niet gestart: er is niets verstuurd, het venster blijft open en is weer te gebruiken.
            QgsMessageLog.logMessage(
                f"nieuw project niet gestart: {type(fout).__name__}", "motomo", Qgis.MessageLevel.Warning
            )
            self.nieuw_stand = "invullen"
            afgeschermd(self._knoppen_bijwerken)
            afgeschermd(venster.fout, np.MISLUKT_IN_PLUGIN)
            return
        afgeschermd(self._knoppen_bijwerken)  # de aanvraag loopt al: een fout hier mag haar niet stoppen

    def _project_gemaakt(self, invoer: np.Invoer, fout: BaseException | None, project) -> None:
        if self.nieuw_stand != "schrijven":
            return
        venster = self.nieuw_venster
        if not self._ingelogd():
            self._sluit_nieuw_venster()
            self.nieuw_stand = "rust"
            self._knoppen_bijwerken()
            return  # intussen uitgelogd: niets melden, niets verversen
        if fout is None and not isinstance(project, Project):
            fout = NietUitgevoerd(ACTIE_AFGEBROKEN)  # geen uitkomst: misschien is het project er
        if fout is None:
            self._sluit_nieuw_venster()
            self.nieuw_stand = "rust"
            self._knoppen_bijwerken()
            afgeschermd(self._succes, np.gelukt_tekst(invoer.naam, invoer.gebied))
            self._kies_na_laden = project.id
            self.vernieuwen()
            return
        uitkomst = np.weigering(fout)
        if uitkomst.onzeker or venster is None:
            self._sluit_nieuw_venster()
            self.nieuw_stand = "rust"
            self._knoppen_bijwerken()
            afgeschermd(self._melding, uitkomst.tekst)
            if np.bereikte_de_dienst(fout):
                self.vernieuwen()
            return
        # Een duidelijke weigering: er is niets aangemaakt; het venster blijft open om het te verbeteren.
        self.nieuw_stand = "invullen"
        self._knoppen_bijwerken()
        venster.fout(uitkomst.tekst, abonnement=uitkomst.abonnement)

    # -- zet op in QGIS en bijhouden ---------------------------------------------------------------------

    def _terugzetten(self) -> None:
        project = self._gekozen_project()
        if project is not None and self._opnieuw.get(project.id):
            self._zet_op(only=self._opnieuw[project.id])

    def _entiteit_toevoegen(self, naam: str) -> None:
        """ "Toevoegen" bij één entiteit van het gekozen project: dezelfde weg als Zet op, met alleen haar lagen."""
        self._zet_op(entiteit=naam)

    def _zet_op(self, only: tuple[str, ...] | None = None, entiteit: str | None = None) -> None:
        """delivery → db_login → qgis_project in een taak; daarna op de hoofdthread de auth-configuratie en de lagen.
        Met `entiteit` alleen de lagen van die entiteit (`_entiteit_opzetten`). In een offline kopie gebeurt niets."""
        project = self._gekozen_project()
        if project is None or self.zet_op_bezig or not self._ingelogd() or is_offline(QgsProject.instance()):
            return
        self.zet_op_bezig = True
        self._regel.pop(project.id, None)
        self._knoppen_bijwerken()
        client = self._client

        def werk(task: QgsTask):
            # Buiten de hoofdthread: alleen het netwerk, geen QgsProject, lagenboom of QgsAuthManager.
            levering = catalog.delivery(client)
            if levering.state == "not-delivering" or not levering.database_id:
                return levering
            login = catalog.db_login(client, levering.database_id)
            return levering.database_id, login, catalog.qgis_project(client, project.id)

        def klaar(fout: BaseException | None, resultaat) -> None:
            self.zet_op_bezig = False
            try:
                if fout is not None:
                    self._actie_mislukt(project, zet_op_foutmelding(fout))
                elif isinstance(resultaat, Delivery):
                    self._actie_mislukt(project, levering_tekst(resultaat) or LEVERING_ONBEKEND)
                elif resultaat is not None:
                    database_id, login, qgz = resultaat
                    authcfg = self._login_bewaren(project, database_id, login)
                    if authcfg is not None:
                        self._database_controleren(project, authcfg, qgz, only, entiteit)
            finally:
                self._knoppen_bijwerken()

        self._beheer.start("motomo: zet op in QGIS", werk, klaar)

    def _login_bewaren(self, project: Project, database_id: str, login) -> str | None:
        """Op de hoofdthread (QgsAuthManager): de auth-configuratie en de service. None na een fout (al gemeld)."""
        try:
            return layers.ensure_db_authcfg(login, database_id)
        except Exception as fout:  # noqa: BLE001 - elke fout wordt een melding, nooit een traceback in QGIS
            self._importfout(project, fout)
            return None

    def _database_controleren(self, project: Project, authcfg: str, qgz: bytes, only, entiteit: str | None) -> None:
        """In een taak: kan de login de database bereiken en welke tabellen staan erin (`layers.check_database`), en
        welke lagen hebben een eigen standaardstijl (`layers.read_own_defaults`). Een database die niet antwoordt
        houdt zo de taak vast en niet QGIS. Zet op blijft tot het eind bezig. De eigen stijlen laten Zet op nooit
        mislukken: gaat het lezen onverwacht fout, dan krijgen de lagen de stijl van motomo."""
        self.zet_op_bezig = True

        def werk(task: QgsTask):
            controle = layers.check_database(qgz, authcfg)
            eigen: dict[tuple[str, str], layers.OwnStyle] = {}
            leesfout = ""
            if controle is not None and controle.reachable and not task.isCanceled():
                try:
                    eigen = layers.read_own_defaults(qgz, authcfg)
                except Exception as fout:  # noqa: BLE001 - zie de docstring; alleen de soort fout gaat het logboek in
                    leesfout = type(fout).__name__
            if task.isCanceled():
                raise _Afgebroken()
            return controle, eigen, leesfout  # een tupel: een leeg resultaat komt niet door TaakBeheer

        def klaar(fout: BaseException | None, resultaat) -> None:
            self.zet_op_bezig = False
            try:
                if fout is not None:
                    # Afgebroken of onverwacht mislukt: niets laden. Laden zonder controle zou bij een dode database
                    # weer de hoofdthread vasthouden, 30 s per laag.
                    if isinstance(fout, _Afgebroken) or taak.isCanceled():
                        self._actie_mislukt(project, AFGEBROKEN)
                    else:
                        QgsMessageLog.logMessage(
                            f"Database controleren: {type(fout).__name__}", "motomo", Qgis.MessageLevel.Warning
                        )
                        self._actie_mislukt(project, ZET_OP_MISLUKT)
                    return
                controle, eigen, leesfout = resultaat
                if leesfout:
                    QgsMessageLog.logMessage(f"Eigen stijlen lezen: {leesfout}", "motomo", Qgis.MessageLevel.Warning)
                if is_offline(QgsProject.instance()):  # geopend terwijl dit liep
                    self._actie_mislukt(project, OFFLINE_NIET_TOEGEVOEGD)
                elif entiteit is None:
                    self._opzetten_in_project(project, authcfg, qgz, only, controle, eigen)
                else:
                    self._entiteit_opzetten(project, authcfg, qgz, entiteit, controle, eigen)
            finally:
                self._knoppen_bijwerken()

        taak = self._beheer.start("motomo: database controleren", werk, klaar)

    def _importfout(self, project: Project, fout: BaseException) -> None:
        if not isinstance(fout, (layers.ProjectFileError, layers.AuthStoreError)):
            QgsMessageLog.logMessage(f"Zet op in QGIS: {type(fout).__name__}", "motomo", Qgis.MessageLevel.Warning)
        self._actie_mislukt(project, zet_op_foutmelding(fout))

    def _importeer(
        self,
        project: Project,
        authcfg: str,
        qgz: bytes,
        only,
        controle: layers.DatabaseCheck | None,
        eigen: Mapping[tuple[str, str], layers.OwnStyle],
    ) -> layers.ImportResult | None:
        """Op de hoofdthread: dit raakt QgsProject en de lagenboom. None na een fout (die is dan al gemeld)."""
        try:
            with zonder_crs_van_eerste_laag(self._kaartbrug()):
                return layers.import_layers(
                    qgz,
                    QgsProject.instance(),
                    project.id,
                    project.name,
                    authcfg,
                    only,
                    entities=self._entiteiten,
                    database=controle,
                    own_styles=eigen,
                )
        except Exception as fout:  # noqa: BLE001 - elke fout wordt een melding, nooit een traceback in QGIS
            self._importfout(project, fout)
            return None

    def _opzetten_in_project(
        self,
        project: Project,
        authcfg: str,
        qgz: bytes,
        only,
        controle: layers.DatabaseCheck | None,
        eigen: Mapping[tuple[str, str], layers.OwnStyle],
    ) -> None:
        uitkomst = self._importeer(project, authcfg, qgz, only, controle, eigen)
        if uitkomst is None:
            return
        self._opnieuw[project.id] = uitkomst.offered_again
        self._nieuw.pop(project.id, None)
        self._standen_bijwerken()
        bronnen = layers.read_layers(qgz)
        self._bron_sleutels[project.id] = sleutels_per_tabel(bronnen)
        tekst = zet_op_tekst(uitkomst, {s.key: s.name for s in bronnen}, bool(uitkomst.offered_again))
        zonder = zonder_laag_tekst(self._zonder_laag(project, bronnen))
        if zonder:
            tekst = f"{tekst}. {zonder}" if not tekst.endswith(".") else f"{tekst} {zonder}"
        self._afronden(project, tekst, uitkomst)

    def _entiteit_opzetten(
        self,
        project: Project,
        authcfg: str,
        qgz: bytes,
        naam: str,
        controle: layers.DatabaseCheck | None,
        eigen: Mapping[tuple[str, str], layers.OwnStyle],
    ) -> None:
        """Alleen de lagen uit het .qgz op een gevulde tabel van deze entiteit (haar eigen tabel en gevulde
        aspecttabellen), ook als de gebruiker ze eerder weghaalde."""
        entiteit = next((e for e in self._entiteiten if e.entity == naam), None)
        titel = korte_titel(entiteit.title or naam) if entiteit is not None else naam
        try:
            bronnen = layers.read_layers(qgz)
        except layers.ProjectFileError as kapot:
            self._actie_mislukt(project, str(kapot))
            return
        self._bron_sleutels[project.id] = sleutels_per_tabel(bronnen)
        tabellen = set(klare_tabellen(entiteit))
        sleutels = tuple(s.key for s in bronnen if s.table in tabellen)
        if not sleutels:
            self._actie_mislukt(project, GEEN_LAAG_VOOR.format(titel))
            return
        weg = set(layers.removed_keys(QgsProject.instance(), project.id))
        uitkomst = self._importeer(project, authcfg, qgz, sleutels, controle, eigen)
        if uitkomst is None:
            return
        # De tellingen van Zet op bijhouden: weggehaalde lagen telden als "terugzetten", de rest als nieuw.
        toegevoegd = set(uitkomst.added)
        if project.id in self._opnieuw:
            self._opnieuw[project.id] = tuple(k for k in self._opnieuw[project.id] if k not in toegevoegd)
        if project.id in self._nieuw:
            self._nieuw[project.id] = max(0, self._nieuw[project.id] - len(toegevoegd - weg))
        self._standen_bijwerken()
        self._afronden(project, entiteit_tekst(titel, uitkomst, {s.key: s.name for s in bronnen}), uitkomst)

    def _afronden(self, project: Project, tekst: str, uitkomst: layers.ImportResult) -> None:
        if uitkomst.without_service:
            tekst = f"{tekst} {ZONDER_SERVICE_REGEL}" if tekst.endswith(".") else f"{tekst}. {ZONDER_SERVICE_REGEL}"
        self._regel[project.id] = tekst
        if mislukt(uitkomst):
            self._melding(tekst)  # er ontbreekt iets: een waarschuwing, geen succes
        else:
            self._succes(tekst)
        if uitkomst.without_service and not self._zonder_service_gemeld:
            self._zonder_service_gemeld = True  # één keer per sessie in de balk; de regel staat bij elk project
            self._melding(ZONDER_SERVICE)

    def _actie_mislukt(self, project: Project, tekst: str) -> None:
        """Een actie van de gebruiker: de uitleg in de berichtenbalk én als regel bij het project."""
        self._regel[project.id] = tekst
        self._melding(tekst)

    def _zonder_laag(self, project: Project, bronnen: list[layers.SourceLayer]) -> list[str]:
        """De titels van de entiteiten van het project waarvoor het .qgz geen laag heeft (op tabelnaam)."""
        per_naam = {e.entity: e for e in self._entiteiten}
        van_project = [per_naam[n] for n in project.entities if n in per_naam]
        return [e.title or e.entity for e in layers.entities_without_layer(bronnen, van_project)]

    def project_geopend(self) -> None:
        """Aanroepen als de gebruiker een QGIS-project opent: toon het paneel van een offline kopie en vergelijk die
        met de catalogus, of kijk of er voor een opgezet project nieuwe lagen zijn."""
        self._offline_terugzetten()
        self._nieuw = {}
        self._opnieuw = {}
        self._standen_bijwerken()
        self._knoppen_bijwerken()
        if is_offline(QgsProject.instance()):
            # Nieuwe lagen zijn aan een kopie niet toe te voegen: een zoektocht voor het vorige project vervalt.
            self._controle_nummer += 1
            self.controle_bezig = False
            self.vernieuwen()
        else:
            self._controleer()

    def project_gesloten(self) -> None:
        """Aanroepen als het QGIS-project leeg wordt: bij een nieuw project, en vóór een ander opengaat."""
        self._offline_terugzetten()
        self._knoppen_bijwerken()

    def _offline_terugzetten(self) -> None:
        """Een ander project, uitgelogd of een fout: wat er was vergeleken geldt niet meer, en een vergelijking die nog
        loopt ook niet."""
        self._kopie_nummer += 1
        self._offline_standen = None
        self._offline_regel = NIET_VERGELEKEN
        self._offline_bijwerken()

    def _offline_bijwerken(self) -> None:
        """Leest het geopende project opnieuw. Het paneel staat er alleen bij een offline kopie, met of zonder
        sessie. Terwijl de taak in het bestand schrijft blijven de rijen van de vorige keer staan; waren die er niet,
        dan komt het paneel pas na de taak. Aan het einde leest `_kopie_ververs_klaar` of `_kopie_taak_voorbij`."""
        project = QgsProject.instance()
        offline = is_offline(project)
        bezet = offline and self._kopie_wordt_geschreven()
        if not offline:
            self._offline_gelezen = ()
        elif bezet:
            self._offline_gelezen = tuple(la for la in self._offline_gelezen if project.mapLayer(la.laag_id))
        else:
            self._offline_gelezen = offline_lagen(project)
        if self._offline_gelezen or (offline and not bezet):
            self.kopie_paneel.toon(self._offline_gelezen, self._offline_standen, self._offline_regel)
            self.kopie_paneel.show()
        else:
            self.kopie_paneel.hide()
        self._verversknop_bijwerken()

    def _offline_vergelijken(
        self,
        projecten: Iterable[Project],
        entiteiten: Iterable[Entity],
        onleesbaar: Collection[tuple[str, str]] | None = None,
    ) -> bool:
        """Zet per laag de stand van de kopie tegenover de catalogus van nu; True als er is vergeleken. Kent de
        organisatie geen enkel project van de kopie, dan zegt haar catalogus er niets over. Zijn de projecten van de
        kopie onbekend, dan wordt er wel vergeleken. `onleesbaar`: paren (brontabel, geometriekolom); None als dat
        niet is nagegaan, en dan zegt het paneel dat."""
        project = QgsProject.instance()
        van_kopie = {pid for pid, _naam in offline_projecten(project) or ()}
        if onbekend_bij(projecten, van_kopie):
            self._offline_standen, self._offline_regel = None, ANDERE_ORGANISATIE
        else:
            self._offline_standen = standen(offline_lagen(project), bronnen_nu(entiteiten), onleesbaar or ())
            self._offline_regel = LEESRECHT_ONBEKEND if onleesbaar is None else VERGELEKEN
        self._offline_bijwerken()
        return self._offline_standen is not None

    def _leesrecht_controleren(
        self, projecten: Iterable[Project], entiteiten: Iterable[Entity], levering: Delivery
    ) -> None:
        """Na de vergelijking: vraagt de database welke tabellen van de kopie het lid nog mag lezen en vergelijkt dan
        opnieuw. Lukt dat niet, dan blijft de vergelijking met de catalogus staan, zonder melding."""
        database_id = levering.database_id
        tabellen = brontabellen(offline_lagen(QgsProject.instance()))
        if levering.state == "not-delivering" or not database_id or not tabellen:
            return
        nummer, client = self._kopie_nummer, self._client
        self._leesrecht_nummer = nummer

        def ingehaald() -> bool:
            return nummer != self._kopie_nummer or self._beheer.gesloten

        def einde() -> None:
            if self._leesrecht_nummer == nummer:  # niet dat van een nieuwere controle
                self._leesrecht_nummer = None

        def daarna(stap: Callable[..., None]) -> Callable[[BaseException | None, object], None]:
            def klaar(fout: BaseException | None, resultaat) -> None:
                if ingehaald():
                    einde()
                    return
                try:
                    if fout is not None:
                        raise fout
                    stap(resultaat)
                except Exception as mislukt:  # noqa: BLE001 - alleen de soort fout: de tekst kan het wachtwoord bevatten
                    if not ingehaald():
                        QgsMessageLog.logMessage(
                            f"Leesrecht nagaan: {type(mislukt).__name__}", "motomo", Qgis.MessageLevel.Warning
                        )
                    einde()

            return klaar

        def lezen(login: catalog.DbLogin) -> None:
            # Kan het venster voor het hoofdwachtwoord openen; daarbinnen kan het project of de plugin sluiten.
            authcfg = layers.ensure_db_authcfg(login, database_id)
            if ingehaald():
                einde()
                return
            service = tls.service_for(authcfg)
            if service is None:
                raise KopieFout(ov.GEEN_SERVICE)
            self._beheer.start(
                "motomo: leesrechten nagaan",
                # In een tupel: QgsTask.fromFunction geeft een leeg (onwaar) resultaat niet door.
                lambda _taak: (leesbaar(tabellen, authcfg, service, login),),
                daarna(vergelijken),
            )

        def vergelijken(redenen: tuple[Collection[tuple[str, str]]]) -> None:
            einde()
            self._offline_vergelijken(projecten, entiteiten, redenen[0])

        self._beheer.start(
            "motomo: databaselogin ophalen", lambda _taak: catalog.db_login(client, database_id), daarna(lezen)
        )

    def _controleer(self) -> None:
        """Haalt het .qgz op van elk project dat in het open QGIS-project staat en telt de nieuwe lagen; voegt niets
        toe."""
        if not self._ingelogd() or not self._projecten:
            return
        opgezet = layers.project_ids_in(QgsProject.instance())
        ids = [pid for pid in self._projecten if pid in opgezet]
        if not ids:
            return
        self._controle_nummer += 1
        nummer = self._controle_nummer
        self.controle_bezig = True
        client = self._client

        def werk(task: QgsTask):
            uit = []
            for pid in ids:
                try:
                    uit.append((pid, catalog.qgis_project(client, pid), None))
                except (ApiError, NotLoggedIn) as fout:
                    uit.append((pid, None, fout))
            return uit

        def klaar(fout: BaseException | None, resultaat) -> None:
            if nummer != self._controle_nummer:
                return
            self.controle_bezig = False
            # Stil controleren: een weigering komt als regel bij het project, niet in de berichtenbalk.
            if fout is not None:
                for pid in ids:
                    self._regel[pid] = zet_op_foutmelding(fout)
            for pid, qgz, fout_project in resultaat or ():
                if fout_project is not None:
                    self._regel[pid] = zet_op_foutmelding(fout_project)
                    continue
                try:
                    ontbrekend = layers.missing_layers(qgz, QgsProject.instance(), pid)
                except layers.ProjectFileError as kapot:
                    self._regel[pid] = str(kapot)
                    continue
                weg = set(layers.removed_keys(QgsProject.instance(), pid))
                self._nieuw[pid] = len([s for s in ontbrekend if s.key not in weg])
                self._bron_sleutels[pid] = sleutels_per_tabel(layers.read_layers(qgz))
            self._standen_bijwerken()
            self._knoppen_bijwerken()

        self._beheer.start("motomo: nieuwe lagen zoeken", werk, klaar)

    # -- AHN ---------------------------------------------------------------------------------------------

    def _ahn_openen(self) -> None:
        project = self._gekozen_project()
        if project is None or self.ahn_bezig or not self._ingelogd():
            return
        dialoog = AhnDialog(project.name, project.area_kind != "none", standaard_map(), self)
        dialoog.gevraagd.connect(lambda keuze: self._ahn_starten(project, dialoog, keuze))
        dialoog.rejected.connect(lambda: self._ahn_venster_dicht(dialoog))
        dialoog.show()

    def _ahn_starten(self, project: Project, dialoog: AhnDialog, keuze: AhnKeuze) -> None:
        if self.ahn_bezig:
            return
        if not keuze.map:
            dialoog.toon_fout(MAP_ONTBREEKT)
            return
        if keuze.gebied == "kaartbeeld":
            bbox = self._kaartbeeld()
            if bbox is None:
                dialoog.toon_fout(KAARTBEELD_ONBEKEND)
                return
            gebied: dict = {"bbox": bbox}
        else:
            gebied = {"project_id": project.id}
        taak = AhnTask(self._client, variant=keuze.variant, step_m=keuze.step_m, folder=keuze.map, **gebied)
        self.ahn_bezig = True
        self._ahn_aangenomen = False
        self._ahn = (project, dialoog, taak, keuze)
        self._regel.pop(project.id, None)
        dialoog.zet_bezig(True)
        taak.aangevraagd.connect(self._ahn_aangevraagd)
        self._beheer.start_taak(taak, self._ahn_klaar, blijft_bij_annuleer=True)
        self._knoppen_bijwerken()

    def _ahn_venster_dicht(self, dialoog: AhnDialog) -> None:
        # Alleen het sluiten tijdens het aanvragen breekt af; daarna loopt de taak door op de achtergrond.
        if self._ahn is not None and self._ahn[1] is dialoog and not self._ahn_aangenomen:
            self._ahn[2].cancel()

    def _ahn_aangevraagd(self, cutout: Cutout) -> None:
        # Op de hoofdthread (een signaal van de taak): de dienst heeft de aanvraag aangenomen.
        if self._ahn is None:
            return
        project, dialoog, _taak, keuze = self._ahn
        self._ahn_aangenomen = True
        schatting = f"{cutout.estimated_gb:g}".replace(".", ",")
        tekst = (
            f"{laagnaam(keuze.variant, keuze.step_m)} aangevraagd (naar schatting {schatting} GB); "
            "hij verschijnt zodra hij klaar is."
        )
        self._regel[project.id] = tekst
        dialoog.accept()
        dialoog.deleteLater()
        self._succes(tekst)
        self._knoppen_bijwerken()

    def _ahn_klaar(self, fout: BaseException | None, pad) -> None:
        lopend, self._ahn = self._ahn, None
        self.ahn_bezig = False
        try:
            if lopend is None:
                return
            project, dialoog, _taak, keuze = lopend
            naam = laagnaam(keuze.variant, keuze.step_m)
            if fout is not None:
                tekst = ahn_foutmelding(fout, keuze)
                if not isinstance(fout, (ApiError, NotLoggedIn, UitsnedeFout)):
                    QgsMessageLog.logMessage(
                        f"AHN-uitsnede: {type(fout).__name__}", "motomo", Qgis.MessageLevel.Warning
                    )
                self._actie_mislukt(project, tekst)
                if not self._ahn_aangenomen:
                    dialoog.zet_bezig(False)
                    dialoog.toon_fout(tekst)
            elif pad is not None:
                tekst = f"{naam} toegevoegd: {pad.name}"
                self._regel[project.id] = tekst
                self._succes(tekst)
            elif not self._ahn_aangenomen:  # geannuleerd tijdens het aanvragen
                dialoog.zet_bezig(False)
        finally:
            self._knoppen_bijwerken()

    # -- offline kopie verversen --------------------------------------------------------------------------

    def _kopie_wordt_geschreven(self) -> bool:
        """Schrijft een taak nu in een GeoPackage van het geopende project? Lees het dan niet: op de hoofdthread kan
        dat seconden wachten, en dan mislukken."""
        return self._kopie_taak_loopt() and gebruikt(QgsProject.instance(), self._kopie_schrijver[1])

    def _kopie_taak_loopt(self) -> bool:
        return self._kopie_schrijver is not None and self._kopie_schrijver[0] in self._beheer.taken

    def _verversbaar(self) -> tuple[str, frozenset[str]]:
        """(waarom de knop uit staat of leeg, de laag-id's die per laag ververst kunnen worden)."""
        standen_nu = self._offline_standen
        if not self._ingelogd():
            return op.TIP_GEEN_SESSIE, frozenset()
        if self.kopie_ververs_stand != "rust" or self._kopie_taak_loopt():  # geen tweede taak ernaast
            return op.TIP_BEZIG, frozenset()
        if standen_nu is None:
            return op.TIP_NIET_VERGELEKEN, frozenset()
        per_laag = {laag.laag_id: standen_nu.get(laag.laag_id) for laag in self._offline_gelezen if laag.kopie}
        reden = "" if VEROUDERD in per_laag.values() else op.TIP_NIETS_VEROUDERD
        return reden, frozenset(laag_id for laag_id, stand in per_laag.items() if stand != NIET_BESCHIKBAAR)

    def _verversknop_bijwerken(self) -> None:
        self.kopie_paneel.zet_verversen(*self._verversbaar())

    def _kopie_ververs_rust(self) -> None:
        self.kopie_ververs_stand = "rust"
        self._kopie_ververs = None
        self._kopie_ververs_gewisseld = False
        self._kopie_ververs_nummer += 1
        self.kopie_paneel.zet_bezig(None)
        self._verversknop_bijwerken()

    def _kopie_ververs_afgeschermd(self, stap: Callable[..., None], *args) -> None:
        """Een stap vóór de taak begint. Een fout stopt het verversen met een melding; was het intussen al gestopt, dan
        komt alleen de soort fout in het logboek."""
        nummer = self._kopie_ververs_nummer
        try:
            stap(*args)
        except Exception as fout:  # noqa: BLE001 - elke fout wordt een melding, nooit een traceback in QGIS
            if nummer == self._kopie_ververs_nummer:
                self._kopie_ververs_gestopt(fout)
            else:
                QgsMessageLog.logMessage(
                    f"{OFFLINE_VERVERSEN.logboek}: {type(fout).__name__}", "motomo", Qgis.MessageLevel.Warning
                )

    def _kopie_ververs_gestopt(self, fout: BaseException) -> None:
        self._kopie_ververs_rust()
        afgeschermd(self._melding, fouttekst(fout, OFFLINE_VERVERSEN))

    def _kopie_ververs_voorbereiden(self, laag_ids: tuple[str, ...] | None) -> None:
        """Haalt de stand van nu op; het paneel kan verouderd zijn. `laag_ids` is None voor de knop. Het verzoek komt
        uitgesteld, dus kan het hier nog wel?"""
        project = QgsProject.instance()
        reden, per_laag = self._verversbaar()
        kan = not reden if laag_ids is None else per_laag.issuperset(laag_ids)
        if not kan or not is_offline(project):
            return
        self.kopie_ververs_stand = "voorbereiden"
        self.kopie_paneel.zet_bezig(op.VOORBEREIDEN, annuleerbaar=False)
        self._verversknop_bijwerken()
        nummer, client = self._kopie_ververs_nummer, self._client
        van_kopie = {pid for pid, _naam in offline_projecten(project) or ()}
        van_lagen = {str(kandidaat.project_id) for kandidaat in kandidaten(project)}
        self._beheer.start(
            "motomo: verversen voorbereiden",
            lambda _taak: haal_kopie_op(client, van_kopie, van_lagen),
            lambda fout, opgehaald: self._kopie_ververs_afgeschermd(
                self._kopie_ververs_controleren, nummer, laag_ids, fout, opgehaald
            ),
        )

    def _kopie_ververs_controleren(
        self, nummer: int, laag_ids: tuple[str, ...] | None, fout: BaseException | None, opgehaald: _Opgehaald
    ) -> None:
        """Op de hoofdthread de auth-configuratie en een eerste plan; in een taak welke tabellen de login mag lezen."""
        if nummer != self._kopie_ververs_nummer:
            return
        if fout is not None:
            raise fout
        login = opgehaald.login
        # Kan het venster voor het hoofdwachtwoord openen; daarbinnen kan alles veranderen.
        authcfg = layers.ensure_db_authcfg(login, opgehaald.database_id)
        if nummer != self._kopie_ververs_nummer:
            return
        service = tls.service_for(authcfg)
        if service is None:
            raise KopieFout(op.GEEN_SERVICE_VERVERSEN)
        verversing = self._kopie_ververs_plan(laag_ids, opgehaald, {})
        if not verversing.tabellen:
            self._kopie_ververs_klaar(verversing, None, None)
            return
        self._beheer.start(
            "motomo: leesrechten nagaan",
            # In een tupel: QgsTask.fromFunction geeft een leeg (onwaar) resultaat niet door.
            lambda _taak: (leesbaar(verversing.tabellen, authcfg, service, login),),
            lambda fout, redenen: self._kopie_ververs_afgeschermd(
                self._kopie_ververs_starten, nummer, laag_ids, opgehaald, service, fout, redenen
            ),
        )

    def _kopie_ververs_plan(
        self, laag_ids: tuple[str, ...] | None, opgehaald: _Opgehaald, onleesbaar: Mapping[tuple[str, str], str]
    ) -> _Verversing:
        """Leest het geopende project en zijn GeoPackage en kiest wat er ververst wordt. `onleesbaar` geeft per paar
        (brontabel, geometriekolom) waarom de login het niet kan kopiëren."""
        project = QgsProject.instance()
        bestand = kopie_bestand(project)
        # `verversplan` neemt het bestand van de eerste: de lagen in het bestand van de kopie voorop.
        lagen = sorted(kandidaten(project), key=lambda k: k.gpkg != bestand)
        gelezen = {k.laag_id: OfflineLaag(k.laag_id, k.naam, k.kopie) for k in lagen}
        gpkg = lagen[0].gpkg if lagen else ""
        tabel_van = {
            k.laag_id: gpkg_tabel(k.kopie.brontabel, k.kopie.geometriekolom)
            for k in lagen
            if k.kopie is not None and k.gpkg == gpkg
        }
        nu = standen(gelezen.values(), bronnen_nu(opgehaald.entiteiten))
        weggehaald = {pid: layers.removed_keys(project, pid) for pid in opgehaald.bronlagen}
        plan = verversplan(lagen, nu, opgehaald.bronlagen, weggehaald, laag_ids)
        if laag_ids is not None:
            # De andere lagen op de gekozen tabel verversen mee: ook hun redenen horen in de melding.
            gekozen = {tabel_van[laag_id] for laag_id in plan.laag_ids}
            erbij = [laag_id for laag_id, tabel in tabel_van.items() if tabel in gekozen]
            plan = verversplan(lagen, nu, opgehaald.bronlagen, weggehaald, {*laag_ids, *erbij})
        tabellen, overgeslagen = [], list(plan.overgeslagen)
        for tabel in brontabellen(gelezen[laag_id] for laag_id in plan.laag_ids):
            reden = onleesbaar.get((tabel.tabel, tabel.geometriekolom))
            if reden is None and in_bewerking(project, gpkg, tabel.gpkg_tabel):
                reden = REDEN_IN_BEWERKING  # `verversplan` kent alleen de lagen van motomo
            if reden is None:
                tabellen.append(tabel)
            else:
                overgeslagen += [Overgeslagen(laag_id, gelezen[laag_id].naam, reden) for laag_id in tabel.laag_ids]
        over = {laag_id for tabel in tabellen for laag_id in tabel.laag_ids}
        niet_mee = {laag.laag_id for laag in overgeslagen}
        op_tabel, namen = {}, {}
        for naam in (tabel.gpkg_tabel for tabel in tabellen):
            van_motomo = [k for k in lagen if tabel_van.get(k.laag_id) == naam]
            # Ook de eigen lagen van het lid op deze tabel: die krijgen dezelfde nieuwe inhoud.
            eigen = [laag for laag in lagen_op(project, gpkg, (naam,)) if laag.id() not in tabel_van]
            eigen = [(laag.name(), laag.subsetString()) for laag in eigen]
            op_tabel[naam] = (*((k.naam, k.filter) for k in van_motomo), *eigen)
            namen[naam] = (*(k.naam for k in van_motomo if k.laag_id not in niet_mee), *(n for n, _filter in eigen))
        plan = replace(
            plan,
            laag_ids=tuple(laag_id for laag_id in plan.laag_ids if laag_id in over),
            overgeslagen=tuple(overgeslagen),
        )
        return _Verversing(plan, gpkg, tuple(tabellen), op_tabel, namen, tabel_van)

    def _kopie_ververs_starten(
        self,
        nummer: int,
        laag_ids: tuple[str, ...] | None,
        opgehaald: _Opgehaald,
        service: str,
        fout: BaseException | None,
        redenen: tuple[Mapping[tuple[str, str], str]],
    ) -> None:
        if nummer != self._kopie_ververs_nummer:
            return
        if fout is not None:
            raise fout
        # Opnieuw: intussen kan het lid een laag hebben weggehaald of in bewerking gezet.
        verversing = self._kopie_ververs_plan(laag_ids, opgehaald, redenen[0])
        if not verversing.tabellen:
            self._kopie_ververs_klaar(verversing, None, None)
            return
        client = self._client
        taak = VerversTask(
            verversing.tabellen,
            verversing.gpkg,
            {tabel: tuple(f for _naam, f in op_tabel if f) for tabel, op_tabel in verversing.op_tabel.items()},
            opgehaald.login,
            service,
            lambda: bijgewerkt_per_tabel(client),
        )
        taak.tabel_begonnen.connect(self._kopie_ververs_voortgang)
        # In de wachtrij: een taak die nog niet begonnen was, meldt haar einde al binnen `cancel()`.
        for einde in (taak.taskCompleted, taak.taskTerminated):
            einde.connect(self._kopie_taak_voorbij, Qt.ConnectionType.QueuedConnection)
        self._kopie_nummer += 1  # een vergelijking die nog loopt leest het bestand niet meer
        self._kopie_ververs = taak
        self._kopie_schrijver = (taak, verversing.gpkg)
        self.kopie_ververs_stand = "verversen"
        self.kopie_paneel.zet_bezig(op.VOORBEREIDEN)
        self._beheer.start_taak(
            taak,
            lambda fout, uitkomst: self._kopie_ververs_klaar(verversing, fout, uitkomst),
            blijft_bij_annuleer=False,
        )
        self._verversknop_bijwerken()

    def _kopie_ververs_voortgang(self, nummer: int, totaal: int, tabel: str) -> None:
        # Op de hoofdthread (een signaal van de taak); na Annuleren blijft de regel dat zeggen.
        if self._kopie_ververs is not None and self.kopie_paneel.annuleren.isEnabled():
            self.kopie_paneel.zet_bezig(ov.TABEL_REGEL.format(nummer=nummer, totaal=totaal, tabel=tabel))

    def _kopie_ververs_annuleren(self) -> None:
        """Binnen de klik: hier niets dat events verwerkt. Eerst de regel: een taak die nog niet begonnen was, meldt
        zich al tijdens `cancel()` af."""
        if self._kopie_ververs is None:
            return
        self.kopie_paneel.zet_bezig(ov.WORDT_GEANNULEERD, annuleerbaar=False)
        self._kopie_ververs.cancel()

    def _kopie_ververs_klaar(self, verversing: _Verversing, fout: KopieFout | None, uitkomst: Uitkomst | None) -> None:
        """Eén melding, en dan vergelijkt het paneel opnieuw. `uitkomst` is None als er geen taak nodig was."""
        gewisseld = self._kopie_ververs_gewisseld
        self._kopie_ververs_rust()
        if gewisseld:  # het paneel is al van het andere project; was dat hetzelfde, dan leest `_kopie_taak_voorbij`
            self._melding(op.PROJECT_GEWISSELD)
            return
        self._kopie_schrijver = None
        afgeschermd(self._kopie_ververs_melden, verversing, fout, uitkomst)
        self._offline_terugzetten()
        self.vernieuwen()

    def _kopie_taak_voorbij(self) -> None:
        """Na het einde van elke taak. Was het tabblad haar al kwijt (dock dicht, uitgelogd, project gewisseld), dan
        leest het paneel nu pas weer, als het geopende project dat bestand nog gebruikt."""
        schrijver, self._kopie_schrijver = self._kopie_schrijver, None
        if schrijver is None or self._beheer.gesloten:
            return
        if gebruikt(QgsProject.instance(), schrijver[1]):
            self._offline_terugzetten()
            if self.isVisible():
                self.vernieuwen()
            else:
                self._ververs_bij_tonen = self._ververs_bij_tonen or self._ingelogd()
        self._verversknop_bijwerken()

    def _kopie_ververs_melden(self, verversing: _Verversing, fout: KopieFout | None, uitkomst: Uitkomst | None) -> None:
        ververst = {kopie.gpkg_tabel for kopie in uitkomst.ververst} if uitkomst else set()
        toont_nieuw, overgeslagen = [], []
        for laag in verversing.plan.overgeslagen:
            nieuw = verversing.tabel_van.get(laag.laag_id) in ververst  # via een andere laag op dezelfde tabel
            (toont_nieuw if nieuw else overgeslagen).append(laag)
        kapotte_filters = uitkomst.kapotte_filters if uitkomst else ()
        kapot = {
            tabel: [naam for naam, filter_ in op_tabel if (tabel, filter_) in kapotte_filters]
            for tabel, op_tabel in verversing.op_tabel.items()
        }
        plan = replace(verversing.plan, overgeslagen=tuple(overgeslagen))
        tekst = op.uitkomst_tekst(plan, uitkomst, verversing.namen, toont_nieuw, kapot)
        if fout is not None:
            # Of er echt niets ververst is, zegt de tekst van de fout zelf.
            tekst = fout.tekst if tekst == op.NIETS_VERVERST else f"{fout.tekst} {tekst}"
        meld = self._succes if ververst and fout is None else self._melding
        meld(html.escape(tekst, quote=False))  # de berichtenbalk leest HTML; de laagnamen komen van de gebruiker

    # -- offline map -------------------------------------------------------------------------------------

    def _offlineknop_bijwerken(self) -> None:
        """De knop volgt het geopende QGIS-project, niet het gekozen project in de boom."""
        rust = self.offline_stand == "rust"
        if is_offline(QgsProject.instance()):
            reden = OFFLINE_TIP
        elif not self._ingelogd():
            reden = ov.TIP_GEEN_SESSIE
        elif not rust:
            reden = ov.TIP_BEZIG
        elif not heeft_motomo_lagen(QgsProject.instance()):
            reden = ov.TIP_GEEN_LAGEN
        else:
            reden = ""
        self.offline.setEnabled(not reden)
        self.offline.setToolTip(reden or ov.TIP_OFFLINE)
        self._offline_rij.setVisible(self.offline_stand in ("voorbereiden", "kopieren"))
        self.offline_annuleren.setVisible(self.offline_stand == "kopieren")

    def _offline_afgeschermd(self, stap: Callable[..., None], *args) -> None:
        """Een stap van de offline map vóór de kopie begint. Gooit hij een fout, dan blijft niets hangen: venster dicht,
        knop weer aan, een melding. Gelogd als typenaam: een tekst kan het wachtwoord bevatten."""
        try:
            stap(*args)
        except Exception as fout:  # noqa: BLE001 - elke fout wordt een melding, nooit een traceback in QGIS
            self._offline_gestopt(fout)

    def _offline_gestopt(self, fout: BaseException) -> None:
        self.offline_stand = "rust"
        self._offline = None
        self._sluit_offline_vensters()
        afgeschermd(self._knoppen_bijwerken)
        afgeschermd(self._melding, fouttekst(fout, OFFLINE_MAKEN))

    def _offline_voorbereiden(self) -> None:
        """Eerst de databaselogin, zoals Zet op, met de projecten en entiteiten van nu: het tabblad kan nog laden
        of zijn laden kan mislukt zijn. Daarna `_offline_controleren`."""
        project = QgsProject.instance()
        if self.offline_stand != "rust" or not self._ingelogd() or not heeft_motomo_lagen(project):
            return
        if is_offline(project):
            return
        self.offline_stand = "voorbereiden"
        self._offline_nummer += 1
        nummer, client = self._offline_nummer, self._client
        self.offline_regel.setText(ov.CONTROLEREN)
        self._offlineknop_bijwerken()

        def werk(task: QgsTask):
            levering = catalog.delivery(client)
            if levering.state == "not-delivering" or not levering.database_id:
                return levering
            login = catalog.db_login(client, levering.database_id)
            return levering.database_id, login, catalog.projects(client), catalog.entities(client)

        self._beheer.start(
            "motomo: offline map voorbereiden",
            werk,
            lambda fout, uitkomst: self._offline_afgeschermd(self._offline_controleren, nummer, fout, uitkomst),
        )

    def _offline_controleren(self, nummer: int, fout: BaseException | None, uitkomst) -> None:
        """Op de hoofdthread de auth-configuratie en de inventaris; in een taak welke tabellen de login mag lezen."""
        if nummer != self._offline_nummer:
            return
        if fout is not None:
            raise fout
        if isinstance(uitkomst, Delivery):
            raise KopieFout(levering_tekst(uitkomst) or LEVERING_ONBEKEND)
        database_id, login, projecten, entiteiten = uitkomst
        authcfg = layers.ensure_db_authcfg(login, database_id)
        service = tls.service_for(authcfg)
        if service is None:
            raise KopieFout(ov.GEEN_SERVICE)
        inv = inventaris(
            QgsProject.instance(),
            entiteiten,
            {project.id: project.name for project in projecten},
            bij_login=lambda laag: layers.bij_login(laag.source(), login, authcfg, service),
        )

        def klaar(fout: BaseException | None, redenen) -> None:
            self._offline_afgeschermd(self._offline_tonen, nummer, inv, login, service, fout, redenen)

        if not inv.mee:  # niets om na te gaan: het venster zegt per laag waarom die niet mee kan
            klaar(None, ({},))
            return
        self._beheer.start(
            "motomo: leesrechten nagaan",
            # In een tupel: QgsTask.fromFunction geeft een leeg (onwaar) resultaat niet door.
            lambda _taak: (leesbaar(inv.mee, authcfg, service, login),),
            klaar,
        )

    def _offline_tonen(
        self, nummer: int, inv: Inventaris, login: catalog.DbLogin, service: str, fout: BaseException | None, redenen
    ) -> None:
        if nummer != self._offline_nummer:
            return
        if fout is not None:
            raise fout
        inv = zonder(inv, redenen[0])
        venster = ov.OfflineVenster(inv, standaard_map(), self)
        venster.setModal(True)  # het QGIS-project verandert niet terwijl het overzicht openstaat
        venster.gevraagd.connect(
            lambda: self._offline_afgeschermd(self._offline_starten, venster, inv, login, service)
        )
        venster.rejected.connect(lambda: self._offline_venster_dicht(venster))
        self.offline_venster = venster
        self.offline_stand = "kiezen"
        self._offlineknop_bijwerken()
        venster.show()

    def _offline_venster_dicht(self, venster: ov.OfflineVenster) -> None:
        if self.offline_venster is not venster:
            return
        self._sluit_offline_vensters()
        self.offline_stand = "rust"
        self._offlineknop_bijwerken()

    def _sluit_offline_vensters(self) -> None:
        vensters = (self.offline_venster, self.offline_vraag)
        self.offline_venster = self.offline_vraag = None  # eerst leeg: sluiten telt dan niet als een antwoord
        for venster in vensters:
            if venster is not None and not sip.isdeleted(venster):
                venster.close()
                venster.deleteLater()

    def _offline_starten(
        self, venster: ov.OfflineVenster, inv: Inventaris, login: catalog.DbLogin, service: str
    ) -> None:
        if self.offline_stand != "kiezen" or self.offline_venster is not venster:
            return
        project = QgsProject.instance()
        doel = paden(venster.gekozen_map(), project.title() or project.baseName())
        if os.path.lexists(doel.map):
            venster.toon_fout(ov.MAP_BESTAAT)
            return
        self._sluit_offline_vensters()
        client = self._client
        taak = OfflineKopieTask(inv.mee, doel, login, service, lambda: bijgewerkt_per_tabel(client))
        taak.tabel_begonnen.connect(self._offline_voortgang)
        self._offline = (taak, doel, inv)
        self._offline_gewisseld = False
        self.offline_stand = "kopieren"
        self.offline_regel.setText(ov.BEGINNEN)
        self.offline_annuleren.setEnabled(True)
        self._offlineknop_bijwerken()
        self._beheer.start_taak(taak, self._offline_klaar, blijft_bij_annuleer=False)

    def _offline_voortgang(self, nummer: int, totaal: int, tabel: str) -> None:
        # Op de hoofdthread (een signaal van de taak); na Annuleren blijft de regel dat zeggen.
        if self._offline is not None and self.offline_annuleren.isEnabled():
            self.offline_regel.setText(ov.TABEL_REGEL.format(nummer=nummer, totaal=totaal, tabel=tabel))

    def _offline_annuleren(self) -> None:
        if self._offline is None:
            return
        self.offline_annuleren.setEnabled(False)
        self.offline_regel.setText(ov.WORDT_GEANNULEERD)
        self._offline[0].cancel()

    def _project_gewisseld(self) -> None:
        """Het QGIS-project is gesloten of een ander gaat open: de offline map, of het verversen ervan, hoort bij het
        vorige en stopt."""
        if self._kopie_ververs is not None:
            self._kopie_ververs_gewisseld = True
            self._kopie_ververs_annuleren()  # `_kopie_ververs_klaar` meldt het
        elif self.kopie_ververs_stand != "rust":
            self._kopie_ververs_gestopt(KopieFout(op.PROJECT_GEWISSELD))
        if self.offline_stand == "rust":
            return
        if self._offline is not None:
            self._offline_gewisseld = True
            self._offline_annuleren()  # `_offline_klaar` meldt het
            return
        self._offline_nummer += 1
        self._offline_gestopt(KopieFout(ov.PROJECT_GEWISSELD))

    def _offline_klaar(self, fout: KopieFout | None, gekopieerd: tuple[Gekopieerd, ...] | None) -> None:
        lopend, self._offline = self._offline, None
        self.offline_stand = "rust"
        try:
            if lopend is None:
                return
            _taak, doel, inv = lopend
            if fout is not None:
                self._melding(fouttekst(fout, OFFLINE_MAKEN))
            elif gekopieerd is not None:
                self._offline_afronden(doel, inv, gekopieerd)
            elif self._offline_gewisseld:
                self._melding(ov.PROJECT_GEWISSELD)
        finally:
            self._knoppen_bijwerken()

    def _offline_afronden(self, doel: Paden, inv: Inventaris, gekopieerd: tuple[Gekopieerd, ...]) -> None:
        """Op de hoofdthread: het offline project naast het GeoPackage, de melding en de vraag om het te openen."""
        try:
            erbij = schrijf_offline_project(QgsProject.instance(), doel, gekopieerd, inv)
        except Exception as fout:  # noqa: BLE001 - elke fout wordt een melding, nooit een traceback in QGIS
            ruim_map_op(doel.map)
            self._melding(fouttekst(fout, OFFLINE_MAKEN))
            return
        niet_mee: tuple[NietMee, ...] = (*inv.niet_mee, *erbij)
        # De berichtenbalk leest HTML; de laagnamen en het pad komen van de gebruiker.
        self._succes(html.escape(ov.klaar_tekst(doel, gekopieerd, niet_mee), quote=False))
        vraag = ov.OpenenVraag(niet_mee, self)
        vraag.finished.connect(lambda _code=0: self._offline_beantwoord(vraag, doel))
        self.offline_vraag = vraag
        vraag.open()

    def _offline_beantwoord(self, vraag: ov.OpenenVraag, doel: Paden) -> None:
        if self.offline_vraag is not vraag:
            return  # het tabblad sloot de vraag: niemand antwoordde
        openen = vraag.clickedButton() is vraag.openen
        self.offline_vraag = None
        vraag.deleteLater()
        if openen:
            # Pas na de klik: een project openen verwerkt events, en dan ruimt Qt de vraag op terwijl zij haar eigen
            # klik nog afhandelt. QGIS loopt daarop vast.
            QTimer.singleShot(0, lambda: self._open_project(doel.qgz))

    def _gebied_aanpassen(self) -> None:
        project = self._gekozen_project()
        if project is None:
            return
        if self._gebied_op_web(project):
            self._open_url(project_url(project.id))
            return
        self._gebied_afgeschermd(self._gebied_venster_openen, project)

    # -- gebied aanpassen --------------------------------------------------------------------------------------

    def _gebied_afgeschermd(self, stap: Callable[..., None], *args) -> None:
        """Een stap van het gebied aanpassen. Gooit hij een fout, dan blijft niets hangen: het venster dicht, de knop
        weer aan, een melding en (het opslaan kan weg zijn) verversen. Gelogd als typenaam."""
        try:
            stap(*args)
        except Exception as fout:
            QgsMessageLog.logMessage(
                f"gebied aanpassen mislukt: {type(fout).__name__}", "motomo", Qgis.MessageLevel.Warning
            )
            verstuurd = self.gebied_stand == "schrijven"
            self._sluit_gebied_venster()
            self.gebied_stand = "rust"
            afgeschermd(self._knoppen_bijwerken)
            afgeschermd(self._melding, ga.NA_VERSTUREN_MISLUKT if verstuurd else ga.MISLUKT_IN_PLUGIN)
            if verstuurd:
                afgeschermd(self.vernieuwen)

    def _gebied_venster_openen(self, project: Project, zin: str = "") -> None:
        """Haalt eerst het project vers op (`data:read`, in een taak): het venster toont en kiest tegen het gebied van
        nu, niet tegen de lijst van Mijn projecten, die uren oud kan zijn. Lukt dat niet, dan geen venster."""
        if self._schrijven is None or self.gebied_stand != "rust" or not self._ingelogd():
            return
        if not project.mag_wijzigen or project.work_area:
            return
        self.gebied_stand = "openen"
        self._gebied_nummer += 1
        nummer, client, pid = self._gebied_nummer, self._client, project.id
        self._knoppen_bijwerken()
        try:
            self._beheer.start(
                "motomo: gebied van het project ophalen",
                lambda _taak: (ga.haal_basis(client, pid),),  # in een tupel, zoals elke taak hier
                lambda fout, uitkomst: self._gebied_afgeschermd(self._gebied_opgehaald, nummer, zin, fout, uitkomst),
            )
        except Exception:
            self.gebied_stand = "rust"
            raise

    def _gebied_opgehaald(self, nummer: int, zin: str, fout: BaseException | None, uitkomst) -> None:
        if nummer != self._gebied_nummer or self.gebied_stand != "openen":
            return  # een laat antwoord: het tabblad annuleerde intussen
        self.gebied_stand = "rust"
        self._knoppen_bijwerken()
        if not self._ingelogd():
            return
        basis = uitkomst[0] if fout is None and isinstance(uitkomst, tuple) and len(uitkomst) == 1 else None
        if not isinstance(basis, ga.Basis):
            if fout is not None:
                QgsMessageLog.logMessage(
                    f"gebied ophalen mislukt: {type(fout).__name__} {getattr(fout, 'status', '')}".rstrip(),
                    "motomo",
                    Qgis.MessageLevel.Warning,
                )
            reden = ga.ophalen_mislukt(fout if fout is not None else ApiError(200, catalog.GEEN_BEVESTIGING, ""))
            # Na een geweigerd opslaan (`zin`): de gebruiker moet ook dan horen dat er niets is opgeslagen.
            self._melding(f"{ga.NIETS_OPGESLAGEN} {reden}" if zin else reden)
            return
        if not basis.project.mag_wijzigen or basis.project.work_area:
            self._melding(f"{ga.NIETS_OPGESLAGEN} {ga.NIET_MEER_WIJZIGEN}" if zin else ga.NIET_MEER_WIJZIGEN)
            self.vernieuwen()
            return
        self._gebied_venster_tonen(basis, zin)

    def _gebied_venster_tonen(self, basis: ga.Basis, zin: str) -> None:
        project = basis.project
        self.gebied_stand = "invullen"
        self._knoppen_bijwerken()
        client, pid = self._client, project.id
        # De proefstand en het zoeken op naam zijn leesroutes: rechtstreeks met de client, zonder toestemmingsvenster.
        zoeken = Zoeken(self._beheer, lambda term, soort: gebieden.zoek(client, term, soort))

        def bekijk(data: bytes, klaar: Callable[[BaseException | None, object], None]) -> None:
            self._beheer.start(
                "motomo: gevolgen van het gebied bekijken",
                # In een tupel: QgsTask.fromFunction geeft een onwaar resultaat niet door.
                lambda _taak: (catalog.area_preview(client, pid, data),),
                klaar,
            )

        self.gebied_venster = open_gebied_venster(
            basis,
            bekijk,
            lambda vast: self._gebied_afgeschermd(self._gebied_opslaan, project, vast),
            self._open_url,
            links.abonnement_url(),
            self._kaart,
            self,
            self._gebied_venster_dicht,
            zoeken,
            self._titels,
        )
        if zin:
            self.gebied_venster.zeg(zin)

    def _gebied_venster_dicht(self, venster: GebiedVenster) -> None:
        if self.gebied_venster is not venster:
            return
        self.gebied_venster = None
        venster.deleteLater()
        if self.gebied_stand == "invullen":
            self.gebied_stand = "rust"
        self._knoppen_bijwerken()

    def _sluit_gebied_venster(self) -> None:
        """Het tabblad annuleert (dock dicht, uitgelogd, unload): het venster gaat dicht en er gaat niets weg."""
        self._gebied_stop.set()  # een lopend opslaan stuurt geen PATCH meer
        self._gebied_nummer += 1  # een lopend ophalen opent geen venster meer
        if self.gebied_stand == "openen":
            self.gebied_stand = "rust"
        venster, self.gebied_venster = self.gebied_venster, None
        if venster is not None and not sip.isdeleted(venster):
            venster.sluit_zonder_antwoord()

    def _gebied_opslaan(self, project: Project, vast: Vastgelegd) -> None:
        """Het venster legde lichaam en proefstand vast; nu de controle en het opslaan in één taak, via de
        schrijfactie (toestemming, één herhaling na toestemming)."""
        venster = self.gebied_venster
        if self._schrijven is None or self.gebied_stand != "invullen" or venster is None or not self._ingelogd():
            if venster is not None:
                venster.fout(ga.MISLUKT_IN_PLUGIN)
            return
        try:
            client, pid, data, getoond, basis = self._client, project.id, vast.lichaam, vast.proefstand, vast.basis
            # Eén stop per opslaan: gaat het venster dicht (dock, uitloggen), dan vertrekt er geen PATCH meer.
            stop = self._gebied_stop = threading.Event()
            # Pas vlak vóór `start`: een fout hiervoor laat geen stand "schrijven" achter zonder aanvraag.
            self.gebied_stand = "schrijven"
            self._schrijven.start(
                "motomo: gebied aanpassen",
                lambda: ga.opslaan(client, pid, data, getoond, basis, stop.is_set),
                lambda fout, uitkomst: self._gebied_afgeschermd(self._gebied_opgeslagen, project, vast, fout, uitkomst),
            )
        except Exception as fout:
            # De aanroep is niet gestart: er is niets verstuurd, het venster blijft open.
            QgsMessageLog.logMessage(
                f"gebied aanpassen niet gestart: {type(fout).__name__}", "motomo", Qgis.MessageLevel.Warning
            )
            self.gebied_stand = "invullen"
            afgeschermd(self._knoppen_bijwerken)
            afgeschermd(venster.fout, ga.MISLUKT_IN_PLUGIN)
            return
        afgeschermd(self._knoppen_bijwerken)  # de aanvraag loopt al: een fout hier mag haar niet stoppen

    def _gebied_opgeslagen(self, project: Project, vast: Vastgelegd, fout: BaseException | None, uitkomst) -> None:
        if self.gebied_stand != "schrijven":
            return
        venster = self.gebied_venster
        if not self._ingelogd():
            self._sluit_gebied_venster()
            self.gebied_stand = "rust"
            self._knoppen_bijwerken()
            return  # intussen uitgelogd: niets melden, niets verversen
        if fout is None and not (isinstance(uitkomst, Project) and uitkomst.id == project.id):
            fout = NietUitgevoerd(ACTIE_AFGEBROKEN)  # geen uitkomst: misschien is het gebied aangepast
        if fout is None:
            self._sluit_gebied_venster()
            self.gebied_stand = "rust"
            self._knoppen_bijwerken()
            afgeschermd(self._succes, ga.gelukt_tekst(project, uitkomst))
            self._kies_na_laden = project.id
            self.vernieuwen()
            return
        weigering = ga.weigering(fout)
        if weigering.onzeker or venster is None:
            self._sluit_gebied_venster()
            self.gebied_stand = "rust"
            self._knoppen_bijwerken()
            afgeschermd(self._melding, weigering.tekst)
            if ga.bereikte_de_dienst(fout):
                self.vernieuwen()
            return
        if weigering.herbouw:
            # Het project veranderde: opnieuw opbouwen met het verse gebied, met de zin waarom. Na StandVeranderd is
            # het verse project er al (de controle haalde het op); na AREA_CHANGED nog niet: dan eerst ophalen.
            self._sluit_gebied_venster()
            self.gebied_stand = "rust"
            self.vernieuwen()
            vers = fout.basis if isinstance(fout, ga.StandVeranderd) else None
            if vers is None:
                self._gebied_venster_openen(project, weigering.tekst)
            elif not vers.project.mag_wijzigen or vers.project.work_area:
                self._knoppen_bijwerken()
                afgeschermd(self._melding, f"{ga.NIETS_OPGESLAGEN} {ga.NIET_MEER_WIJZIGEN}")
            else:
                self._gebied_venster_tonen(vers, weigering.tekst)
            return
        # Een duidelijke weigering: er is niets opgeslagen; het venster blijft open, de proefstand vervalt.
        self.gebied_stand = "invullen"
        self._knoppen_bijwerken()
        venster.fout(weigering.tekst, abonnement=weigering.abonnement)
        if ga.bereikte_de_dienst(fout):
            self.vernieuwen()  # de stand veranderde: Mijn projecten toont die

    def _toon_gebied(self) -> None:
        project = self._gekozen_project()
        if project is None or project.area_kind == "none" or self.gebied_bezig:
            return
        self.gebied_bezig = True
        self._knoppen_bijwerken()
        client = self._client

        def werk(task: QgsTask):
            return catalog.project_shape(client, project.id)

        def klaar(fout: BaseException | None, geometrie) -> None:
            self.gebied_bezig = False
            self._knoppen_bijwerken()
            if fout is not None:
                self._melding(foutmelding(fout))
            elif geometrie is None:
                self._melding(GEEN_GEBIED_MELDING)
            else:
                self._gebied_tekenen(project, geometrie)

        self._beheer.start("motomo: gebied ophalen", werk, klaar)

    def _gebied_tekenen(self, project: Project, geometrie: dict) -> None:
        wkt = geojson_to_wkt(geometrie)
        vorm = QgsGeometry.fromWkt(wkt) if wkt else QgsGeometry()
        if vorm.isNull() or vorm.isEmpty():
            self._melding(ONVERWACHT_GEBIED)
            return
        naam = f"motomo: gebied {project.name}"
        laag = eigen_gebiedslaag(project.id)
        if laag is None:
            laag = QgsVectorLayer("MultiPolygon?crs=EPSG:4326", naam, "memory")
            laag.setCustomProperty(EIGENSCHAP, project.id)
            QgsProject.instance().addMapLayer(laag)
        else:  # de naam blijft: die kan de gebruiker gegeven hebben
            laag.dataProvider().truncate()  # alleen de eigen laag van de plugin
        veld = QgsFeature(laag.fields())
        veld.setGeometry(vorm)
        laag.dataProvider().addFeatures([veld])
        laag.updateExtents()
        laag.triggerRepaint()
        self._toon_op_kaart(laag.extent())


def bijgewerkt_per_tabel(client: ApiClient) -> dict[str, str | None]:
    """In de werkthread van de kopie: per tabel het tijdstip waarop de catalogus haar bijwerkte. Antwoordt de dienst
    even niet, dan is dat tijdstip onbekend; de kopie zelf komt uit de database en gaat door."""
    try:
        entiteiten = catalog.entities(client)
    except (ApiError, NotLoggedIn) as fout:
        QgsMessageLog.logMessage(f"offline map: {type(fout).__name__}", "motomo", Qgis.MessageLevel.Warning)
        return {}
    delen = [deel for entiteit in entiteiten for deel in (entiteit, *entiteit.aspects)]
    return {deel.table: deel.state.updated_at for deel in delen if deel.table and deel.state}


def onbekend_bij(projecten: Iterable[Project], van_kopie: Collection[str]) -> bool:
    """Kent de organisatie geen enkel project van deze kopie? Dan is de kopie van een andere organisatie. Onwaar als
    de projecten van de kopie onbekend zijn."""
    return bool(van_kopie) and set(van_kopie).isdisjoint(p.id for p in projecten)


def haal_kopie_op(client: ApiClient, van_kopie: Collection[str], van_lagen: Collection[str]) -> _Opgehaald:
    """In een werkthread: alles wat het verversen van motomo nodig heeft. `van_kopie` zijn de project-id's uit de
    eigenschap van de kopie, `van_lagen` die van haar lagen; is de eigenschap onleesbaar, dan tellen die van de lagen.
    De organisatie gaat voor: van een andere wordt de databaselogin niet eens opgevraagd. `KopieFout` als verversen
    niet kan."""
    if onbekend_bij(catalog.projects(client), van_kopie or van_lagen):
        raise KopieFout(op.ANDERE_ORGANISATIE_VERVERSEN)
    levering = catalog.delivery(client)
    if levering.state == "not-delivering" or not levering.database_id:
        raise KopieFout(op.NIETS_VERVERST_REDEN.format(reden=levering_tekst(levering) or LEVERING_ONBEKEND))
    login = catalog.db_login(client, levering.database_id)
    bronlagen: dict[str, tuple[tuple[str, str], ...] | None] = {}
    for pid in sorted({*van_kopie, *van_lagen}):
        try:
            bronnen = layers.read_layers(catalog.qgis_project(client, pid))
            bronlagen[pid] = tuple((bron.key, bron.name) for bron in bronnen)
        except (ApiError, NotLoggedIn, layers.ProjectFileError):
            bronlagen[pid] = None
    return _Opgehaald(levering.database_id, login, catalog.entities(client), bronlagen)


def brontabellen(lagen: Iterable[OfflineLaag]) -> tuple[Brontabel, ...]:
    """De tabellen waar deze offline lagen uit zijn gekopieerd: één per paar (brontabel, geometriekolom)."""
    paren: dict[tuple[str, str], list[str]] = {}
    for laag in lagen:
        if laag.kopie is not None:
            paren.setdefault((laag.kopie.brontabel, laag.kopie.geometriekolom), []).append(laag.laag_id)
    return tuple(
        Brontabel(tabel, kolom, gpkg_tabel(tabel, kolom), None, tuple(laag_ids))
        for (tabel, kolom), laag_ids in paren.items()
    )


def eigen_gebiedslaag(project_id: str) -> QgsVectorLayer | None:
    """De gebiedslaag die de plugin zelf voor dit project maakte, herkend aan een eigenschap."""
    for laag in QgsProject.instance().mapLayers().values():
        if laag.customProperty(EIGENSCHAP) == project_id:
            return laag
    return None
