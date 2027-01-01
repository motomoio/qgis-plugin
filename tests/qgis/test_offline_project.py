# SPDX-License-Identifier: GPL-2.0-or-later
"""Het offline project naast het GeoPackage, uit een open project tegen een echte PostGIS (motomoio/core#4838).

Draait met dezelfde database als test_herverbinden.py (CI-job `herverbinden`, `scripts/ci/postgis-tls.sh`); zonder
die omgeving wordt de module overgeslagen. Het GeoPackage komt uit de echte kopietaak.
"""

import json
import os
import zipfile
from dataclasses import replace

import pytest
from qgis.core import (
    Qgis,
    QgsApplication,
    QgsAuthMethodConfig,
    QgsFeature,
    QgsPrintLayout,
    QgsProject,
    QgsPropertyDefinition,
    QgsRelation,
    QgsRelationContext,
    QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtXml import QDomDocument
from test_herverbinden import (
    BEHEER,
    HOST,
    PID,
    WACHTWOORD,
    opgezet,  # noqa: F401 - fixture
)
from test_offline_kopie_taak import draai, login_van
from test_ongeldige_laag import beheer

from motomo.core import layers, tls
from motomo.core.offline_inventaris import (
    REDEN_FILTER,
    REDEN_GEEN_LEESRECHT,
    REDEN_LATER_TOEGEVOEGD,
    NietMee,
    inventaris,
    zonder,
)
from motomo.core.offline_kopie import OFFLINE_ACHTERVOEGSEL, paden
from motomo.core.offline_project import (
    EIGENSCHAP,
    GROEP_OVER,
    KOPIE_PROPERTY,
    MISLUKT,
    OPSLAGGROEPEN,
    _filter_werkt,
    schrijf_offline_project,
)
from motomo.tasks.offline_kopie import MOTOMO_KOPIE, KopieFout, OfflineKopieTask

pytestmark = [
    pytest.mark.skipif(not (HOST and WACHTWOORD and BEHEER), reason="geen PostGIS (scripts/ci/postgis-tls.sh)"),
    pytest.mark.echte_lagen,
]

FILTER = "\"id\" = 'vlak'"
NIEUWE_NAAM = "Mijn percelen"


class Opzet:
    """Het open project met zijn lagen, en de offline map die ernaast ontstaat."""

    def __init__(self, lagen, ouder):
        self.project = QgsProject.instance()
        self.lagen = lagen
        self.paden = paden(ouder, "Proef")
        self.authcfg = layers.ensure_db_authcfg(login_van(), "db-herverbinden")

    def laag(self, naam, tabel, kolom="", soort="", filter_=""):
        """Een motomo-laag erbij op `tabel`."""
        geometrie = f"srid=4326 type={soort} " if kolom else ""
        plek = f'"motomo_data"."{tabel}"' + (f" ({kolom})" if kolom else "")
        basis = self.lagen["Perceel"].source().split(" key=")[0]
        laag = QgsVectorLayer(f"{basis} key='id' {geometrie}table={plek}", naam, "postgres")
        assert laag.isValid()
        assert laag.setSubsetString(filter_)
        laag.setCustomProperty(layers.PROJECT_PROPERTY, PID)
        laag.setCustomProperty(layers.KEY_PROPERTY, f"{tabel}|{kolom}|{soort}")
        laag.setCustomProperty(layers.ENTITY_PROPERTY, tabel)
        self.project.addMapLayer(laag)
        self.lagen[naam] = laag
        return laag

    def inventaris(self):
        return inventaris(self.project, [], {PID: "Herverbinden"})

    def kopieer(self, inv, bijgewerkt=dict):
        taak = OfflineKopieTask(inv.mee, self.paden, login_van(), tls.service_for(self.authcfg), bijgewerkt)
        taak.uitkomst = []
        taak.klaar = lambda fout, resultaat: taak.uitkomst.append((fout, resultaat))
        fout, resultaat = draai(taak)
        assert fout is None
        return resultaat

    def maak(self, inv=None, bijgewerkt=dict):
        inv = inv or self.inventaris()
        return schrijf_offline_project(self.project, self.paden, self.kopieer(inv, bijgewerkt), inv)

    def id(self, naam):
        return self.lagen[naam].id()


@pytest.fixture
def opzet(opgezet, tmp_path):  # noqa: F811
    ouder = tmp_path / "kopie"
    ouder.mkdir()
    o = Opzet(opgezet, str(ouder))
    o.project.setTitle("Proefproject")
    o.lagen["Perceel"].setCustomProperty(layers.ENTITY_PROPERTY, "perceel")
    o.laag("Vlakken", "gemengd", "geometrie", "CurvePolygon")
    o.laag("Lijnen", "gemengd", "geometrie", "MultiCurve")
    o.laag("Eén vlak", "gemengd", "geometrie", "Polygon", FILTER)
    relatie = QgsRelation(QgsRelationContext(o.project))
    relatie.setId("eigendom_perceel")
    relatie.setName("Eigendom van perceel")
    relatie.setReferencedLayer(o.id("Perceel"))
    relatie.setReferencingLayer(o.id("Eigendom"))
    relatie.addFieldPair("identificatie", "identificatie")
    o.project.relationManager().addRelation(relatie)
    assert relatie.isValid()
    o.lagen["Perceel"].setName(NIEUWE_NAAM)  # niet opgeslagen
    yield o
    o.lagen.clear()


@pytest.fixture
def offline(opzet, monkeypatch, spion):
    """Leest het offline project in een verse `QgsProject`, zonder service en login van motomo."""
    projecten = []
    beheerder = QgsApplication.authManager()
    login = QgsAuthMethodConfig()
    assert beheerder.loadAuthenticationConfig(opzet.authcfg, login, True)

    def open_():
        assert beheerder.removeAuthenticationConfig(opzet.authcfg)
        monkeypatch.delenv("PGSYSCONFDIR", raising=False)
        monkeypatch.delenv("PGSERVICEFILE", raising=False)
        vragen = len(spion.vragen)
        project = QgsProject()
        assert project.read(opzet.paden.qgz)
        assert len(spion.vragen) == vragen
        projecten.append(project)
        return project

    yield open_
    for project in projecten:
        project.clear()
    if projecten:
        beheerder.storeAuthenticationConfig(login)  # `opgezet` ruimt hem zelf op


def _eigenschappen(doc):
    """{groep: {sleutel}} uit `<properties>` van een projectbestand."""

    def kinderen(element):
        kind = element.firstChildElement()
        while not kind.isNull():
            yield kind
            kind = kind.nextSiblingElement()

    def naam(element):
        return element.attribute("name") or element.tagName()

    def bladen(element, pad):
        eigen = list(kinderen(element))
        if element.hasAttribute("type") or not eigen:
            return {pad}
        return set().union(*(bladen(k, f"{pad}/{naam(k)}") for k in eigen))

    groepen = kinderen(doc.documentElement().firstChildElement("properties"))
    return {naam(g): set().union(*(bladen(k, naam(k)) for k in kinderen(g))) for g in groepen}


def projectbestand(pad):
    with zipfile.ZipFile(pad) as z:
        (naam,) = [n for n in z.namelist() if n.endswith(".qgs")]
        doc = QDomDocument()
        doc.setContent(z.read(naam).decode("utf-8"))
    return doc


def bronnen(pad):
    """{laag-id: bron} zoals ze in het projectbestand staan."""
    lagen = projectbestand(pad).documentElement().firstChildElement("projectlayers").elementsByTagName("maplayer")
    elementen = [lagen.at(i).toElement() for i in range(lagen.count())]
    return {e.firstChildElement("id").text(): e.firstChildElement("datasource").text() for e in elementen}


GROEPEN = ("Digitizing", "Gui", "Legend", "Measurement", "PAL", "Paths", "Proef", "motomo", "PositionPrecision")


def eigenschappen_van(project):
    uit = {}

    def loop(groep, pad):
        for sleutel in project.entryList(groep, pad):
            lezers = (
                project.readEntry,
                project.readListEntry,
                project.readNumEntry,
                project.readDoubleEntry,
                project.readBoolEntry,
            )
            uit[groep, f"{pad}/{sleutel}"] = tuple(lees(groep, f"{pad}/{sleutel}") for lees in lezers)
        for sub in project.subkeyList(groep, pad):
            loop(groep, f"{pad}/{sub}")

    for groep in GROEPEN:
        loop(groep, "")
    return uit


def stijl(laag):
    doc = QDomDocument()
    laag.exportNamedStyle(doc)
    return doc.toString()


def stand(project):
    """Alles wat van het open project gelijk moet blijven.

    Bewust niet: `lastSaveDateTime()` (en daarmee `@project_last_saved`), `lastSaveVersion()`, `saveUser()` en
    `saveUserFullName()`. `QgsProject.write()` zet die, er is geen setter om ze terug te zetten, en de eerstvolgende
    gewone opslag schrijft dezelfde waarden (besluit in motomoio/core#4838)."""
    lagen = project.mapLayers()
    return {
        "bestand": project.fileName(),
        "gewijzigd": project.isDirty(),
        "titel": project.title(),
        "map": (project.homePath(), project.presetHomePath()),
        "metadata": (project.metadata().title(), project.metadata().author(), project.metadata().creationDateTime()),
        "variabelen": project.customVariables(),
        "eigenschappen": eigenschappen_van(project),
        "crs": (project.crs().authid(), project.ellipsoid(), project.backgroundColor().name()),
        "boom": project.layerTreeRoot().dump(),
        "volgorde": [laag.id() for laag in project.layerTreeRoot().layerOrder()],
        "bronnen": {i: (laag.source(), laag.providerType()) for i, laag in lagen.items()},
        "lagen": {i: (laag.name(), laag.isValid(), laag.readOnly()) for i, laag in lagen.items()},
        "filters": {i: laag.subsetString() for i, laag in lagen.items()},
        "laageigenschappen": {
            i: {k: laag.customProperty(k) for k in laag.customPropertyKeys()} for i, laag in lagen.items()
        },
        "stijlen": {i: (laag.styleManager().styles(), stijl(laag)) for i, laag in lagen.items()},
        "bewerking": {i: (laag.isEditable(), laag.isModified(), laag.featureCount()) for i, laag in lagen.items()},
        "relaties": {
            i: (r.name(), r.isValid(), r.fieldPairs()) for i, r in project.relationManager().relations().items()
        },
        "layouts": [layout.name() for layout in project.layoutManager().layouts()],
        "hulpopslag": (project.auxiliaryStorage().fileName(), project.auxiliaryStorage().isValid()),
    }


@pytest.mark.parametrize("gewijzigd", [True, False])
@pytest.mark.parametrize("opgeslagen", [True, False])
def test_open_project_blijft_gelijk(opzet, tmp_path, opgeslagen, gewijzigd):
    project = opzet.project
    project.writeEntry("Proef", "map/sleutel", "waarde")
    kladlaag = QgsVectorLayer("Point?crs=EPSG:4326&field=a:integer", "Klad", "memory")
    project.addMapLayer(kladlaag)
    layout = QgsPrintLayout(project)
    layout.initializeDefaults()
    layout.setName("Kaartblad")
    project.layoutManager().addLayout(layout)
    if opgeslagen:
        assert project.write(str(tmp_path / "open.qgz"))
    assert kladlaag.startEditing()
    assert kladlaag.addFeature(QgsFeature(kladlaag.fields()))  # een bewerking die nog open staat
    project.setDirty(gewijzigd)
    voor = stand(project)
    assert bool(voor["bestand"]) is opgeslagen and voor["gewijzigd"] is gewijzigd
    lagen = {i: laag for i, laag in project.mapLayers().items()}
    schijf = (tmp_path / "open.qgz").read_bytes() if opgeslagen else None

    opzet.maak()

    na = stand(project)
    for onderdeel, waarde in voor.items():
        assert na[onderdeel] == waarde, onderdeel
    assert project.mapLayers() == lagen  # dezelfde laagobjecten
    if opgeslagen:
        assert (tmp_path / "open.qgz").read_bytes() == schijf
    assert kladlaag.rollBack()


def test_een_instelling_die_nog_niet_is_opgeslagen_verandert_de_eigenschappen_niet(opzet, tmp_path):
    """De eigenschap loopt achter op de instelling: `write()` zet er de nieuwe waarde in, en die moet er weer uit."""
    project = opzet.project
    project.writeEntry("Measurement", "/Eigen", "x")
    assert project.write(str(tmp_path / "open.qgz"))
    kleur, selectie = QColor(12, 34, 56), QColor(4, 5, 6, 7)
    project.setBackgroundColor(kleur)
    project.setSelectionColor(selectie)
    project.setDistanceUnits(Qgis.DistanceUnit.Feet)
    # Van elke soort waarde één die `write()` anders zou schrijven, en een lijst.
    project.writeEntry("Measurement", "/DistanceUnits", "eigen tekst")
    project.writeEntryDouble("PAL", "/CandidatesPolygonPerCM", 7.25)
    project.writeEntry("PAL", "/SearchMethod", 3)
    project.writeEntryBool("PAL", "/DrawUnplaced", True)
    project.writeEntry("Digitizing", "/AvoidIntersectionsList", ["a", "b"])
    voor = stand(project)
    assert voor["eigenschappen"]["Gui", "/SelectionColorRedPart"][0] == ("255", True)

    opzet.maak()

    assert stand(project) == voor
    assert (project.backgroundColor(), project.selectionColor()) == (kleur, selectie)
    assert project.distanceUnits() == Qgis.DistanceUnit.Feet


def test_opslaggroepen_zijn_alle_groepen_die_write_zelf_zet(tmp_path):
    """Zet een nieuwe QGIS bij het opslaan ook iets in een andere groep, dan valt dat hier op."""
    leeg = QgsProject()
    assert leeg.write(str(tmp_path / "leeg.qgz"))
    assert set(_eigenschappen(projectbestand(tmp_path / "leeg.qgz"))) - {"Paths"} == set(OPSLAGGROEPEN)


def test_mislukt_het_schrijven_dan_is_het_open_project_hersteld(opzet):
    inv = opzet.inventaris()
    voor = stand(opzet.project)
    # De map bestaat niet: `write()` faalt.
    with pytest.raises(KopieFout) as fout:
        schrijf_offline_project(opzet.project, opzet.paden, (), replace(inv, mee=()))
    assert fout.value.tekst == MISLUKT
    na = stand(opzet.project)
    for onderdeel, waarde in voor.items():
        assert na[onderdeel] == waarde, onderdeel


def test_offline_project_opent_zonder_verbinding(opzet, offline):
    opzet.lagen["Vlakken"].renderer().symbol().setColor(QColor("#123456"))
    inv = opzet.inventaris()
    assert opzet.maak(inv) == ()

    assert sorted(os.listdir(opzet.paden.map)) == ["Proef.gpkg", "Proef.qgz"]
    project = offline()
    tabellen = {laag_id: bron.gpkg_tabel for bron in inv.mee for laag_id in bron.laag_ids}
    assert set(tabellen) == {laag.id() for laag in opzet.lagen.values()}
    in_bestand = bronnen(opzet.paden.qgz)
    for laag_id, tabel in tabellen.items():
        laag = project.mapLayer(laag_id)
        online = opzet.project.mapLayer(laag_id)
        assert laag.isValid() and laag.providerType() == "ogr"
        assert laag.readOnly()
        assert laag.name() == online.name()
        assert in_bestand[laag_id].split("|")[:2] == ["./Proef.gpkg", f"layername={tabel}"]
        for eigenschap in (layers.PROJECT_PROPERTY, layers.KEY_PROPERTY, layers.ENTITY_PROPERTY):
            assert eigenschap in laag.customPropertyKeys()
            assert laag.customProperty(eigenschap) == (online.customProperty(eigenschap) or None)
        assert laag.wkbType() == online.wkbType()
        if laag.isSpatial():
            assert laag.renderer().dump() == online.renderer().dump()
        else:
            assert "geometrytype" not in in_bestand[laag_id]
    assert project.mapLayer(opzet.id("Perceel")).name() == NIEUWE_NAAM
    assert not project.readBoolEntry("Paths", "/Absolute", True)[0]
    tekst = projectbestand(opzet.paden.qgz).toString()
    assert WACHTWOORD not in tekst


def test_filter_en_soort_blijven(opzet, offline):
    aantallen = {naam: laag.featureCount() for naam, laag in opzet.lagen.items()}
    opzet.maak()
    project = offline()

    vlak = project.mapLayer(opzet.id("Eén vlak"))
    assert vlak.subsetString() == FILTER
    assert vlak.featureCount() == aantallen["Eén vlak"] == 1
    for naam, ids in (("Vlakken", {"vlak", "boogvlak"}), ("Lijnen", {"multilijn"}), ("Eén vlak", {"vlak"})):
        laag = project.mapLayer(opzet.id(naam))
        assert {f["id"] for f in laag.getFeatures()} == ids
        assert "|layername=gemengd|" in laag.source()


@pytest.mark.parametrize(
    "soort, ids",
    [
        ("PolygonZ", {2, 3}),
        ("MultiPolygonZ", {2, 3}),
        ("PointZ", {1}),
        ("LineStringZM", {4}),
        ("CurvePolygonZ", {2, 3}),
    ],
)
def test_een_soort_met_hoogte_houdt_zijn_eigen_rijen(opzet, offline, soort, ids):
    """OGR kent de naam `PolygonZ` niet en toont dan stil elke rij."""
    beheer(
        "DROP TABLE IF EXISTS motomo_data.hoogte;"
        "CREATE TABLE motomo_data.hoogte (id integer PRIMARY KEY, geometrie geometry(GeometryZ, 4326));"
        "ALTER TABLE motomo_data.hoogte ALTER geometrie TYPE geometry;"
        "INSERT INTO motomo_data.hoogte SELECT n, ST_SetSRID(w::geometry, 4326) FROM (VALUES (1, 'POINT Z (5 52 1)'), "
        "(2, 'POLYGON Z ((5 52 1, 5.1 52 1, 5.1 52.1 1, 5 52 1))'), "
        "(3, 'MULTIPOLYGON Z (((5 52 1, 5.1 52 1, 5.1 52.1 1, 5 52 1)))'), "
        "(4, 'LINESTRING ZM (5 52 1 7, 5.1 52 1 8)')) v(n, w);"
        "GRANT SELECT ON motomo_data.hoogte TO meting"
    )
    try:
        opzet.laag("Hoogte", "hoogte", "geometrie", soort)
        opzet.maak()
    finally:
        beheer("DROP TABLE motomo_data.hoogte")
    laag = offline().mapLayer(opzet.id("Hoogte"))
    assert {f["id"] for f in laag.getFeatures()} == ids
    assert QgsWkbTypes.hasZ(laag.wkbType())
    assert QgsWkbTypes.flatType(laag.wkbType()) == QgsWkbTypes.flatType(QgsWkbTypes.parseType(soort))


def test_een_laag_zonder_geometrie_houdt_al_zijn_rijen(opzet, offline, capfd):
    """Naast een laag met geometrie op dezelfde tabel deelt hij die tabel: er is geen `geometrytype`, en alle rijen en
    zijn filter blijven. Hij krijgt offline wel geometrie: een `geometrytype=None` toont alleen lege geometrie."""
    opzet.laag("Tabel", "gemengd")
    opzet.laag("Tabel met filter", "gemengd", filter_=FILTER)
    opzet.maak()
    project = offline()
    tabel, gefilterd = (project.mapLayer(opzet.id(n)) for n in ("Tabel", "Tabel met filter"))
    assert "geometrytype" not in tabel.source()
    assert {f["id"] for f in tabel.getFeatures()} == {"vlak", "boogvlak", "multilijn", "leeg"}
    assert gefilterd.subsetString() == FILTER
    assert {f["id"] for f in gefilterd.getFeatures()} == {"vlak"}
    # Met `setSubsetString` na `setDataSource` kon QGIS het bestand voor de volgende lagen even niet openen.
    assert "unable to open database file" not in capfd.readouterr().err


def test_een_met_de_hand_verplaatst_label_blijft_staan(opzet, offline):
    perceel = opzet.lagen["Perceel"]
    sleutel = perceel.fields().field("identificatie")
    hulplaag = opzet.project.auxiliaryStorage().createAuxiliaryLayer(sleutel, perceel)
    perceel.setAuxiliaryLayer(hulplaag)
    soort = QgsPropertyDefinition.StandardPropertyTemplate.Double
    assert hulplaag.addAuxiliaryField(QgsPropertyDefinition("x", "", soort, "labeling"))
    plek = QgsFeature(hulplaag.fields())
    plek["ASPK"], plek["labeling_x"] = "p1", 5.5
    assert hulplaag.addFeature(plek) and hulplaag.save()
    veld = "auxiliary_storage_labeling_x"
    assert [f[veld] for f in perceel.getFeatures()] == [5.5]
    opzet.maak()
    assert [f[veld] for f in offline().mapLayer(perceel.id()).getFeatures()] == [5.5]
    assert [f[veld] for f in perceel.getFeatures()] == [5.5]


def test_over_deze_kopie(opzet, offline):
    opzet.maak()
    project = offline()
    eerste = project.layerTreeRoot().children()[0]
    assert eerste.name() == GROEP_OVER
    (knoop,) = eerste.findLayers()
    kopie = knoop.layer()
    assert kopie.isValid() and kopie.readOnly()
    assert f"layername={MOTOMO_KOPIE}" in kopie.source()
    # Zo vindt een volgende stap de laag terug, ook als de gebruiker hem hernoemt; geen andere laag heeft dit.
    met_eigenschap = {i: la.customProperty(KOPIE_PROPERTY) for i, la in project.mapLayers().items()}
    assert {i: waarde for i, waarde in met_eigenschap.items() if waarde is not None} == {kopie.id(): "1"}
    assert bronnen(opzet.paden.qgz)[kopie.id()] == f"./Proef.gpkg|layername={MOTOMO_KOPIE}"
    assert {f["brontabel"] for f in kopie.getFeatures()} == {"perceel", "meetpunt", "perceel__eigendom", "gemengd"}
    assert project.title() == "Proefproject" + OFFLINE_ACHTERVOEGSEL
    tekst, gevonden = project.readEntry(*EIGENSCHAP)
    assert gevonden and json.loads(tekst) == {"projecten": [{"id": PID, "naam": "Herverbinden"}]}
    relatie = project.relationManager().relation("eigendom_perceel")
    assert relatie.isValid()
    perceel = next(project.mapLayer(opzet.id("Perceel")).getFeatures())
    assert len(list(relatie.getRelatedFeatures(perceel))) == 2


def test_zonder_titel_heet_het_project_naar_de_map(opzet, offline):
    opzet.project.setTitle("")
    opzet.maak()
    assert offline().title() == "Proef" + OFFLINE_ACHTERVOEGSEL


def test_niet_mee_staat_er_niet_in(opzet, offline):
    inv = zonder(opzet.inventaris(), {("meetpunt", "geometry"): REDEN_GEEN_LEESRECHT})
    assert [n.laag_id for n in inv.niet_mee] == [opzet.id("Meetpunt")]
    assert opzet.maak(inv) == ()  # alleen wat er nieuw bij komt
    project = offline()
    assert project.mapLayer(opzet.id("Meetpunt")) is None
    assert project.layerTreeRoot().findLayer(opzet.id("Meetpunt")) is None
    assert opzet.id("Meetpunt") not in projectbestand(opzet.paden.qgz).toString()
    assert opzet.project.mapLayer(opzet.id("Meetpunt")) is opzet.lagen["Meetpunt"]


def test_een_andere_laag_uit_een_bestand_blijft_werken(opzet, offline, tmp_path):
    """De bron staat in het open project relatief aan een andere map."""
    bestand = tmp_path / "eigen.geojson"
    bestand.write_text(
        '{"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {"a": 1}, '
        '"geometry": {"type": "Point", "coordinates": [5, 52]}}]}',
        encoding="utf-8",
    )
    eigen = QgsVectorLayer(str(bestand), "Eigen", "ogr")
    opzet.project.addMapLayer(eigen)
    assert opzet.project.write(str(tmp_path / "open.qgz"))
    opzet.maak()
    laag = offline().mapLayer(eigen.id())
    assert laag.isValid() and laag.featureCount() == 1
    assert not laag.readOnly()


def staat_er_niet_in(project, laag_id):
    return project.mapLayer(laag_id) is None and project.layerTreeRoot().findLayer(laag_id) is None


@pytest.mark.parametrize("filter_", ["\"id\" ~ '^vlak'", "\"id\" ILIKE 'VLAK'", "\"id\"::text = 'vlak'"])
def test_een_laag_met_een_filter_dat_offline_niet_werkt_gaat_niet_mee(opzet, offline, filter_):
    """QGIS neemt het filter aan, en de laag zou offline zonder melding leeg zijn."""
    laag = opzet.laag("Eigen filter", "gemengd", "geometrie", "Polygon", filter_)
    laag.setCustomProperty(layers.PROJECT_PROPERTY, "ander-project")
    assert opzet.maak() == (NietMee(laag.id(), "Eigen filter", REDEN_FILTER),)
    project = offline()
    assert staat_er_niet_in(project, laag.id())
    assert project.mapLayer(opzet.id("Vlakken")).featureCount() == 2  # de tabel en de andere lagen blijven
    # Van dit project staat er geen laag meer in.
    projecten = json.loads(project.readEntry(*EIGENSCHAP)[0])["projecten"]
    assert [p["id"] for p in projecten] == [PID]
    assert opzet.project.mapLayer(laag.id()) is laag


@pytest.mark.parametrize("stuk", ["|option:X=Y", "|layerid=0", "|uniqueGeometryType=yes"])
def test_een_filter_dat_qgis_anders_terugleest_laat_alleen_die_laag_weg(opzet, offline, stuk):
    """Het filter werkt in SQLite, maar QGIS haalt dit stuk eruit: het hoort bij de vorm van een bron van OGR."""
    laag = opzet.laag("Eigen filter", "gemengd", "geometrie", "Polygon", f"\"id\" <> 'a{stuk}'")
    assert opzet.maak() == (NietMee(laag.id(), "Eigen filter", REDEN_FILTER),)
    project = offline()
    assert staat_er_niet_in(project, laag.id())
    assert project.mapLayer(opzet.id("Vlakken")).featureCount() == 2


def test_een_bestand_dat_niet_te_lezen_is_ligt_niet_aan_het_filter(opzet):
    inv = opzet.inventaris()
    opzet.kopieer(inv)
    for gpkg, tabel in ((opzet.paden.gpkg + ".weg", "gemengd"), (opzet.paden.gpkg, "bestaat_niet")):
        with pytest.raises(KopieFout) as fout:
            _filter_werkt(gpkg, tabel, FILTER)
        assert fout.value.tekst == MISLUKT


def test_een_laag_die_er_tijdens_het_kopieren_bij_komt_gaat_niet_mee(opzet, offline):
    inv = opzet.inventaris()
    gekopieerd = opzet.kopieer(inv)
    laag = opzet.laag("Later", "gemengd", "geometrie", "Polygon")
    niet_mee = schrijf_offline_project(opzet.project, opzet.paden, gekopieerd, inv)
    assert niet_mee == (NietMee(laag.id(), "Later", REDEN_LATER_TOEGEVOEGD),)
    project = offline()
    assert staat_er_niet_in(project, laag.id())
    assert "postgres" not in {la.providerType() for la in project.mapLayers().values()}
    assert opzet.project.mapLayer(laag.id()) is laag


def test_een_tabel_die_niet_gekopieerd_is_is_een_fout(opzet):
    inv = opzet.inventaris()
    gekopieerd = opzet.kopieer(replace(inv, mee=inv.mee[:1]))
    with pytest.raises(KopieFout) as fout:
        schrijf_offline_project(opzet.project, opzet.paden, gekopieerd, inv)
    assert fout.value.tekst == MISLUKT
    assert os.listdir(opzet.paden.map) == ["Proef.gpkg"]

