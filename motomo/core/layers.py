# SPDX-License-Identifier: GPL-2.0-or-later
"""Lagen uit het QGIS-project van motomo (`.qgz`) overnemen in het open project, en bijhouden wat er al staat.

De weg is gemeten (docs/METING.md, "Laag-overname"): het `.qgz` wordt ingelezen in een tweede QgsProject met
DontResolveLayers, de lagen gaan via `QgsLayerDefinition` (een QLR-document) naar het open project, en `authcfg` komt
in de bron van dat document vóór er een laag bestaat die verbinding kan maken. Zo blijven stijl, stijlen, filter en
naam behouden. De tekenvolgorde (`<custom-order>`) en de groepen zet deze module zelf.

Een nieuwe laag die na het laden niet geldig is (de tabel bestaat nog niet, de database is niet bereikbaar) komt niet
in het project (motomoio/core#4431). Een ongeldige laag die er al staat wordt nooit vervangen of weggehaald: de plugin
kan niet zien of hij maar tijdelijk ongeldig is (geen netwerk, het hoofdwachtwoord weggeklikt), en het werk van de
gebruiker (stijl, labels, filter, verwijzingen naar het laag-id) zit erin. Hij wordt ter plekke hersteld met
`setDataSource` (docs/METING.md, "Een laag die niet laadt"). `check_database` kijkt vooraf, buiten de hoofdthread, of
de database te bereiken is en welke tabellen de login kan lezen: zo probeert `import_layers` niet tientallen lagen één
voor één op de hoofdthread tegen een database die niet antwoordt (gemeten: 30 s per laag).

Herkennen gaat alleen op de eigenschappen `motomo/project` en `motomo/key`, nooit op een laag- of groepsnaam. Een
bestaande laag wordt nooit vervangen of weggehaald; alleen de bron van een ongeldige motomo-laag wordt opnieuw gezet.
`read_layers` en `missing_layers` mogen buiten de hoofdthread (ze lezen alleen XML en de lagen van het project);
`import_layers` niet: die wijzigt het project. `check_database` hoort juist buiten de hoofdthread.
"""

from __future__ import annotations

import os
import tempfile
import zipfile
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from io import BytesIO

from qgis.core import (
    Qgis,
    QgsApplication,
    QgsAuthMethodConfig,
    QgsDataProvider,
    QgsDataSourceUri,
    QgsLayerDefinition,
    QgsLayerTreeGroup,
    QgsLayerTreeLayer,
    QgsMapLayer,
    QgsMessageLog,
    QgsProject,
    QgsProviderConnectionException,
    QgsProviderMetadata,
    QgsProviderRegistry,
    QgsReadWriteContext,
)
from qgis.PyQt.QtXml import QDomDocument, QDomElement

from ..api.catalog import DbLogin, Entity
from . import stijlen, tls

PROJECT_PROPERTY = "motomo/project"
KEY_PROPERTY = "motomo/key"
ENTITY_PROPERTY = "motomo/entity"
TEMP_PROPERTY = "motomo/tijdelijk"  # de groep waarin import_layers de lagen eerst laadt
GROUP_PROPERTY = "motomo/group"  # de naam van de groep in het bronproject, op een subgroep van de projectgroep
SCOPE = "motomo"  # QgsProject-eigenschap motomo/removed/p-<project_id>: sleutels die de gebruiker weghaalde


ZONDER_SERVICE_LOG = (
    "Lagen opgezet zonder vaste certificaatinstelling (geen service van motomo; zie de regel hierboven over "
    "PGSYSCONFDIR of de profielmap). Na een verbroken verbinding verbinden ze pas weer na het herladen van het project."
)
AUTHCFG_SETTING = "motomo/authcfg/"  # + database-id: het id van de auth-configuratie (geen geheim)
AUTH_OPSLAAN_MISLUKT = (
    "De login op de database kon niet veilig worden bewaard. Is het hoofdwachtwoord van QGIS ingesteld?"
)


class ProjectFileError(Exception):
    """Het `.qgz` is geen leesbaar QGIS-project."""


class AuthStoreError(Exception):
    """De login kon niet in QgsAuthManager worden bewaard. De tekst noemt nooit de login zelf."""


@dataclass(frozen=True)
class SourceLayer:
    key: str  # "<tabel>|<geometriekolom>|<filter>"
    table: str
    name: str
    group: str | None
    schema: str = ""


@dataclass(frozen=True)
class ImportResult:
    added: tuple[str, ...]
    skipped_present: tuple[str, ...]
    offered_again: tuple[str, ...]
    # De lagen kregen de oude bron (sslmode=verify-* zonder service, `tls.service_for`): na een verbroken verbinding
    # kan QGIS ze pas na het herladen van het project weer verbinden (docs/METING.md, "TLS").
    without_service: bool = False
    # Overgeslagen, niet in het project gezet en niet als toegevoegd geteld (motomoio/core#4431). Bij een volgende
    # aanroep worden ze gewoon opnieuw geprobeerd.
    missing_table: tuple[str, ...] = ()  # de controle vond de tabel niet (of de login kan hem niet lezen)
    not_valid: tuple[str, ...] = ()  # nieuw geladen, maar QGIS vond de laag niet geldig
    unreachable: tuple[str, ...] = ()  # de controle kon de database niet bereiken of de login werd geweigerd
    # Ongeldige lagen die er al stonden: weer geldig gemaakt, of ze staan er nog en laden niet. Nooit vervangen.
    repaired: tuple[str, ...] = ()
    still_invalid: tuple[str, ...] = ()
    still_missing_table: tuple[str, ...] = ()  # staat er nog, laadt niet: de controle vond de tabel niet
    # Nieuwe lagen met een eigen of collega-standaard in `layer_styles` (motomoio/core#4780): die stijl is de actieve,
    # of toepassen mislukte en de laag heeft de stijl van motomo.
    own_style: tuple[str, ...] = ()
    own_style_failed: tuple[str, ...] = ()


@dataclass(frozen=True)
class DatabaseCheck:
    """Wat `check_database` zag: of de database met deze login te bereiken is, en welke tabellen (schema, naam) de
    login kan lezen."""

    reachable: bool
    # None: verbinden lukte, de tabellenlijst niet (bijvoorbeeld een beperkte pg_catalog of een statement_timeout).
    # Dan wordt niets op tabel overgeslagen en beslist alleen de controle na het laden.
    tables: frozenset[tuple[str, str]] | None = frozenset()
    # De database die gecontroleerd is: (host, poort, database, service) uit de bron van het project. De tabelcontrole
    # geldt alleen voor lagen op diezelfde database.
    connection: tuple[str, str, str, str] = ("", "", "", "")


@dataclass(frozen=True)
class OwnStyle:
    """Een eigen of collega-stijl uit `public.layer_styles` die de standaard van een laag is, met zijn QML."""

    name: str
    qml: str


@dataclass(frozen=True)
class _Bronlaag:
    layer_id: str
    source: SourceLayer
    tree_index: int  # plaats in de lagenboom van het bronproject
    group_path: tuple[str, ...] = ()  # de groepen boven de laag in het bronproject, van buiten naar binnen
    datasource: str = ""
    provider: str = ""


# -- lezen -----------------------------------------------------------------------------------------------


def read_layers(qgz: bytes) -> list[SourceLayer]:
    """De lagen van het project in tekenvolgorde (van boven naar onder): eerst `<custom-order>`, dan de rest
    (tabellen zonder geometrie) in de volgorde van de lagenboom."""
    return [b.source for b in _lees(qgz)]


def missing_layers(qgz: bytes, project: QgsProject, project_id: str) -> list[SourceLayer]:
    """De lagen uit het `.qgz` die nog niet in het project staan voor dit motomo-project (ook de weggehaalde)."""
    aanwezig = keys_in(project, project_id)
    return [s for s in read_layers(qgz) if s.key not in aanwezig]


def entities_without_layer(sources: Iterable[SourceLayer], entities: Iterable[Entity]) -> list[Entity]:
    """De entiteiten met een tabel waarvoor het project van motomo geen laag heeft, op tabelnaam (de tabel van de
    entiteit of een van haar aspecttabellen). Een entiteit zonder tabel heeft nog niets om te tonen en telt niet."""
    tabellen = {s.table for s in sources}
    uit = []
    for e in entities:
        eigen = {t for t in (e.table, *(a.table for a in e.aspects)) if t}
        if e.table and not eigen & tabellen:
            uit.append(e)
    return uit


def removed_keys(project: QgsProject, project_id: str) -> list[str]:
    """De sleutels van lagen die de gebruiker uit dit motomo-project weghaalde."""
    waarden, _ = project.readListEntry(SCOPE, _verwijderd_pad(project_id), [])
    return list(waarden)


def project_ids_in(project: QgsProject) -> set[str]:
    """De motomo-projecten die in het project zijn opgezet: een groep of een laag met `motomo/project`."""
    ids = {g.customProperty(PROJECT_PROPERTY) for g in project.layerTreeRoot().findGroups(True)}
    ids |= {la.customProperty(PROJECT_PROPERTY) for la in project.mapLayers().values()}
    return {i for i in ids if isinstance(i, str) and i}


def _verwijderd_pad(project_id: str) -> str:
    # Elk deel van het pad wordt een XML-element in het project: een uuid mag niet met een cijfer beginnen.
    return f"removed/p-{project_id}"


def _lees(qgz: bytes) -> list[_Bronlaag]:
    qgs = _qgs_tekst(qgz)
    doc = QDomDocument()
    resultaat = doc.setContent(qgs)
    # PyQt5 geeft een tuple (ok, melding, regel, kolom), PyQt6 een ParseResult dat als bool te lezen is.
    if not (resultaat[0] if isinstance(resultaat, tuple) else bool(resultaat)):
        raise ProjectFileError("Het QGIS-project is geen geldige XML.")
    wortel = doc.documentElement()
    bronnen = {}
    for laag in _elementen(doc.elementsByTagName("maplayer")):
        lid = _kindtekst(laag, "id")
        if lid:
            bronnen[lid] = (_kindtekst(laag, "datasource"), _kindtekst(laag, "layername"), _kindtekst(laag, "provider"))
    boom = _kind(wortel, "layer-tree-group")
    if boom is None:
        raise ProjectFileError("Het QGIS-project heeft geen lagenboom.")
    in_boom: list[tuple[str, tuple[str, ...]]] = []

    def loop(groep: QDomElement, pad: tuple[str, ...]) -> None:
        for kind in _elementen(groep.childNodes()):
            if kind.tagName() == "layer-tree-group":
                loop(kind, pad + (kind.attribute("name"),))
            elif kind.tagName() == "layer-tree-layer" and kind.attribute("id") in bronnen:
                in_boom.append((kind.attribute("id"), pad))

    loop(boom, ())
    volgorde = _kind(boom, "custom-order")
    eerst = (
        [i.text() for i in _elementen(volgorde.elementsByTagName("item"))]
        if volgorde is not None and volgorde.attribute("enabled") == "1"
        else []
    )
    plaats = {lid: n for n, (lid, _) in enumerate(in_boom)}
    groep_van = dict(in_boom)
    ids = [lid for lid in eerst if lid in plaats] + [lid for lid, _ in in_boom if lid not in set(eerst)]
    uit = []
    for lid in ids:
        bron, naam, provider = bronnen[lid]
        uri = QgsDataSourceUri(bron)
        sleutel = f"{uri.table()}|{uri.geometryColumn()}|{uri.sql()}"
        pad = groep_van[lid]
        bron_laag = SourceLayer(sleutel, uri.table(), naam, pad[-1] if pad else None, uri.schema())
        uit.append(_Bronlaag(lid, bron_laag, plaats[lid], pad, bron, provider))
    return uit


def _elementen(knopen) -> list[QDomElement]:
    """De elementen uit een QDomNodeList, in documentvolgorde."""
    return [k.toElement() for k in (knopen.at(n) for n in range(knopen.count())) if k.isElement()]


def _kind(element: QDomElement, tag: str) -> QDomElement | None:
    """Het eerste directe kindelement met deze tag, of None."""
    for kind in _elementen(element.childNodes()):
        if kind.tagName() == tag:
            return kind
    return None


def _kindtekst(element: QDomElement, tag: str) -> str:
    kind = _kind(element, tag)
    return kind.text() if kind is not None else ""


def _qgs_tekst(qgz: bytes) -> str:
    try:
        with zipfile.ZipFile(BytesIO(qgz)) as zip_:
            namen = [n for n in zip_.namelist() if n.lower().endswith(".qgs")]
            if not namen:
                raise ProjectFileError("Het QGIS-project bevat geen .qgs.")
            return zip_.read(namen[0]).decode("utf-8")
    except (zipfile.BadZipFile, UnicodeDecodeError) as fout:
        raise ProjectFileError("Het QGIS-project is geen geldig .qgz.") from fout


def keys_in(project: QgsProject, project_id: str) -> set[str]:
    """De sleutels (`motomo/key`) van de lagen van dit motomo-project die in het project staan, geldig of niet: voor
    zo'n sleutel komt er nooit een tweede laag bij."""
    return {la.customProperty(KEY_PROPERTY) for la in _motomo_lagen(project, project_id)}


def valid_keys_in(project: QgsProject, project_id: str) -> set[str]:
    """De sleutels waarvoor een geldige laag van dit motomo-project in het project staat."""
    return {la.customProperty(KEY_PROPERTY) for la in _motomo_lagen(project, project_id) if is_valid(la)}


def invalid_keys_in(project: QgsProject, project_id: str) -> set[str]:
    """De sleutels waarvoor alleen ongeldige lagen van dit motomo-project in het project staan: "niet geladen",
    te herstellen met Zet op of Toevoegen."""
    return keys_in(project, project_id) - valid_keys_in(project, project_id)


def is_valid(laag: QgsMapLayer) -> bool:
    """Of QGIS de laag kon laden. Eén plek, zodat de tests zonder database hem kunnen vervangen (conftest)."""
    return laag.isValid()


# Alle tabellen, views en materialized views die de login kan lezen, buiten de systeemschema's. Vast, zonder
# parameters: de tabellen uit het project worden in Python vergeleken.
TABELLEN_SQL = (
    "SELECT n.nspname, c.relname FROM pg_catalog.pg_class c "
    "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
    "WHERE c.relkind IN ('r', 'v', 'm', 'p', 'f') "
    "AND n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname NOT LIKE 'pg_toast%' "
    "AND has_any_column_privilege(c.oid, 'SELECT')"  # ook een tabel waarop de login alleen kolomrechten heeft
)
VERBINDING_SQL = "SELECT 1"
# De QML van de standaarden die niet van motomo zijn (`stijlen.herkomst`), in één keer en zonder parameters. Welke
# rij voor welke laag telt, beslist `stijlen.eigen_standaarden`; hier wordt alleen op id opgezocht.
STANDAARD_QML_SQL = (
    "select id, styleqml from public.layer_styles where f_table_schema = 'motomo_data' and useasdefault "
    "and (owner = current_user or coalesce(stylename, '') not like 'motomo: %')"
)


def check_database(qgz: bytes, authcfg: str) -> DatabaseCheck | None:
    """Buiten de hoofdthread: verbindt zoals de lagen gaan verbinden (dezelfde service en `authcfg`, `_met_authcfg`)
    met de database van de eerste PostgreSQL-laag op een tabel, en vraagt welke tabellen de login kan lezen. Alleen
    die ene database: lagen op een andere host of database krijgen geen tabelcontrole (`_te_controleren`). Een
    database die niet antwoordt houdt deze aanroep vast tot de time-out van QGIS (gemeten 30 s); daarom nooit op de
    hoofdthread. Lukt verbinden niet: `reachable=False`. Lukt verbinden wel maar de tabellenquery niet: `tables=None`
    (onbekend). None als het project geen PostgreSQL-laag op een tabel heeft of QGIS geen PostgreSQL-provider heeft.
    De fouttekst van QGIS noemt alleen de service en het id van de auth-configuratie, nooit de login."""
    doel = _database(qgz, authcfg)
    if doel is None:
        return None
    provider, verbinding, waar = doel
    try:
        db = provider.createConnection(verbinding, {})
        db.executeSql(VERBINDING_SQL)
    except QgsProviderConnectionException:
        return DatabaseCheck(reachable=False, connection=waar)
    try:
        rijen = db.executeSql(TABELLEN_SQL)
    except QgsProviderConnectionException:
        return DatabaseCheck(True, None, waar)
    return DatabaseCheck(True, frozenset((str(r[0]), str(r[1])) for r in rijen if len(r) >= 2), waar)


def _database(qgz: bytes, authcfg: str) -> tuple[QgsProviderMetadata, str, tuple[str, str, str, str]] | None:
    """De database van de eerste PostgreSQL-laag op een tabel: de provider, de verbinding zoals de lagen gaan verbinden
    (dezelfde service en `authcfg`, `_met_authcfg`) en waar hij staat (`_verbinding`). None als het project geen
    PostgreSQL-laag op een tabel heeft of QGIS geen PostgreSQL-provider heeft."""
    bron = next((b.datasource for b in _lees(qgz) if _op_tabel(b)), None)
    provider = QgsProviderRegistry.instance().providerMetadata("postgres")
    if bron is None or provider is None:
        return None
    verbinding = QgsDataSourceUri(_met_authcfg(bron, authcfg, tls.service_for(authcfg))).connectionInfo(False)
    return provider, verbinding, _verbinding(bron)


def read_own_defaults(qgz: bytes, authcfg: str) -> dict[tuple[str, str], OwnStyle]:
    """Buiten de hoofdthread, verbonden zoals `check_database`: per laag (tabel, geometriekolom) in `motomo_data` de
    eigen of collega-stijl die in `public.layer_styles` de standaard is, met zijn QML (`stijlen.eigen_standaarden`).
    Leeg als er geen is, als de database geen `public.layer_styles` heeft of de login hem niet mag lezen, als verbinden
    niet lukt en als het project geen PostgreSQL-laag op een tabel heeft: dat is geen fout, de lagen houden dan de stijl
    van motomo. Een standaard zonder QML telt niet. De QML wordt alleen gelezen als er een eigen standaard is."""
    doel = _database(qgz, authcfg)
    if doel is None:
        return {}
    provider, verbinding, _ = doel
    try:
        db = provider.createConnection(verbinding, {})
        standaarden = stijlen.eigen_standaarden(stijlen.uit_rijen(db.executeSql(stijlen.STIJLEN_SQL)))
        if not standaarden:
            return {}
        qml = {r[0]: r[1] for r in db.executeSql(STANDAARD_QML_SQL) if len(r) >= 2}
    except QgsProviderConnectionException:
        return {}
    uit = {}
    for sleutel, stijl in standaarden.items():
        tekst = qml.get(stijl.id)
        if isinstance(tekst, str) and tekst.strip():  # NULL komt als QVariant, niet als tekst
            uit[sleutel] = OwnStyle(stijl.naam, tekst)
    return uit


def _op_tabel(b: _Bronlaag) -> bool:
    """Een PostgreSQL-laag op een tabel of view, niet op een subquery (`table="(SELECT ...)"`)."""
    if b.provider != "postgres" or "table=" not in b.datasource:
        return False
    tabel = QgsDataSourceUri(b.datasource).table()
    return bool(tabel) and not tabel.lstrip().startswith("(")


def _verbinding(bron: str) -> tuple[str, str, str, str]:
    uri = QgsDataSourceUri(bron)
    return (uri.host(), uri.port(), uri.database(), uri.service())


def _te_controleren(controle: DatabaseCheck, b: _Bronlaag) -> bool:
    """Of de tabelcontrole voor deze laag iets zegt: een PostgreSQL-laag op een tabel in de gecontroleerde database, en
    de tabellenlijst is bekend. De rest (XYZ, WMS, een subquery, een andere database) beslist de controle na het
    laden."""
    return controle.tables is not None and _op_tabel(b) and _verbinding(b.datasource) == controle.connection


def _heeft_tabel(controle: DatabaseCheck, bron: SourceLayer) -> bool:
    tabellen = controle.tables or frozenset()
    if bron.schema:
        return (bron.schema, bron.table) in tabellen
    return any(tabel == bron.table for _, tabel in tabellen)  # zonder schema: het zoekpad van de login


def _motomo_lagen(project: QgsProject, project_id: str) -> list[QgsMapLayer]:
    return [la for la in project.mapLayers().values() if la.customProperty(PROJECT_PROPERTY) == project_id]


# -- overnemen -------------------------------------------------------------------------------------------


def import_layers(
    qgz: bytes,
    project: QgsProject,
    project_id: str,
    project_name: str,
    authcfg: str,
    only: Collection[str] | None = None,
    *,
    entities: Iterable[Entity] = (),
    database: DatabaseCheck | None = None,
    own_styles: Mapping[tuple[str, str], OwnStyle] | None = None,
) -> ImportResult:
    """Voegt de ontbrekende lagen toe in de groep van het project. Zonder `only` alles wat ontbreekt behalve wat de
    gebruiker weghaalde (dat komt in `offered_again`); met `only` precies die sleutels, ook als ze weggehaald waren.

    Met `database` (de uitkomst van `check_database`): is de database niet bereikbaar, dan wordt niets geladen
    (`unreachable`); een laag op een tabel die de controle niet vond wordt niet geladen (`missing_table`). Een laag
    die na het laden niet geldig is, gaat er weer uit (`not_valid`). Een nieuwe laag komt er alleen voor een sleutel
    zonder enige laag. Een ongeldige laag van dit motomo-project die er al staat wordt nooit vervangen of weggehaald:
    na een controle die "bereikbaar" zei, en als zijn tabel er is, wordt zijn bron ter plekke opnieuw gezet (`_herstel`:
    `repaired`, of `still_invalid` als hij ongeldig blijft). Zonder controle wordt niets hersteld.

    Met `own_styles` (de uitkomst van `read_own_defaults`): een nieuwe laag op een tabel in `motomo_data` met een eigen
    standaard krijgt die als actieve stijl (`_eigen_stijl`: `own_style`, of `own_style_failed` als de QML niet past).
    Een laag die er al stond of hersteld wordt, houdt zijn stijl. Alleen op de hoofdthread."""
    bronlagen = _lees(qgz)
    aanwezig = keys_in(project, project_id)
    in_bereik = {b.source.key for b in bronlagen} if only is None else set(only)
    kapot = [
        la
        for la in _motomo_lagen(project, project_id)
        if la.customProperty(KEY_PROPERTY) in in_bereik and not is_valid(la)
    ]
    weg = set(removed_keys(project, project_id))
    overgeslagen = tuple(b.source.key for b in bronlagen if b.source.key in aanwezig)
    ontbrekend = [b for b in bronlagen if b.source.key not in aanwezig]
    if only is None:
        nieuw = [b for b in ontbrekend if b.source.key not in weg]
        opnieuw = tuple(b.source.key for b in ontbrekend if b.source.key in weg)
    else:
        gevraagd = set(only)
        nieuw = [b for b in ontbrekend if b.source.key in gevraagd]
        opnieuw = ()
    volgorde = {b.source.key: n for n, b in enumerate(bronlagen)}
    kapotte_sleutels = _in_volgorde({la.customProperty(KEY_PROPERTY) for la in kapot}, volgorde)
    if not nieuw and not kapot:
        return ImportResult((), overgeslagen, opnieuw)
    if database is not None and not database.reachable:
        return ImportResult(
            (), overgeslagen, opnieuw, unreachable=tuple(b.source.key for b in nieuw) + kapotte_sleutels
        )
    per_sleutel = {b.source.key: b for b in bronlagen}
    hersteld, blijft, blijft_zonder_tabel = _herstel(kapot, per_sleutel, database, authcfg)
    zonder_tabel: tuple[str, ...] = ()
    if database is not None:
        zonder_tabel = tuple(
            b.source.key for b in nieuw if _te_controleren(database, b) and not _heeft_tabel(database, b.source)
        )
        nieuw = [b for b in nieuw if b.source.key not in zonder_tabel]
    if not nieuw:
        return ImportResult(
            (),
            overgeslagen,
            opnieuw,
            missing_table=zonder_tabel,
            repaired=hersteld,
            still_invalid=blijft,
            still_missing_table=blijft_zonder_tabel,
        )

    leeg = not project.mapLayers() and not project.isDirty()
    entiteit_van = _entiteit_per_tabel(entities)
    with tempfile.TemporaryDirectory(prefix="motomo-") as map_:
        pad = os.path.join(map_, "motomo.qgz")
        with open(pad, "wb") as bestand:
            bestand.write(qgz)
        bron = QgsProject()
        if not bron.read(pad, Qgis.ProjectReadFlags(Qgis.ProjectReadFlag.DontResolveLayers)):
            raise ProjectFileError("Het QGIS-project kon niet worden gelezen.")
        service = tls.service_for(authcfg)
        geladen, tijdelijk = _laad(bron, nieuw, project, authcfg, service)
        # Nog zonder motomo-eigenschappen: RemovalTracker telt het weghalen niet als weghalen door de gebruiker.
        geldig = [is_valid(la) for la in geladen]  # vóór het weghalen: daarna bestaan de ongeldige lagen niet meer
        ongeldig = tuple(b.source.key for b, ja in zip(nieuw, geldig) if not ja)
        if ongeldig:
            project.removeMapLayers([la.id() for la, ja in zip(geladen, geldig) if not ja])
        nieuw = [b for b, ja in zip(nieuw, geldig) if ja]
        nieuwe_lagen = [la for la, ja in zip(geladen, geldig) if ja]
        if not nieuw:
            project.layerTreeRoot().removeChildNode(tijdelijk)
            return ImportResult(
                (),
                overgeslagen,
                opnieuw,
                missing_table=zonder_tabel,
                not_valid=ongeldig,
                repaired=hersteld,
                still_invalid=blijft,
                still_missing_table=blijft_zonder_tabel,
            )
        if leeg:
            project.setCrs(bron.crs())
            kaartbeeld = bron.viewSettings().defaultViewExtent()
            if not kaartbeeld.isNull() and not kaartbeeld.isEmpty():
                project.viewSettings().setDefaultViewExtent(kaartbeeld)

    groep_bestond = _bestaande_projectgroep(project, project_id) is not None
    met_eigen: list[str] = []
    zonder_eigen: list[str] = []
    gelukt = False
    try:
        groep = _projectgroep(project, project_id, project_name)
        for b, laag in zip(nieuw, nieuwe_lagen):
            eigenschappen = {
                PROJECT_PROPERTY: project_id,
                KEY_PROPERTY: b.source.key,
                ENTITY_PROPERTY: entiteit_van.get(b.source.table, ""),
            }
            # Vóór de eigen stijl: de stijl van motomo wordt bewaard zodra de eigen stijl de actieve wordt, en QGIS zet
            # bij terugschakelen de eigenschappen uit die bewaarde stijl op de laag. En erna: een QML neemt de
            # eigenschappen mee van de laag waarop hij gemaakt is, ook `motomo/project` en `motomo/key`, en QGIS zet
            # die bij het inlezen op de laag (gemeten in 3.44 en 4.4, docs/METING.md).
            for naam, waarde in eigenschappen.items():
                laag.setCustomProperty(naam, waarde)
            eigen = _eigen_standaard(b, own_styles)
            if eigen is not None:
                (met_eigen if _eigen_stijl(laag, eigen) else zonder_eigen).append(b.source.key)
                for naam, waarde in eigenschappen.items():
                    laag.setCustomProperty(naam, waarde)
        # De eigen tekenvolgorde van QGIS zet de plugin nooit zelf aan. Staat hij aan, dan volgt de boom het
        # bronproject en krijgen de nieuwe lagen hun plek in die volgorde; staat hij uit, dan tekent QGIS in de
        # volgorde van de boom en zetten we de lagen daar in de tekenvolgorde van het bronproject.
        eigen_volgorde = project.layerTreeRoot().hasCustomLayerOrder()
        if eigen_volgorde:
            plaats = {b.source.key: b.tree_index for b in bronlagen}
        else:
            plaats = {b.source.key: n for n, b in enumerate(bronlagen)}  # _lees geeft ze in tekenvolgorde
        for b, laag in sorted(zip(nieuw, nieuwe_lagen), key=lambda paar: plaats[paar[0].source.key]):
            _verplaats(project, laag, _subgroep(groep, _doelgroep(b, project_name)), plaats)
        project.layerTreeRoot().removeChildNode(tijdelijk)  # leeg: alle lagen zijn verplaatst
        if eigen_volgorde:
            _tekenvolgorde(project, project_id, [b.source.key for b in bronlagen], {la.id() for la in nieuwe_lagen})
        gelukt = True
    finally:
        if not gelukt:
            _ruim_op(project, project_id, groep_bestond)
    toegevoegd = tuple(b.source.key for b in nieuw)
    if weg & set(toegevoegd):
        project.writeEntry(
            SCOPE, _verwijderd_pad(project_id), [k for k in removed_keys(project, project_id) if k not in toegevoegd]
        )
    zonder_service = service is None and any(_controleert_certificaat(la) for la in nieuwe_lagen)
    if zonder_service:
        QgsMessageLog.logMessage(ZONDER_SERVICE_LOG, "motomo", Qgis.MessageLevel.Warning)
    return ImportResult(
        toegevoegd,
        overgeslagen,
        opnieuw,
        zonder_service,
        zonder_tabel,
        ongeldig,
        (),
        hersteld,
        blijft,
        blijft_zonder_tabel,
        tuple(met_eigen),
        tuple(zonder_eigen),
    )


def _eigen_standaard(b: _Bronlaag, eigen: Mapping[tuple[str, str], OwnStyle] | None) -> OwnStyle | None:
    """De eigen standaard voor deze bronlaag: op tabel en geometriekolom, en alleen voor een PostgreSQL-laag op een
    tabel in `motomo_data` (of zonder schema in de bron)."""
    if not eigen or not _op_tabel(b) or b.source.schema not in ("", stijlen.SCHEMA):
        return None
    return eigen.get((b.source.table, QgsDataSourceUri(b.datasource).geometryColumn()))


def _eigen_stijl(laag: QgsMapLayer, stijl: OwnStyle) -> bool:
    """Zet de eigen stijl als benoemde stijl op de laag en maakt hem de actieve; de stijl van motomo blijft staan,
    zodat terugschakelen in QGIS één klik is. Heet de eigen stijl zoals een stijl die er al staat, dan krijgt hij
    "(eigen)" achter zijn naam: er wordt nooit een stijl overschreven. De QML zet ook eigenschappen op de laag, tot en
    met `motomo/key` van de laag waarop de stijl gemaakt is: de aanroeper zet de eigenschappen van motomo ervoor (zo
    zitten ze in de bewaarde stijl van motomo) en erna.
    False als de QML niet te lezen is of niet op deze laag past (QGIS weigert een stijl voor een ander soort
    geometrie); de laag is dan zoals hij was."""
    doc = QDomDocument()
    gelezen = doc.setContent(stijl.qml)
    # PyQt5 geeft een tuple (ok, melding, regel, kolom), PyQt6 een ParseResult dat als bool te lezen is.
    if not (gelezen[0] if isinstance(gelezen, tuple) else bool(gelezen)):
        return False
    beheer = laag.styleManager()
    van_motomo = beheer.currentStyle()
    naam = stijl.name
    while naam in beheer.styles():
        naam = f"{naam} (eigen)"
    if not beheer.addStyleFromLayer(naam) or not beheer.setCurrentStyle(naam):
        beheer.removeStyle(naam)
        return False
    gelukt, _melding = laag.importNamedStyle(doc)
    if not gelukt:
        beheer.setCurrentStyle(van_motomo)
        beheer.removeStyle(naam)
    return bool(gelukt)


def _herstel(
    kapot: list[QgsMapLayer], per_sleutel: dict[str, _Bronlaag], database: DatabaseCheck | None, authcfg: str
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """Zet de bron van elke ongeldige laag opnieuw, met dezelfde naam en provider (`setDataSource`, zonder de
    standaardstijl te laden): laag-id, plek in de boom, stijl, labels en filter blijven (gemeten in 3.44 en 4.4,
    docs/METING.md). Alleen:
    - na een controle die "bereikbaar" zei;
    - als de laag nog op dezelfde tabel en verbinding staat als de bron in het projectbestand van motomo
      (`_zelfde_bron`). Wees de gebruiker hem naar een andere host, service, login of database, dan blijft hij
      onaangeroerd: anders zou hij zijn eigen verbinding kwijtraken, of stil naar een tabel met dezelfde naam in de
      huidige database wijzen;
    - niet als de controle zei dat de tabel ontbreekt (dat kost alleen een verbinding op de hoofdthread).
    Blijft de laag ongeldig, dan krijgt hij zijn oude bron terug. Geeft (hersteld, blijft ongeldig, blijft ongeldig
    omdat de tabel ontbreekt) als sleutels."""
    volgorde = {k: n for n, k in enumerate(per_sleutel)}
    if database is None or not kapot:
        return (), _in_volgorde({la.customProperty(KEY_PROPERTY) for la in kapot}, volgorde), ()
    service = tls.service_for(authcfg)
    hersteld, blijft, zonder_tabel = set(), set(), set()
    for la in kapot:
        sleutel = la.customProperty(KEY_PROPERTY)
        b = per_sleutel.get(sleutel)
        if (
            b is None
            or la.providerType() != "postgres"
            or not _zelfde_bron(la.source(), b.datasource, authcfg, service)
        ):
            blijft.add(sleutel)
            continue
        if _te_controleren(database, b) and not _heeft_tabel(database, b.source):
            zonder_tabel.add(sleutel)
            continue
        oud = la.source()
        nieuw = _met_authcfg(oud, authcfg, service)
        _zet_bron(la, nieuw)
        if is_valid(la):
            hersteld.add(sleutel)
            continue
        if la.source() != oud:
            _zet_bron(la, oud)  # niets veranderd achterlaten (gemeten: een paar ms, de verbinding faalt direct)
        blijft.add(sleutel)
    # twee lagen op één sleutel: één die weer laadt telt als hersteld
    blijft -= hersteld
    zonder_tabel -= hersteld | blijft
    return _in_volgorde(hersteld, volgorde), _in_volgorde(blijft, volgorde), _in_volgorde(zonder_tabel, volgorde)


def _zet_bron(laag: QgsMapLayer, bron: str) -> None:
    laag.setDataSource(bron, laag.name(), laag.providerType(), QgsDataProvider.ProviderOptions(), False)


def _zelfde_bron(laagbron: str, motomobron: str, authcfg: str, service: str | None) -> bool:
    """Of herstel deze laag mag aanraken: hij staat op dezelfde tabel en database als de bron uit het projectbestand
    van motomo, via een verbinding die van motomo is. Schema, tabel, geometriekolom en database moeten altijd gelijk
    zijn; het filter (`sql=`) en de sleutelkolom zijn van de gebruiker en mogen afwijken. Als verbinding mag:

    (i) de ruwe bron uit het projectbestand, of die met de huidige service en het huidige authcfg (`_met_authcfg`);
    (ii) de service van de plugin met een ander id: `service == tls.service_name(authcfg)` van de laag zelf, zonder
         host, poort of gebruiker. Kent dit profiel die service, dan alleen als host en poort gelijk zijn aan die van
         de service van de huidige login (anders hoort hij bij een andere organisatie); een id dat dit profiel niet
         kent (een projectbestand uit een ander profiel of van een collega) mag;
    (iii) de oude hostvorm zonder service: host en poort van de ruwe bron, zonder gebruiker, met elk authcfg.

    Al het andere (een eigen service of login, een andere host) blijft onaangeroerd."""
    eigen, motomo = QgsDataSourceUri(laagbron), QgsDataSourceUri(motomobron)

    def plek(uri: QgsDataSourceUri) -> tuple[str, ...]:
        return (uri.schema(), uri.table(), uri.geometryColumn(), uri.database())

    def verbinding(uri: QgsDataSourceUri) -> tuple[str, ...]:
        return (uri.host(), uri.port(), uri.service(), uri.authConfigId(), uri.username())

    if plek(eigen) != plek(motomo):
        return False
    if verbinding(eigen) in {
        verbinding(motomo),
        verbinding(QgsDataSourceUri(_met_authcfg(motomobron, authcfg, service))),
    }:
        return True  # (i)
    if eigen.username():
        return False
    laag_service, laag_id = eigen.service(), eigen.authConfigId()
    if not laag_service:  # (iii)
        return (eigen.host(), eigen.port()) == (motomo.host(), motomo.port())
    if eigen.host() or eigen.port() or not laag_id or laag_service != tls.service_name(laag_id):
        return False
    services = tls._eigen_services()
    if services is None:
        return False  # het servicebestand is onleesbaar: niet na te gaan bij welke database de service hoort
    bekend = services.get(laag_service)
    if bekend is None:
        return True  # (ii) verweesd: dit profiel kent het id niet
    huidig = services.get(service) if service else None
    doel = (huidig.get("host"), huidig.get("port")) if huidig else (motomo.host(), motomo.port())
    return (bekend.get("host"), bekend.get("port")) == doel  # (ii) bekend


def bij_login(laagbron: str, login: DbLogin, authcfg: str, service: str | None) -> bool:
    """Of een motomo-laag op de database van deze login staat, met dezelfde maat als herstel (`_zelfde_bron`): dezelfde
    databasenaam op dezelfde host en poort, via een verbinding van motomo. De host telt: elke organisatie heeft een
    eigen host, de databasenaam kan gelijk zijn. Voor elke tabel; of die er is, zegt dit niet."""
    laag, van_login = QgsDataSourceUri(laagbron), QgsDataSourceUri()
    van_login.setConnection(login.host, str(login.port), login.database, "", "")
    van_login.setDataSource(laag.schema(), laag.table(), laag.geometryColumn())
    return _zelfde_bron(laagbron, van_login.uri(False), authcfg, service)


def _in_volgorde(sleutels: Iterable[str], volgorde: dict[str, int]) -> tuple[str, ...]:
    """De sleutels in de tekenvolgorde van het bronproject; onbekende achteraan, op naam."""
    return tuple(sorted(sleutels, key=lambda k: (volgorde.get(k, len(volgorde)), k)))


def _controleert_certificaat(laag: QgsMapLayer) -> bool:
    modus = QgsDataSourceUri(laag.source()).sslMode()
    return modus in (QgsDataSourceUri.SslMode.SslVerifyCa, QgsDataSourceUri.SslMode.SslVerifyFull)


def _doelgroep(b: _Bronlaag, project_name: str) -> str | None:
    """De subgroep in de projectgroep. Een hoofdgroep van het bronproject die heet als het project wordt geen
    subgroep: de lagen daaruit komen direct in de projectgroep (anders `Gelderland/Gelderland`)."""
    if b.group_path == (project_name,):
        return None
    return b.source.group


def _ruim_op(project: QgsProject, project_id: str, groep_bestond: bool) -> None:
    """Na een fout halverwege: de tijdelijke groep met wat erin staat weg, zonder dat het als weghalen door de gebruiker
    telt, en een projectgroep die deze aanroep maakte en die geen laag kreeg ook."""
    wortel = project.layerTreeRoot()
    for groep in [g for g in wortel.findGroups(True) if g.customProperty(TEMP_PROPERTY)]:
        for knoop in groep.findLayers():
            if knoop.layer() is not None:
                for eigenschap in (PROJECT_PROPERTY, KEY_PROPERTY, ENTITY_PROPERTY):
                    knoop.layer().removeCustomProperty(eigenschap)
        groep.parent().removeChildNode(groep)
    groep = _bestaande_projectgroep(project, project_id)
    if groep is not None and not groep_bestond and not groep.findLayers():
        groep.parent().removeChildNode(groep)


def _entiteit_per_tabel(entities: Iterable[Entity]) -> dict[str, str]:
    uit: dict[str, str] = {}
    for e in entities:
        if e.table:
            uit[e.table] = e.entity
        for a in e.aspects:
            if a.table:
                uit[a.table] = e.entity
    return uit


def _laad(
    bron: QgsProject, nieuw: list[_Bronlaag], project: QgsProject, authcfg: str, service: str | None
) -> tuple[list[QgsMapLayer], QgsLayerTreeGroup]:
    """Laadt de lagen via een QLR-document met authcfg in de bron, in een tijdelijke groep die de aanroeper leeg
    haalt en weghaalt. Geeft de lagen in de volgorde van `nieuw`."""
    knopen = []
    for b in nieuw:
        knoop = bron.layerTreeRoot().findLayer(b.layer_id)
        if knoop is None:
            raise ProjectFileError("Het QGIS-project is onvolledig.")
        knopen.append(knoop)
    doc = QDomDocument("qgis-layer-definition")
    ok, fout = QgsLayerDefinition.exportLayerDefinition(doc, knopen, QgsReadWriteContext())
    if not ok:
        raise ProjectFileError(fout or "Het QGIS-project kon niet worden overgenomen.")
    _zet_authcfg(doc, authcfg, service)
    tijdelijk = project.layerTreeRoot().addGroup("motomo")
    tijdelijk.setCustomProperty(TEMP_PROPERTY, "1")
    ok, fout = QgsLayerDefinition.loadLayerDefinition(doc, project, tijdelijk, QgsReadWriteContext())
    geladen = [k.layer() for k in tijdelijk.findLayers()]
    klopt = len(geladen) == len(nieuw) and all(
        la is not None and la.name() == b.source.name for la, b in zip(geladen, nieuw)
    )
    if not ok or not klopt:
        project.layerTreeRoot().removeChildNode(tijdelijk)  # haalt ook wat wel geladen was weer weg
        raise ProjectFileError(fout or "Het QGIS-project kon niet worden overgenomen.")
    return geladen, tijdelijk


def _zet_authcfg(doc: QDomDocument, authcfg: str, service: str | None = None) -> None:
    """Zet `authcfg` in elke laagbron van het document; een login in de bron (die er niet hoort) gaat eruit. Met een
    service (`tls.ensure_service`) worden host, poort en sslmode `service=...`: die staan dan in de service, met een
    blijvend `sslrootcert`, zodat de laag na een verbroken verbinding weer verbindt (docs/METING.md, "TLS")."""

    def bron(tekst: str) -> str:
        return _met_authcfg(tekst, authcfg, service)

    bronnen = doc.elementsByTagName("datasource")
    for i in range(bronnen.count()):
        element = bronnen.at(i).toElement()
        tekst = element.text()
        if "table=" not in tekst:
            continue
        while element.hasChildNodes():
            element.removeChild(element.firstChild())
        element.appendChild(doc.createTextNode(bron(tekst)))
    boom = doc.elementsByTagName("layer-tree-layer")
    for i in range(boom.count()):
        element = boom.at(i).toElement()
        if "table=" in element.attribute("source"):
            element.setAttribute("source", bron(element.attribute("source")))


def _met_authcfg(tekst: str, authcfg: str, service: str | None) -> str:
    """De laagbron met `authcfg` en zonder login; met een service ook zonder host, poort en sslmode (`_zet_authcfg`)."""
    uri = QgsDataSourceUri(tekst)
    if service:
        uri.setConnection(service, uri.database(), "", "", QgsDataSourceUri.SslMode.SslPrefer, authcfg)
    else:
        uri.setUsername("")
        uri.setPassword("")
        uri.setAuthConfigId(authcfg)
    return uri.uri(False)


def _bestaande_projectgroep(project: QgsProject, project_id: str) -> QgsLayerTreeGroup | None:
    for groep in project.layerTreeRoot().findGroups(True):
        if groep.customProperty(PROJECT_PROPERTY) == project_id:
            return groep
    return None


def _projectgroep(project: QgsProject, project_id: str, naam: str) -> QgsLayerTreeGroup:
    bestaand = _bestaande_projectgroep(project, project_id)
    if bestaand is not None:
        return bestaand
    groep = project.layerTreeRoot().insertGroup(0, naam)
    groep.setCustomProperty(PROJECT_PROPERTY, project_id)
    return groep


def _subgroep(groep: QgsLayerTreeGroup, naam: str | None) -> QgsLayerTreeGroup:
    if naam is None:
        return groep
    for kind in groep.children():
        if isinstance(kind, QgsLayerTreeGroup) and kind.customProperty(GROUP_PROPERTY) == naam:
            return kind
    sub = groep.addGroup(naam)
    sub.setCustomProperty(GROUP_PROPERTY, naam)
    return sub


def _verplaats(project: QgsProject, laag: QgsMapLayer, doel: QgsLayerTreeGroup, plaats: dict[str, int]) -> None:
    """Zet de knoop van de laag in `doel`, vóór de eerste motomo-laag met een hogere `plaats` (in de boom of in de
    tekenvolgorde van het bronproject, zie `import_layers`)."""
    knoop = project.layerTreeRoot().findLayer(laag.id())
    eigen = plaats.get(laag.customProperty(KEY_PROPERTY), 0)
    index = len(doel.children())
    for n, kind in enumerate(doel.children()):
        if isinstance(kind, QgsLayerTreeLayer) and kind.layer() is not None and kind.layer() is not laag:
            andere = plaats.get(kind.layer().customProperty(KEY_PROPERTY))
            if andere is not None and andere > eigen:
                index = n
                break
    kopie = knoop.clone()
    doel.insertChildNode(index, kopie)
    knoop.parent().removeChildNode(knoop)


def _tekenvolgorde(project: QgsProject, project_id: str, bronvolgorde: list[str], nieuw: set[str]) -> None:
    """Zet de nieuwe lagen in de eigen tekenvolgorde van het project naast hun buren uit het bronproject; zonder
    buren bovenaan. Alleen voor een project waarin de gebruiker die eigen tekenvolgorde al aanzette."""
    wortel = project.layerTreeRoot()
    huidig = wortel.customLayerOrder()
    volgorde = [la for la in huidig if la.id() not in nieuw]
    per_sleutel: dict[str, list[QgsMapLayer]] = {}
    for la in project.mapLayers().values():
        if la.id() in nieuw and la.customProperty(PROJECT_PROPERTY) == project_id:
            per_sleutel.setdefault(la.customProperty(KEY_PROPERTY), []).append(la)

    def van_project(la: QgsMapLayer, sleutel: str) -> bool:
        return la.customProperty(PROJECT_PROPERTY) == project_id and la.customProperty(KEY_PROPERTY) == sleutel

    for n, sleutel in enumerate(bronvolgorde):
        for la in per_sleutel.get(sleutel, []):
            if not la.isSpatial():
                continue
            index = 0
            for later in bronvolgorde[n + 1 :]:
                treffer = [i for i, x in enumerate(volgorde) if van_project(x, later)]
                if treffer:
                    index = treffer[0]
                    break
            else:
                for eerder in reversed(bronvolgorde[:n]):
                    treffer = [i for i, x in enumerate(volgorde) if van_project(x, eerder)]
                    if treffer:
                        index = treffer[-1] + 1
                        break
            volgorde.insert(index, la)
    wortel.setCustomLayerOrder(volgorde)


# -- de login op de database ----------------------------------------------------------------------------


def ensure_db_authcfg(login: DbLogin, database_id: str) -> str:
    """Maakt of werkt de auth-configuratie "motomo <host>" (Basic) bij met de login, en geeft haar id. Per database
    één configuratie, onder hetzelfde id, zodat de `authcfg` in de lagen van een opgeslagen project blijft kloppen.
    Het wachtwoord staat alleen in QgsAuthManager (versleuteld). Daarnaast de service met host, poort, sslmode en
    wortels voor deze configuratie (`tls.ensure_service`), waar `import_layers` de lagen op zet. Alleen op de
    hoofdthread."""
    authcfg = _authcfg(login, database_id)
    tls.ensure_service(authcfg, login.host, login.port, login.ssl_mode)
    return authcfg


def _authcfg(login: DbLogin, database_id: str) -> str:
    manager = QgsApplication.authManager()
    sleutel = AUTHCFG_SETTING + database_id
    bekend = manager.authSetting(sleutel, "", False)
    cfg = QgsAuthMethodConfig("Basic")
    if isinstance(bekend, str) and bekend and bekend in manager.configIds():
        ok, cfg = manager.loadAuthenticationConfig(bekend, cfg, True)
        if ok:
            _vul(cfg, login)
            if not manager.updateAuthenticationConfig(cfg):
                raise AuthStoreError(AUTH_OPSLAAN_MISLUKT)
            return bekend
        cfg = QgsAuthMethodConfig("Basic")
    _vul(cfg, login)
    ok, cfg = manager.storeAuthenticationConfig(cfg)
    if not ok or not cfg.id():
        raise AuthStoreError(AUTH_OPSLAAN_MISLUKT)
    manager.storeAuthSetting(sleutel, cfg.id(), False)
    return cfg.id()


def _vul(cfg: QgsAuthMethodConfig, login: DbLogin) -> None:
    cfg.setMethod("Basic")
    cfg.setName(f"motomo {login.host}")
    cfg.setConfig("username", login.username)
    cfg.setConfig("password", login.password)


# -- bijhouden wat de gebruiker weghaalt -----------------------------------------------------------------


class RemovalTracker:
    """Onthoudt in het project welke motomo-lagen de gebruiker weghaalt (`motomo/removed/p-<project_id>`), zodat
    `import_layers` ze niet ongevraagd terugzet. Het project sluiten of een ander openen telt niet als weghalen; een
    kopie weghalen terwijl het origineel blijft ook niet."""

    def __init__(self, project: QgsProject):
        self._project = project
        self._wissen = False
        project.layersWillBeRemoved.connect(self._weg)
        project.aboutToBeCleared.connect(self._begin_wissen)
        project.cleared.connect(self._einde_wissen)

    def detach(self) -> None:
        for signaal, slot in (
            (self._project.layersWillBeRemoved, self._weg),
            (self._project.aboutToBeCleared, self._begin_wissen),
            (self._project.cleared, self._einde_wissen),
        ):
            try:
                signaal.disconnect(slot)
            except (TypeError, RuntimeError):
                pass

    def _begin_wissen(self) -> None:
        self._wissen = True

    def _einde_wissen(self) -> None:
        self._wissen = False

    def _weg(self, ids) -> None:
        if self._wissen:
            return
        weg = set(ids)
        per_project: dict[str, set[str]] = {}
        for lid in weg:
            laag = self._project.mapLayer(lid)
            if laag is None:
                continue
            pid, sleutel = laag.customProperty(PROJECT_PROPERTY), laag.customProperty(KEY_PROPERTY)
            if isinstance(pid, str) and pid and isinstance(sleutel, str) and sleutel:
                per_project.setdefault(pid, set()).add(sleutel)
        for pid, sleutels in per_project.items():
            blijft = {la.customProperty(KEY_PROPERTY) for la in _motomo_lagen(self._project, pid) if la.id() not in weg}
            lijst = removed_keys(self._project, pid)
            erbij = [k for k in sorted(sleutels) if k not in blijft and k not in lijst]
            if erbij:
                self._project.writeEntry(SCOPE, _verwijderd_pad(pid), lijst + erbij)
