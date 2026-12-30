# SPDX-License-Identifier: GPL-2.0-or-later
"""De stijlopslag van de klantdatabase (`public.layer_styles`) lezen en een stijl op een laag in het project zetten.

De plugin schrijft hier niets naar de database. `lees` en `lees_qml` horen buiten de hoofdthread: een database die
niet antwoordt houdt ze vast tot de time-out van QGIS. `lagen_voor` en `pas_toe` horen juist op de hoofdthread: ze
raken het project en de stijlen van een laag. Gemeten in docs/METING.md, "Stijlen lezen en toepassen".
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from qgis.core import (
    QgsDataSourceUri,
    QgsMapLayer,
    QgsProject,
    QgsProviderConnectionException,
    QgsProviderRegistry,
)
from qgis.PyQt.QtXml import QDomDocument

from ..api.catalog import DbLogin
from . import layers, stijlen, tls

_EIGENSCHAPPEN = (layers.PROJECT_PROPERTY, layers.KEY_PROPERTY, layers.ENTITY_PROPERTY)
_TIJDELIJK = "motomo tijdelijk"  # de naam van de stijl zolang niet vaststaat dat de QML op de laag past
ONBEREIKBAAR = "De database is niet te bereiken of weigerde de login."


class Onbereikbaar(Exception):
    """De database is niet te bereiken of weigerde de login. Zonder de tekst van de databasefout."""


@dataclass(frozen=True)
class Gelezen:
    stijlen: tuple[stijlen.Stijl, ...]
    beschikbaar: bool  # False: de database heeft geen `public.layer_styles` of de login mag hem niet lezen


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
    except QgsProviderConnectionException:
        return Gelezen((), False)
    return Gelezen(tuple(replace(s, van_mij=s.eigenaar == gebruiker) for s in stijlen.uit_rijen(rijen)), True)


def lees_qml(verbinding: str, stijl_id: int) -> str:
    """Buiten de hoofdthread: de QML van één stijl. Leeg als de rij er niet (meer) is of geen QML heeft.
    `Onbereikbaar` als verbinden niet lukt: `getStyleById` geeft dan ook een lege tekst, zonder fout."""
    provider, _db = _verbind(verbinding)
    return provider.getStyleById(verbinding, str(stijl_id), "") or ""  # het derde argument is in Python verplicht


def lagen_voor(project: QgsProject, tabel: str, geometriekolom: str) -> list[QgsMapLayer]:
    """De lagen van motomo op deze tabel en geometriekolom, in de volgorde van de lagenboom."""
    lagen = (knoop.layer() for knoop in project.layerTreeRoot().findLayers())
    return [laag for laag in lagen if laag is not None and _hoort_bij(laag, tabel, geometriekolom)]


def _hoort_bij(laag: QgsMapLayer, tabel: str, geometriekolom: str) -> bool:
    if not laag.customProperty(layers.PROJECT_PROPERTY) or laag.providerType() != "postgres":
        return False
    uri = QgsDataSourceUri(laag.source())
    return (uri.table(), uri.geometryColumn()) == (tabel, geometriekolom) and uri.schema() in ("", stijlen.SCHEMA)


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
