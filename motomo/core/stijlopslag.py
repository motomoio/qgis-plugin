# SPDX-License-Identifier: GPL-2.0-or-later
"""De stijlopslag van de klantdatabase (`public.layer_styles`) lezen en schrijven, en een stijl op een laag in het
project zetten.

`lees`, `lees_qml`, `bewaar`, `maak_standaard`, `geen_standaard` en `verwijder` horen buiten de hoofdthread: een
database die niet antwoordt houdt ze vast tot de time-out van QGIS. `lagen_voor`, `lagen_in`, `stijl_van` en `pas_toe`
horen juist op de hoofdthread: ze raken het project en de stijlen van een laag. Schrijven raakt alleen rijen van de
eigen login. Gemeten in docs/METING.md, "Stijlen lezen en toepassen" en "Stijlen schrijven".
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from qgis.core import (
    Qgis,
    QgsDataSourceUri,
    QgsMapLayer,
    QgsProject,
    QgsProviderConnectionException,
    QgsProviderRegistry,
    QgsSldExportContext,
)
from qgis.PyQt.QtXml import QDomDocument

from ..api.catalog import DbLogin
from . import layers, stijlen, tls

_EIGENSCHAPPEN = (layers.PROJECT_PROPERTY, layers.KEY_PROPERTY, layers.ENTITY_PROPERTY)
_TIJDELIJK = "motomo tijdelijk"  # de naam van de stijl zolang niet vaststaat dat de QML op de laag past
ONBEREIKBAAR = "De database is niet te bereiken of weigerde de login."
ANDERE_LOGIN = "De verbinding met de database hoort nog bij een andere login."

GEBRUIKER_SQL = "select current_user"
SCHRIJFRECHT_SQL = "select has_table_privilege(current_user, 'public.layer_styles', 'INSERT')"
# `executeSql` kent geen parameters. Het id gaat daarom vooraf in een instelling, die alleen in dezelfde aanroep geldt;
# de opdracht zelf is vaste tekst. `owner = current_user` staat er altijd in, naast de rijbeveiliging van de tabel.
_ID_VOOR = "select set_config('motomo.stijl', '"
_ID_NA = "', true); "
# De gekozen rij gaat aan en krijgt de tijd van nu; de andere eigen standaarden van dezelfde laag gaan uit en houden hun
# tijd. Is de gekozen rij geen eigen rij, dan is `gekozen` leeg en verandert er niets. Alleen de gekozen rij komt terug.
MAAK_STANDAARD_SQL = (
    "with gekozen as ("
    "select id, f_table_schema, f_table_name, f_geometry_column from public.layer_styles "
    "where id = current_setting('motomo.stijl')::int and owner = current_user"
    "), gewijzigd as ("
    "update public.layer_styles s set useasdefault = (s.id = g.id), "
    "update_time = case when s.id = g.id then now() else s.update_time end "
    "from gekozen g where s.owner = current_user and (s.id = g.id or s.useasdefault) "
    "and s.f_table_schema is not distinct from g.f_table_schema "
    "and s.f_table_name is not distinct from g.f_table_name "
    "and s.f_geometry_column is not distinct from g.f_geometry_column "
    "returning s.id"
    ") select id from gewijzigd where id = current_setting('motomo.stijl')::int"
)
GEEN_STANDAARD_SQL = (
    "update public.layer_styles set useasdefault = false "
    "where id = current_setting('motomo.stijl')::int and owner = current_user returning id"
)
# Zonder `update_time`: een stijl overschrijven is geen nieuwe keuze voor de standaard.
STANDAARD_TERUG_SQL = (
    "update public.layer_styles set useasdefault = true "
    "where id = current_setting('motomo.stijl')::int and owner = current_user returning id"
)
VERWIJDER_SQL = (
    "delete from public.layer_styles "
    "where id = current_setting('motomo.stijl')::int and owner = current_user returning id"
)


class Onbereikbaar(Exception):
    """De database is niet te bereiken of weigerde de login. Zonder de tekst van de databasefout."""


class AndereLogin(Exception):
    """De verbinding draait als een andere login dan het lid dat schrijft. Er is niets geschreven."""


@dataclass(frozen=True)
class Gelezen:
    stijlen: tuple[stijlen.Stijl, ...]
    beschikbaar: bool  # False: de database heeft geen `public.layer_styles` of de login mag hem niet lezen
    schrijven: bool = False  # True: de login mag stijlen in `public.layer_styles` zetten


def verbinding(login: DbLogin, authcfg: str) -> str:
    """De bron zonder tabel waarmee `lees` en `lees_qml` verbinden, zoals de lagen dat doen (service en `authcfg`).
    De gebruikersnaam en het wachtwoord staan er niet in. Alleen tekst, geen netwerk."""
    uri = QgsDataSourceUri()
    uri.setConnection(
        login.host, str(login.port), login.database, "", "", QgsDataSourceUri.decodeSslMode(login.ssl_mode), authcfg
    )
    return layers._met_authcfg(uri.uri(False), authcfg, tls.service_for(authcfg))


def _verbind(verbinding: str):
    """Buiten de hoofdthread: de provider en een verbinding die antwoordt. `Onbereikbaar` als dat niet lukt."""
    provider = QgsProviderRegistry.instance().providerMetadata("postgres")
    if provider is None:
        raise Onbereikbaar(ONBEREIKBAAR)
    try:
        db = provider.createConnection(QgsDataSourceUri(verbinding).connectionInfo(False), {})
        db.executeSql(layers.VERBINDING_SQL)
    except QgsProviderConnectionException:
        raise Onbereikbaar(ONBEREIKBAAR) from None  # de databasefout kan de login noemen
    return provider, db


def lees(verbinding: str, gebruiker: str) -> Gelezen:
    """Buiten de hoofdthread: alle stijlen op tabellen in `motomo_data`, zonder hun QML. Een database zonder
    `public.layer_styles` en een login zonder leesrecht zijn geen fout (`beschikbaar=False`). `Onbereikbaar` als
    verbinden niet lukt.

    `gebruiker` is de databaselogin van het lid en bepaalt `van_mij`: QGIS deelt een verbinding op haar tekst, die voor
    elk lid gelijk is, dus `current_user` kan na een wissel van lid nog het vorige lid zijn."""
    _provider, db = _verbind(verbinding)
    try:
        rijen = db.executeSql(stijlen.STIJLEN_SQL)
        schrijven = db.executeSql(SCHRIJFRECHT_SQL)[0][0] is True
    except QgsProviderConnectionException:
        return Gelezen((), False)
    gelezen = tuple(replace(s, van_mij=s.eigenaar == gebruiker) for s in stijlen.uit_rijen(rijen))
    return Gelezen(gelezen, True, schrijven)


def lees_qml(verbinding: str, stijl_id: int) -> str:
    """Buiten de hoofdthread: de QML van één stijl. Leeg als de rij er niet (meer) is of geen QML heeft.
    `Onbereikbaar` als verbinden niet lukt: `getStyleById` geeft dan ook een lege tekst, zonder fout."""
    provider, _db = _verbind(verbinding)
    return provider.getStyleById(verbinding, str(stijl_id), "") or ""  # het derde argument is in Python verplicht


def _verbind_als(verbinding: str, gebruiker: str):
    """Als `_verbind`, maar `AndereLogin` als de verbinding niet als `gebruiker` draait: QGIS deelt een open verbinding
    op haar tekst, en die is na een wissel van lid dezelfde."""
    provider, db = _verbind(verbinding)
    try:
        rol = db.executeSql(GEBRUIKER_SQL)[0][0]
    except QgsProviderConnectionException:
        raise Onbereikbaar(ONBEREIKBAAR) from None
    if rol != gebruiker:
        raise AndereLogin(ANDERE_LOGIN)
    return provider, db


def _eis_id(stijl_id: int) -> None:
    if type(stijl_id) is not int:  # ook geen subklasse: `str()` daarvan kan elke tekst zijn
        raise TypeError("het id van een stijl is een geheel getal")


def _raakt(db, sql: str, stijl_id: int) -> bool:
    """Voert een van de vaste opdrachten uit voor één rij. False als er geen eigen rij met dit id is."""
    try:
        return bool(db.executeSql(_ID_VOOR + str(stijl_id) + _ID_NA + sql))
    except QgsProviderConnectionException:
        raise Onbereikbaar(ONBEREIKBAAR) from None  # de databasefout kan de login noemen


def _wijzig(verbinding: str, gebruiker: str, sql: str, stijl_id: int) -> bool:
    _eis_id(stijl_id)
    _provider, db = _verbind_als(verbinding, gebruiker)
    return _raakt(db, sql, stijl_id)


def _sla_op(provider, bron: str, naam: str, qml: str, sld: str) -> bool:
    # Niet als standaard. Het laatste argument (de foutmelding) is in Python verplicht.
    return provider.saveStyle(bron, qml, sld, naam, "", "", False, "")


def bewaar(
    verbinding: str,
    gebruiker: str,
    tabel: str,
    geometriekolom: str,
    geometrietype: Qgis.WkbType,
    naam: str,
    qml: str,
    sld: str,
    was_standaard: int | None = None,
) -> bool:
    """Buiten de hoofdthread: bewaart de stijl als eigen rij, niet als standaard. Een eigen stijl met deze naam wordt
    overschreven; had die de standaardvlag, geef dan zijn id als `was_standaard`, want QGIS haalt de vlag eraf.
    `geometrietype` is het `wkbType()` van de laag: QGIS bewaart het bij de stijl en vindt hem alleen terug voor een
    laag van dat type.

    - True: bewaard, en met `was_standaard` staat de vlag er weer op.
    - False: de naam is op deze laag van een ander of QGIS kon niet bewaren (er is dan niets geschreven), of de stijl
      is wel bewaard maar `was_standaard` is geen eigen rij (meer), zodat de vlag niet terugkwam.
    - `AndereLogin`: de verbinding is niet van `gebruiker`; er is niets geschreven.
    - `Onbereikbaar`: verbinden, lezen of schrijven mislukte. Met `was_standaard` kan de stijl dan al bewaard zijn,
      zonder de vlag."""
    if was_standaard is not None:
        _eis_id(was_standaard)
    provider, db = _verbind_als(verbinding, gebruiker)
    uri = QgsDataSourceUri(verbinding)
    uri.setDataSource(stijlen.SCHEMA, tabel, geometriekolom)
    uri.setWkbType(geometrietype)
    try:
        # De SQL van QGIS kijkt niet naar de eigenaar: een stijl van een ander met deze naam zou ze overschrijven.
        aanwezig = stijlen.uit_rijen(db.executeSql(stijlen.STIJLEN_SQL))
        if any(
            (s.tabel, s.geometriekolom, s.naam) == (tabel, geometriekolom, naam) and s.eigenaar != gebruiker
            for s in aanwezig
        ):
            return False
        gelukt = _sla_op(provider, uri.uri(False), naam, qml, sld)
    except QgsProviderConnectionException:
        raise Onbereikbaar(ONBEREIKBAAR) from None
    if gelukt and was_standaard is not None:
        return _raakt(db, STANDAARD_TERUG_SQL, was_standaard)
    return gelukt


def maak_standaard(verbinding: str, gebruiker: str, stijl_id: int) -> bool:
    """Buiten de hoofdthread: maakt de eigen stijl de standaard van zijn laag, als nieuwste keuze, en haalt de vlag
    van de andere eigen stijlen van die laag. False als er geen eigen rij met dit id (meer) is; dan verandert er niets.
    Fouten als bij `bewaar`; ook zonder schrijfrecht is het `Onbereikbaar`."""
    return _wijzig(verbinding, gebruiker, MAAK_STANDAARD_SQL, stijl_id)


def geen_standaard(verbinding: str, gebruiker: str, stijl_id: int) -> bool:
    """Buiten de hoofdthread: haalt de standaardvlag van de eigen stijl. Verder als `maak_standaard`."""
    return _wijzig(verbinding, gebruiker, GEEN_STANDAARD_SQL, stijl_id)


def verwijder(verbinding: str, gebruiker: str, stijl_id: int) -> bool:
    """Buiten de hoofdthread: verwijdert de eigen stijl. Verder als `maak_standaard`."""
    return _wijzig(verbinding, gebruiker, VERWIJDER_SQL, stijl_id)


def _motomo_lagen(project: QgsProject) -> list[tuple[QgsMapLayer, tuple[str, str]]]:
    """De lagen van motomo in `motomo_data` met hun tabel en geometriekolom, in de volgorde van de lagenboom."""
    gevonden = []
    for knoop in project.layerTreeRoot().findLayers():
        laag = knoop.layer()
        if laag is None or not laag.customProperty(layers.PROJECT_PROPERTY) or laag.providerType() != "postgres":
            continue
        uri = QgsDataSourceUri(laag.source())
        if uri.schema() in ("", stijlen.SCHEMA):
            gevonden.append((laag, (uri.table(), uri.geometryColumn())))
    return gevonden


def lagen_voor(project: QgsProject, tabel: str, geometriekolom: str) -> list[QgsMapLayer]:
    """De lagen van motomo op deze tabel en geometriekolom, in de volgorde van de lagenboom."""
    return [laag for laag, sleutel in _motomo_lagen(project) if sleutel == (tabel, geometriekolom)]


def lagen_in(project: QgsProject) -> set[tuple[str, str]]:
    """De (tabel, geometriekolom) van elke laag van motomo in het project: waar `lagen_voor` iets vindt."""
    return {sleutel for _laag, sleutel in _motomo_lagen(project)}


def stijl_van(laag: QgsMapLayer) -> tuple[str, str] | None:
    """De stijl die nu op de laag staat, als (QML, SLD). None als QGIS de QML niet kan maken of een van de
    twee leeg is. Wat SLD niet kent (een verloop, een warmtekaart) is geen reden om te weigeren: QGIS geeft daar een
    fout bij, maar ook een document, en bewaart zo'n stijl zelf ook. De QML is volledig."""
    qml = QDomDocument()
    if laag.exportNamedStyle(qml):  # de foutmelding, of leeg
        return None
    sld = laag.exportSldStyleV3(QgsSldExportContext())
    teksten = qml.toString(), sld.toString()
    return teksten if all(teksten) else None


def pas_toe(laag: QgsMapLayer, naam: str, qml: str) -> bool:
    """Zet de QML als stijl `naam` op de laag en maakt hem de actieve; een stijl die al zo heette wordt vervangen, de
    andere blijven. False als de QML niet te lezen is of niet op de laag past (QGIS weigert een stijl voor een ander
    soort geometrie); de laag is dan zoals hij was."""
    doc = QDomDocument()
    gelezen = doc.setContent(qml)
    # PyQt5 geeft een tuple (ok, melding, regel, kolom), PyQt6 een ParseResult dat als bool te lezen is.
    if not (gelezen[0] if isinstance(gelezen, tuple) else bool(gelezen)):
        return False
    beheer = laag.styleManager()
    vorige = beheer.currentStyle()
    tijdelijk = _TIJDELIJK
    while tijdelijk == naam or tijdelijk in beheer.styles():
        tijdelijk += "_"
    # De eigenschappen staan nu op de laag, dus QGIS bewaart ze met de vorige stijl zodra de tijdelijke actief wordt.
    # De QML brengt die van een andere laag mee; daarom gaan ze na het inlezen terug naar wat ze waren.
    eigenschappen = {e: laag.customProperty(e) for e in _EIGENSCHAPPEN if e in laag.customPropertyKeys()}
    if not beheer.addStyleFromLayer(tijdelijk) or not beheer.setCurrentStyle(tijdelijk):
        beheer.removeStyle(tijdelijk)
        return False
    gelukt, _melding = laag.importNamedStyle(doc)
    if not gelukt:
        beheer.setCurrentStyle(vorige)
        beheer.removeStyle(tijdelijk)
        return False
    for eigenschap in _EIGENSCHAPPEN:
        if eigenschap in eigenschappen:
            laag.setCustomProperty(eigenschap, eigenschappen[eigenschap])
        else:
            laag.removeCustomProperty(eigenschap)
    if naam in beheer.styles():
        beheer.removeStyle(naam)
    beheer.renameStyle(tijdelijk, naam)
    laag.triggerRepaint()
    return True
