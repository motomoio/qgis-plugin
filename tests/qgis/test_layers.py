# SPDX-License-Identifier: GPL-2.0-or-later
"""Lagen uit het motomo-project overnemen. Zonder echte database: de lagen zijn ongeldig, de tests kijken naar de
boom, de eigenschappen, de bron en de stijl."""

import re
import zipfile
from io import BytesIO
from pathlib import Path

import pytest
from qgis.core import (
    QgsApplication,
    QgsAuthMethodConfig,
    QgsCoordinateReferenceSystem,
    QgsFillSymbol,
    QgsLayerTreeGroup,
    QgsLayerTreeLayer,
    QgsMarkerSymbol,
    QgsProject,
    QgsSingleSymbolRenderer,
    QgsSymbol,
    QgsVectorLayer,
)
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtXml import QDomDocument

from motomo.api.catalog import Aspect, DbLogin, Entity
from motomo.core import layers
from motomo.core.layers import ImportResult, SourceLayer

FIXTURES = Path(__file__).parent / "fixtures"
ZONDER_WHEN = (FIXTURES / "zonder-when.qgz").read_bytes()
REFERENTIE = (FIXTURES / "referentie-4.4.qgz").read_bytes()
PID = "6f1c1d6a-0000-4000-8000-000000000001"
ANDER = "6f1c1d6a-0000-4000-8000-000000000002"
WACHTWOORD = "wachtwoord-dat-nergens-mag-staan"
AUTHCFG = ""

# De tekenvolgorde van zonder-when.qgs (<custom-order>), met tabel, geometriekolom, naam en groep.
VERWACHT = [
    ("meetpunt", "geometrie", "Meetpunt", "Overig"),
    ("perceel", "geometry", "Perceelnummer", "Kadaster"),
    ("perceel", "begrenzing", "Perceel", "Kadaster"),
    ("pand_actueel", "geometrie", "Pand", "BAG"),
    ("bgt_wegdeel", "geometrie", "Wegdeel", "BGT"),
    ('Wijk "Oost"', "Geom", "Wijk <'Oost'>", "Overig"),
    ("perceel__eigendom", "", "eigendom", "Kadaster"),
    ("pand_actueel__gebruik", "", "gebruik", "Overig"),
    ("wijk__x", "", "x", "Overig"),
]


@pytest.fixture(scope="module", autouse=True)
def auth_configuratie():
    """Een echte Basic-configuratie: met een authcfg-id dat niet bestaat laadt QGIS de lagen niet (gemeten)."""
    global AUTHCFG
    manager = QgsApplication.authManager()
    manager.setMasterPassword("testwachtwoord", True)
    cfg = QgsAuthMethodConfig("Basic")
    cfg.setName("motomo test")
    cfg.setConfig("username", "mila")
    cfg.setConfig("password", WACHTWOORD)
    assert manager.storeAuthenticationConfig(cfg)[0]
    AUTHCFG = cfg.id()
    yield
    manager.removeAuthenticationConfig(AUTHCFG)


@pytest.fixture
def project():
    p = QgsProject.instance()
    p.clear()
    volger = layers.RemovalTracker(p)
    yield p
    volger.detach()
    p.clear()


# -- hulpjes ---------------------------------------------------------------------------------------------


def qgs_van(qgz: bytes) -> str:
    with zipfile.ZipFile(BytesIO(qgz)) as z:
        return z.read("motomo.qgs").decode("utf-8")


def qgz_van(qgs: str) -> bytes:
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("motomo.qgs", qgs)
    return buf.getvalue()


def met_extra_laag(qgz: bytes) -> bytes:
    """zonder-when met een kopie van Meetpunt op de tabel `meetpunt_extra`, in de groep Overig."""
    qgs = qgs_van(qgz)
    blok = re.search(r"    <maplayer [^>]*>\s*<id>motomo_meetpunt_geometrie</id>.*?</maplayer>\n", qgs, re.S).group(0)
    nieuw = blok.replace("motomo_meetpunt_geometrie", "motomo_meetpunt_extra_geometrie")
    nieuw = nieuw.replace('"motomo_data"."meetpunt"', '"motomo_data"."meetpunt_extra"')
    nieuw = nieuw.replace("<layername>Meetpunt</layername>", "<layername>Meetpunt extra</layername>")
    qgs = qgs.replace(blok, blok + nieuw)
    boomregel = re.search(
        r'      <layer-tree-layer id="motomo_meetpunt_geometrie"[^\n]*\n(.*?</layer-tree-layer>\n)?', qgs, re.S
    )
    regel = boomregel.group(0)
    nieuwe_regel = (
        regel.replace("motomo_meetpunt_geometrie", "motomo_meetpunt_extra_geometrie")
        .replace("&quot;meetpunt&quot;", "&quot;meetpunt_extra&quot;")
        .replace('name="Meetpunt"', 'name="Meetpunt extra"')
    )
    qgs = qgs.replace(regel, regel + nieuwe_regel)
    qgs = qgs.replace(
        "<item>motomo_meetpunt_geometrie</item>",
        "<item>motomo_meetpunt_geometrie</item>\n      <item>motomo_meetpunt_extra_geometrie</item>",
    )
    return qgz_van(qgs)


def met_hoofdgroep(qgz: bytes, naam: str) -> bytes:
    """zonder-when met alles in één hoofdgroep `naam`, zoals de schrijver van core het project nu maakt; de lagen van
    Overig staan direct in die hoofdgroep."""
    import xml.etree.ElementTree as ET

    wortel = ET.fromstring(qgs_van(qgz))
    boom = wortel.find("layer-tree-group")
    hoofd = ET.Element("layer-tree-group", {"name": naam, "checked": "Qt::Checked", "expanded": "1"})
    for kind in [k for k in boom if k.tag == "layer-tree-group"]:
        boom.remove(kind)
        if kind.get("name") == "Overig":
            hoofd.extend(list(kind))
        else:
            hoofd.append(kind)
    boom.insert(0, hoofd)
    return qgz_van(ET.tostring(wortel, encoding="unicode"))


def met_filter(qgz: bytes) -> bytes:
    """zonder-when met een filter op Wegdeel, zoals de schrijver van core het zet (` sql=` als laatste)."""
    qgs = qgs_van(qgz)
    qgs = qgs.replace(
        '"motomo_data"."bgt_wegdeel" (geometrie)</datasource>',
        '"motomo_data"."bgt_wegdeel" (geometrie) sql="relatieve_hoogteligging" &gt; 0</datasource>',
    )
    qgs = qgs.replace(
        '&quot;motomo_data&quot;.&quot;bgt_wegdeel&quot; (geometrie)"',
        '&quot;motomo_data&quot;.&quot;bgt_wegdeel&quot; (geometrie) sql=&quot;relatieve_hoogteligging&quot; &gt; 0"',
    )
    return qgz_van(qgs)


def motomo_lagen(p, project_id=PID):
    return [la for la in p.mapLayers().values() if la.customProperty(layers.PROJECT_PROPERTY) == project_id]


def per_sleutel(p, project_id=PID):
    return {la.customProperty(layers.KEY_PROPERTY): la for la in motomo_lagen(p, project_id)}


def projectgroepen(p):
    return [g for g in p.layerTreeRoot().findGroups(True) if g.customProperty(layers.PROJECT_PROPERTY)]


def zet_op(p, qgz=ZONDER_WHEN, project_id=PID, naam="Utrecht", **kw):
    return layers.import_layers(qgz, p, project_id, naam, AUTHCFG, **kw)


# -- read_layers -----------------------------------------------------------------------------------------


def test_read_layers_geeft_de_lagen_in_tekenvolgorde_met_tabel_naam_en_groep():
    gelezen = layers.read_layers(ZONDER_WHEN)
    assert all(isinstance(s, SourceLayer) for s in gelezen)
    assert [(s.table, s.key.split("|")[1], s.name, s.group) for s in gelezen] == VERWACHT
    assert [s.key for s in gelezen][:2] == ["meetpunt|geometrie|", "perceel|geometry|"]


def test_read_layers_neemt_het_filter_op_in_de_sleutel():
    wegdeel = next(s for s in layers.read_layers(met_filter(ZONDER_WHEN)) if s.name == "Wegdeel")
    assert wegdeel.key == 'bgt_wegdeel|geometrie|"relatieve_hoogteligging" > 0'


def test_read_layers_van_het_referentieproject_van_qgis_zelf():
    gelezen = layers.read_layers(REFERENTIE)
    assert [(s.table, s.name, s.group) for s in gelezen] == [
        ("meetpunt", "Meetpunt", "Kadaster"),
        ("perceel", "Perceel", "Kadaster"),
        ("perceel__eigendom", "Eigendom", None),
    ]


def test_read_layers_weigert_iets_dat_geen_project_is():
    with pytest.raises(layers.ProjectFileError):
        layers.read_layers(b"geen zip")


# -- eerste keer -----------------------------------------------------------------------------------------


def test_de_eerste_keer_komen_alle_lagen_in_een_groep_met_de_projectnaam(project):
    uitkomst = zet_op(project)
    assert isinstance(uitkomst, ImportResult)
    assert list(uitkomst.added) == [s.key for s in layers.read_layers(ZONDER_WHEN)]
    assert uitkomst.skipped_present == () and uitkomst.offered_again == ()
    [groep] = projectgroepen(project)
    assert groep.name() == "Utrecht"
    assert groep.customProperty(layers.PROJECT_PROPERTY) == PID
    # Zonder eigen tekenvolgorde in het project volgt de boom de tekenvolgorde van het bronproject: Meetpunt (Overig)
    # staat daar bovenaan, dus Overig komt eerst.
    assert [g.name() for g in groep.children() if isinstance(g, QgsLayerTreeGroup)] == [
        "Overig",
        "Kadaster",
        "BAG",
        "BGT",
    ]
    kadaster = next(g for g in groep.children() if g.name() == "Kadaster")
    assert [n.name() for n in kadaster.children()] == ["Perceelnummer", "Perceel", "eigendom"]
    assert len(motomo_lagen(project)) == 9


def test_elke_laag_krijgt_de_eigenschappen_en_authcfg_in_de_bron_zonder_login(project):
    entiteiten = [
        Entity(
            "pand",
            "Pand",
            "geometrie",
            "pand_actueel",
            None,
            (Aspect("gebruik", "Gebruik", "pand_actueel__gebruik", None),),
            (),
        ),
        Entity("perceel", "Perceel", "begrenzing", "perceel", None, (), ()),
    ]
    zet_op(project, entities=entiteiten)
    lagen = per_sleutel(project)
    assert lagen["pand_actueel|geometrie|"].customProperty(layers.ENTITY_PROPERTY) == "pand"
    assert lagen["pand_actueel__gebruik||"].customProperty(layers.ENTITY_PROPERTY) == "pand"
    assert lagen["perceel|begrenzing|"].customProperty(layers.ENTITY_PROPERTY) == "perceel"
    assert lagen["meetpunt|geometrie|"].customProperty(layers.ENTITY_PROPERTY) == ""
    for sleutel, laag in lagen.items():
        assert laag.customProperty(layers.KEY_PROPERTY) == sleutel
        assert f"authcfg={AUTHCFG}" in laag.source()
        assert not re.search(r"\b(user|password)=", laag.source())
        assert "table=" in laag.source()


def test_het_filter_blijft_in_de_bron(project):
    zet_op(project, met_filter(ZONDER_WHEN))
    wegdeel = per_sleutel(project)['bgt_wegdeel|geometrie|"relatieve_hoogteligging" > 0']
    assert wegdeel.source().endswith('sql="relatieve_hoogteligging" > 0')


def test_stijlen_en_de_neutrale_renderer_blijven_behouden(project):
    zet_op(project)
    lagen = per_sleutel(project)
    pand = lagen["pand_actueel|geometrie|"]
    assert pand.renderer().type() == "RuleRenderer"
    assert len(pand.renderer().rootRule().children()) == 7
    assert pand.styleManager().styles() == ["Pand standaard", "Pand status"]
    assert pand.styleManager().currentStyle() == "Pand standaard"
    wijk = lagen['Wijk "Oost"|Geom|']  # een laag zonder motomo-stijl: de vaste grijze renderer uit het bronproject
    assert wijk.renderer().type() == "singleSymbol"
    assert wijk.renderer().symbol().color().name() == bron_kleur_van_wijk()


def bron_kleur_van_wijk() -> str:
    qgs = qgs_van(ZONDER_WHEN)
    blok = qgs[qgs.index("<id>motomo_wijk_geom</id>") :]
    blok = blok[: blok.index("</maplayer>")]
    rgba = re.search(r'<Option type="QString" name="color" value="(\d+),(\d+),(\d+),\d+', blok)
    return QColor(*(int(x) for x in rgba.groups())).name()


# -- de eigen standaardstijl (motomoio/core#4780) -----------------------------------------------------------

PAND = "pand_actueel|geometrie|"
PAND_STIJLEN = ["Pand standaard", "Pand status"]  # wat het project van motomo op de laag zet; de eerste is actief


def qml_met_kleur(kleur: str, vorm: str = "Polygon") -> str:
    """De QML van een laag met één symbool in deze kleur, zoals QGIS hem in `layer_styles` bewaart. Met de eigenschap
    `motomo/key` van een andere laag erin: QGIS schrijft de eigenschappen van de laag mee in de QML."""
    laag = QgsVectorLayer(f"{vorm}?crs=EPSG:4326", "voorbeeld", "memory")
    symbool = QgsFillSymbol if vorm == "Polygon" else QgsMarkerSymbol
    laag.setRenderer(QgsSingleSymbolRenderer(symbool.createSimple({"color": kleur})))
    laag.setCustomProperty(layers.KEY_PROPERTY, "andere|laag|")
    laag.setCustomProperty(layers.PROJECT_PROPERTY, ANDER)
    doc = QDomDocument()
    laag.exportNamedStyle(doc)
    return doc.toString()


def vulkleur(laag) -> str:
    return laag.renderer().symbol().color().name()


def rood(naam="rood") -> layers.OwnStyle:
    return layers.OwnStyle(naam, qml_met_kleur("#ff0000"))


def test_een_nieuwe_laag_krijgt_de_eigen_standaard_en_houdt_de_stijlen_van_motomo(project):
    uitkomst = zet_op(project, own_styles={("pand_actueel", "geometrie"): rood()})
    pand = per_sleutel(project)[PAND]
    assert uitkomst.own_style == (PAND,) and uitkomst.own_style_failed == ()
    assert pand.styleManager().currentStyle() == "rood"
    assert pand.styleManager().styles() == [*PAND_STIJLEN, "rood"]
    assert pand.renderer().type() == "singleSymbol" and vulkleur(pand) == "#ff0000"


def test_terugschakelen_geeft_de_stijl_van_motomo(project):
    zet_op(project, own_styles={("pand_actueel", "geometrie"): rood()})
    pand = per_sleutel(project)[PAND]
    assert pand.styleManager().setCurrentStyle("Pand standaard")
    assert pand.renderer().type() == "RuleRenderer"
    assert len(pand.renderer().rootRule().children()) == 7


def test_de_eigenschappen_van_motomo_komen_niet_uit_de_qml(project):
    zet_op(project, own_styles={("pand_actueel", "geometrie"): rood()})
    pand = per_sleutel(project)[PAND]  # per_sleutel leest `motomo/project` en `motomo/key` van de laag
    assert per_sleutel(project, ANDER) == {}
    pand.styleManager().setCurrentStyle("Pand standaard")
    pand.styleManager().setCurrentStyle("rood")
    assert per_sleutel(project)[PAND] is pand and per_sleutel(project, ANDER) == {}


def test_terugschakelen_naar_de_stijl_van_motomo_houdt_de_eigenschappen_van_motomo(project):
    # De stijl van motomo wordt bewaard op het moment dat de eigen stijl de actieve wordt; QGIS zet bij terugschakelen
    # de eigenschappen uit die bewaarde stijl op de laag. Zonder `motomo/key` zou de volgende Zet op een tweede laag
    # neerzetten.
    zet_op(project, own_styles={("pand_actueel", "geometrie"): rood()})
    pand = per_sleutel(project)[PAND]
    pand.styleManager().setCurrentStyle("Pand standaard")
    assert pand.customProperty(layers.KEY_PROPERTY) == PAND
    assert pand.customProperty(layers.PROJECT_PROPERTY) == PID
    assert zet_op(project, own_styles={("pand_actueel", "geometrie"): rood()}).added == ()
    assert len(motomo_lagen(project)) == len(VERWACHT)


@pytest.mark.parametrize(
    "qml",
    ["<geen qml", "", "<a/>", qml_met_kleur("#ff0000", "Point")],
    ids=["kapotte xml", "leeg", "geen qml", "stijl voor punten"],
)
def test_een_qml_die_niet_past_laat_de_stijl_van_motomo_staan(project, qml):
    uitkomst = zet_op(project, own_styles={("pand_actueel", "geometrie"): layers.OwnStyle("rood", qml)})
    pand = per_sleutel(project)[PAND]
    assert uitkomst.own_style == () and uitkomst.own_style_failed == (PAND,)
    assert PAND in uitkomst.added
    assert pand.styleManager().styles() == PAND_STIJLEN
    assert pand.styleManager().currentStyle() == "Pand standaard"
    assert pand.renderer().type() == "RuleRenderer" and len(pand.renderer().rootRule().children()) == 7


def test_een_naam_die_al_op_de_laag_staat_krijgt_een_achtervoegsel(project):
    zet_op(project, own_styles={("pand_actueel", "geometrie"): rood("Pand standaard")})
    pand = per_sleutel(project)[PAND]
    assert pand.styleManager().currentStyle() == "Pand standaard (eigen)"
    assert sorted(pand.styleManager().styles()) == sorted([*PAND_STIJLEN, "Pand standaard (eigen)"])
    assert vulkleur(pand) == "#ff0000"
    pand.styleManager().setCurrentStyle("Pand standaard")
    assert pand.renderer().type() == "RuleRenderer"


def test_de_standaard_van_de_ene_geometriekolom_komt_niet_op_de_andere(project):
    uitkomst = zet_op(project, own_styles={("perceel", "begrenzing"): rood()})
    lagen = per_sleutel(project)
    assert uitkomst.own_style == ("perceel|begrenzing|",) and uitkomst.own_style_failed == ()
    assert "rood" in lagen["perceel|begrenzing|"].styleManager().styles()
    assert "rood" not in lagen["perceel|geometry|"].styleManager().styles()


def test_een_laag_buiten_motomo_data_krijgt_de_eigen_standaard_niet(project):
    elders = qgz_van(qgs_van(ZONDER_WHEN).replace('"motomo_data"."pand_actueel" (', '"werk"."pand_actueel" ('))
    uitkomst = zet_op(project, elders, own_styles={("pand_actueel", "geometrie"): rood()})
    assert PAND in uitkomst.added
    assert uitkomst.own_style == () and uitkomst.own_style_failed == ()
    assert per_sleutel(project)[PAND].styleManager().styles() == PAND_STIJLEN


def test_een_laag_die_er_al_staat_wordt_niet_aangeraakt(project):
    zet_op(project)
    uitkomst = zet_op(project, own_styles={("pand_actueel", "geometrie"): rood()})
    assert uitkomst.own_style == () and uitkomst.own_style_failed == ()
    assert per_sleutel(project)[PAND].styleManager().styles() == PAND_STIJLEN


def test_zonder_eigen_standaarden_verandert_er_niets(project):
    uitkomst = zet_op(project, own_styles={})
    assert uitkomst.own_style == () and uitkomst.own_style_failed == ()
    assert per_sleutel(project)[PAND].styleManager().styles() == PAND_STIJLEN


def test_zonder_eigen_tekenvolgorde_blijft_die_uit_en_volgt_de_boom_het_bronproject(project):
    """De plugin zet de eigen tekenvolgorde van QGIS nooit aan: dan tekent QGIS in de volgorde van de boom, en die
    zet de plugin in de tekenvolgorde van het bronproject (binnen wat de groepen toelaten)."""
    from qgis.core import QgsVectorLayer

    eigen = QgsVectorLayer("Point?crs=EPSG:4326", "Mijn punten", "memory")
    project.addMapLayer(eigen)
    root = project.layerTreeRoot()
    assert not root.hasCustomLayerOrder()
    zet_op(project)
    assert not root.hasCustomLayerOrder()
    namen = [la.name() for la in root.layerOrder() if la.isSpatial()]
    assert namen == ["Meetpunt", "Wijk <'Oost'>", "Perceelnummer", "Perceel", "Pand", "Wegdeel", "Mijn punten"]


def test_met_eigen_tekenvolgorde_blijft_die_aan_en_komen_de_lagen_op_hun_plek_erin(project):
    from qgis.core import QgsVectorLayer

    eigen = QgsVectorLayer("Point?crs=EPSG:4326", "Mijn punten", "memory")
    project.addMapLayer(eigen)
    root = project.layerTreeRoot()
    root.setHasCustomLayerOrder(True)
    zet_op(project)
    assert root.hasCustomLayerOrder()
    namen = [la.name() for la in root.customLayerOrder()]
    assert namen == ["Meetpunt", "Perceelnummer", "Perceel", "Pand", "Wegdeel", "Wijk <'Oost'>", "Mijn punten"]
    kadaster = next(g for g in projectgroepen(project)[0].children() if g.name() == "Kadaster")
    assert [n.name() for n in kadaster.children()] == ["Perceel", "Perceelnummer", "eigendom"]


def test_een_leeg_project_neemt_het_crs_over_en_een_bestaand_project_niet(project):
    zet_op(project)
    assert project.crs().authid() == "EPSG:28992"

    project.clear()
    project.setCrs(QgsCoordinateReferenceSystem("EPSG:3857"))
    zet_op(project)
    assert project.crs().authid() == "EPSG:3857"


# -- tweede keer en bijhouden ----------------------------------------------------------------------------


def test_een_tweede_keer_voegt_niets_toe(project):
    zet_op(project)
    aantal = len(project.mapLayers())
    uitkomst = zet_op(project)
    assert uitkomst.added == ()
    assert set(uitkomst.skipped_present) == {s.key for s in layers.read_layers(ZONDER_WHEN)}
    assert len(project.mapLayers()) == aantal
    assert len(projectgroepen(project)) == 1


def test_hernoemen_en_verplaatsen_door_de_gebruiker_telt_nog_als_aanwezig(project):
    zet_op(project)
    [groep] = projectgroepen(project)
    groep.setName("Mijn naam")
    pand = per_sleutel(project)["pand_actueel|geometrie|"]
    pand.setName("Huizen")
    knoop = project.layerTreeRoot().findLayer(pand.id())
    project.layerTreeRoot().insertChildNode(0, knoop.clone())
    knoop.parent().removeChildNode(knoop)
    assert project.mapLayer(pand.id()) is pand  # verplaatst, niet verwijderd

    uitkomst = zet_op(project)
    assert uitkomst.added == ()
    assert len(motomo_lagen(project)) == 9
    assert pand.name() == "Huizen"
    assert project.layerTreeRoot().findLayer(pand.id()).parent() is project.layerTreeRoot()
    assert [g.name() for g in projectgroepen(project)] == ["Mijn naam"]


def test_een_gedupliceerde_laag_telt_als_aanwezig(project):
    zet_op(project)
    pand = per_sleutel(project)["pand_actueel|geometrie|"]
    kopie = pand.clone()
    project.addMapLayer(kopie)
    assert kopie.customProperty(layers.KEY_PROPERTY) == "pand_actueel|geometrie|"
    uitkomst = zet_op(project)
    assert uitkomst.added == ()
    assert len(motomo_lagen(project)) == 10


def test_een_verwijderde_laag_wordt_opnieuw_aangeboden_en_komt_terug_met_only(project):
    zet_op(project)
    pand = per_sleutel(project)["pand_actueel|geometrie|"]
    project.removeMapLayer(pand.id())
    uitkomst = zet_op(project)
    assert uitkomst.added == ()
    assert uitkomst.offered_again == ("pand_actueel|geometrie|",)
    assert "pand_actueel|geometrie|" not in per_sleutel(project)

    uitkomst = zet_op(project, only=["pand_actueel|geometrie|"])
    assert uitkomst.added == ("pand_actueel|geometrie|",)
    terug = per_sleutel(project)["pand_actueel|geometrie|"]
    assert project.layerTreeRoot().findLayer(terug.id()).parent().name() == "BAG"
    assert zet_op(project).offered_again == ()  # niet meer als verwijderd onthouden


def test_een_gedupliceerde_laag_verwijderen_is_geen_verwijdering(project):
    zet_op(project)
    pand = per_sleutel(project)["pand_actueel|geometrie|"]
    kopie = pand.clone()
    project.addMapLayer(kopie)
    project.removeMapLayer(kopie.id())
    assert zet_op(project).offered_again == ()


def test_het_project_sluiten_telt_niet_als_verwijderen(project):
    zet_op(project)
    project.clear()
    assert layers.removed_keys(project, PID) == []
    zet_op(project)
    project.removeAllMapLayers()  # de gebruiker haalt alles weg: dat telt wel
    assert len(zet_op(project).offered_again) == 9


def test_een_qgz_met_een_laag_meer_voegt_alleen_die_toe_in_zijn_groep(project):
    zet_op(project)
    uitkomst = zet_op(project, met_extra_laag(ZONDER_WHEN))
    assert uitkomst.added == ("meetpunt_extra|geometrie|",)
    extra = per_sleutel(project)["meetpunt_extra|geometrie|"]
    knoop = project.layerTreeRoot().findLayer(extra.id())
    assert knoop.parent().name() == "Overig"
    assert knoop.parent().parent() is projectgroepen(project)[0]
    namen = [n.name() for n in knoop.parent().children()]
    assert namen.index("Meetpunt extra") == namen.index("Meetpunt") + 1
    assert not project.layerTreeRoot().hasCustomLayerOrder()
    volgorde = [la.name() for la in project.layerTreeRoot().layerOrder()]
    assert volgorde.index("Meetpunt extra") == volgorde.index("Meetpunt") + 1
    assert len([g for g in projectgroepen(project)[0].children() if g.name() == "Overig"]) == 1


def test_missing_layers_geeft_alleen_wat_ontbreekt(project):
    assert len(layers.missing_layers(ZONDER_WHEN, project, PID)) == 9
    zet_op(project)
    assert layers.missing_layers(ZONDER_WHEN, project, PID) == []
    [extra] = layers.missing_layers(met_extra_laag(ZONDER_WHEN), project, PID)
    assert extra.key == "meetpunt_extra|geometrie|"
    assert layers.missing_layers(ZONDER_WHEN, project, ANDER) != []


def test_een_bestaande_laag_houdt_de_renderer_van_de_gebruiker(project):
    zet_op(project)
    pand = per_sleutel(project)["pand_actueel|geometrie|"]
    eigen = QgsSingleSymbolRenderer(QgsSymbol.defaultSymbol(pand.geometryType()))
    pand.setRenderer(eigen)
    bron = pand.source()
    zet_op(project, met_extra_laag(ZONDER_WHEN))
    assert pand.renderer().type() == "singleSymbol"
    assert pand.source() == bron and pand.name() == "Pand"


def test_twee_projecten_met_dezelfde_naam_krijgen_elk_een_eigen_groep(project):
    zet_op(project, project_id=PID, naam="Utrecht")
    uitkomst = zet_op(project, project_id=ANDER, naam="Utrecht")
    assert len(uitkomst.added) == 9
    groepen = projectgroepen(project)
    assert sorted(g.customProperty(layers.PROJECT_PROPERTY) for g in groepen) == sorted([PID, ANDER])
    assert [g.name() for g in groepen] == ["Utrecht", "Utrecht"]
    assert len(motomo_lagen(project, PID)) == 9 and len(motomo_lagen(project, ANDER)) == 9


def test_een_bestaande_projectgroep_wordt_aangevuld_onder_welke_naam_ook(project):
    zet_op(project)
    [groep] = projectgroepen(project)
    groep.setName("Hernoemd")
    zet_op(project, met_extra_laag(ZONDER_WHEN), naam="Utrecht")
    assert [g.name() for g in projectgroepen(project)] == ["Hernoemd"]


def test_het_referentieproject_van_qgis_zelf_met_een_tabel_buiten_een_groep(project):
    uitkomst = zet_op(project, REFERENTIE)
    assert len(uitkomst.added) == 3
    [groep] = projectgroepen(project)
    eigendom = per_sleutel(project)["perceel__eigendom||"]
    assert project.layerTreeRoot().findLayer(eigendom.id()).parent() is groep
    perceel = per_sleutel(project)["perceel|geometry|"]
    assert isinstance(project.layerTreeRoot().findLayer(perceel.id()), QgsLayerTreeLayer)
    assert perceel.styleManager().styles() == ["standaard", "status"]


def test_het_wachtwoord_staat_niet_in_het_opgeslagen_project(project, tmp_path):
    zet_op(project)
    pad = tmp_path / "proef.qgs"
    assert project.write(str(pad))
    inhoud = pad.read_text(encoding="utf-8")
    assert f"authcfg={AUTHCFG}" in inhoud
    assert not re.search(r"\b(user|password)=", inhoud)
    assert WACHTWOORD not in inhoud


# -- een hoofdgroep met de projectnaam en opruimen -------------------------------------------------------


def test_een_hoofdgroep_met_de_projectnaam_wordt_geen_subgroep(project):
    zet_op(project, met_hoofdgroep(ZONDER_WHEN, "Gelderland"), naam="Gelderland")
    [groep] = projectgroepen(project)
    assert groep.name() == "Gelderland"
    subgroepen = [k.name() for k in groep.children() if isinstance(k, QgsLayerTreeGroup)]
    assert subgroepen == ["Kadaster", "BAG", "BGT"]  # in tekenvolgorde: het project heeft geen eigen volgorde
    direct = [k.name() for k in groep.children() if isinstance(k, QgsLayerTreeLayer)]
    assert direct == ["Meetpunt", "Wijk <'Oost'>", "gebruik", "x"]


def test_een_hoofdgroep_met_een_andere_naam_blijft_een_subgroep(project):
    zet_op(project, met_hoofdgroep(ZONDER_WHEN, "Regio"), naam="Gelderland")
    [groep] = projectgroepen(project)
    assert [k.name() for k in groep.children() if isinstance(k, QgsLayerTreeGroup)] == [
        "Regio",  # met Meetpunt, bovenaan in de tekenvolgorde van het bronproject
        "Kadaster",
        "BAG",
        "BGT",
    ]


def test_een_al_dubbel_genest_project_krijgt_niets_erbij_en_niets_verplaatst(project):
    # Zoals de plugin het eerder deed: de hoofdgroep van het bronproject als subgroep in de projectgroep.
    bron = met_hoofdgroep(ZONDER_WHEN, "Gelderland")
    zet_op(project, bron, naam="Gelderland")
    [groep] = projectgroepen(project)
    dubbel = groep.addGroup("Gelderland")
    for knoop in [k for k in groep.children() if isinstance(k, QgsLayerTreeLayer)]:
        dubbel.addChildNode(knoop.clone())
        groep.removeChildNode(knoop)
    voor = boom_beeld(project)
    uitkomst = zet_op(project, bron, naam="Gelderland")
    assert uitkomst.added == ()
    assert boom_beeld(project) == voor


def boom_beeld(project):
    def loop(knoop, pad):
        for kind in knoop.children():
            if isinstance(kind, QgsLayerTreeGroup):
                yield from loop(kind, pad + (kind.name(),))
            else:
                yield pad + (kind.name(),)

    return list(loop(project.layerTreeRoot(), ()))


def test_een_fout_na_het_laden_laat_geen_tijdelijke_groep_en_geen_verwijderingen_achter(project, monkeypatch):
    def stuk(*a, **kw):
        raise RuntimeError("stuk")

    monkeypatch.setattr(layers, "_verplaats", stuk)
    with pytest.raises(RuntimeError):
        zet_op(project)
    assert [g.name() for g in project.layerTreeRoot().findGroups(True)] in ([], ["Utrecht"])
    assert motomo_lagen(project) == []
    assert layers.removed_keys(project, PID) == []


def test_een_fout_bij_de_tekenvolgorde_ruimt_de_tijdelijke_groep_op(project, monkeypatch):
    def stuk(*a, **kw):
        raise RuntimeError("stuk")

    monkeypatch.setattr(layers, "_tekenvolgorde", stuk)
    project.layerTreeRoot().setHasCustomLayerOrder(True)  # alleen dan zet de plugin een tekenvolgorde
    with pytest.raises(RuntimeError):
        zet_op(project)
    assert "motomo" not in [g.name() for g in project.layerTreeRoot().findGroups(True)]


# -- entiteiten zonder laag ------------------------------------------------------------------------------


def test_entiteiten_zonder_laag_op_tabelnaam_met_aspecten():
    bronlagen = layers.read_layers(ZONDER_WHEN)
    entiteiten = [
        Entity("pand", "Pand", "geometrie", "pand_actueel", None, (), ()),  # tabel in het project
        Entity("x", "Iets", None, "ander", None, (Aspect("a", "A", "wijk__x", None),), ()),  # via een aspecttabel
        Entity("fauna", "Faunavoorzieningen", "geometrie", "faunavoorziening", None, (), ()),
        Entity("leeg", "Nog niet gevuld", None, None, None, (), ()),  # geen tabel: niets te zeggen
        Entity("zonder_titel", None, "geometrie", "zonder_titel", None, (), ()),
    ]
    assert [e.entity for e in layers.entities_without_layer(bronlagen, entiteiten)] == ["fauna", "zonder_titel"]


# -- de login op de database -----------------------------------------------------------------------------


def db_login(wachtwoord=WACHTWOORD, gebruiker="mila_r"):
    return DbLogin(gebruiker, wachtwoord, "data-utrecht.db.motomo.invalid", 5432, "data", "verify-full")


def basic(authcfg):
    cfg = QgsAuthMethodConfig()
    ok, cfg = QgsApplication.authManager().loadAuthenticationConfig(authcfg, cfg, True)
    assert ok
    return cfg


def test_ensure_db_authcfg_maakt_een_basic_configuratie_met_de_login():
    authcfg = layers.ensure_db_authcfg(db_login(), "db-test-1")
    try:
        cfg = basic(authcfg)
        assert cfg.method() == "Basic"
        assert cfg.name() == "motomo data-utrecht.db.motomo.invalid"
        assert cfg.config("username") == "mila_r"
        assert cfg.config("password") == WACHTWOORD
    finally:
        QgsApplication.authManager().removeAuthenticationConfig(authcfg)


def test_een_nieuw_wachtwoord_werkt_dezelfde_configuratie_bij():
    eerste = layers.ensure_db_authcfg(db_login(), "db-test-2")
    try:
        tweede = layers.ensure_db_authcfg(db_login("nieuw-geheim"), "db-test-2")
        assert tweede == eerste
        assert basic(eerste).config("password") == "nieuw-geheim"
        namen = [QgsApplication.authManager().availableAuthMethodConfigs()[i].name() for i in [eerste]]
        assert namen == ["motomo data-utrecht.db.motomo.invalid"]
    finally:
        QgsApplication.authManager().removeAuthenticationConfig(eerste)


def test_een_weggehaalde_configuratie_wordt_opnieuw_gemaakt():
    eerste = layers.ensure_db_authcfg(db_login(), "db-test-3")
    QgsApplication.authManager().removeAuthenticationConfig(eerste)
    tweede = layers.ensure_db_authcfg(db_login(), "db-test-3")
    try:
        assert basic(tweede).config("password") == WACHTWOORD
    finally:
        QgsApplication.authManager().removeAuthenticationConfig(tweede)


def test_het_wachtwoord_staat_niet_in_qsettings():
    from qgis.PyQt.QtCore import QSettings

    authcfg = layers.ensure_db_authcfg(db_login(), "db-test-4")
    try:
        instellingen = QSettings()
        for sleutel in instellingen.allKeys():
            assert WACHTWOORD not in str(instellingen.value(sleutel))
    finally:
        QgsApplication.authManager().removeAuthenticationConfig(authcfg)


def test_zonder_bruikbare_kluis_een_fout_zonder_het_wachtwoord(monkeypatch):
    manager = QgsApplication.authManager()
    monkeypatch.setattr(manager.__class__, "storeAuthenticationConfig", lambda self, cfg, overwrite=False: (False, cfg))
    with pytest.raises(layers.AuthStoreError) as fout:
        layers.ensure_db_authcfg(db_login(), "db-test-5")
    assert WACHTWOORD not in str(fout.value)
    assert "hoofdwachtwoord" in str(fout.value)


# -- de service met host, sslmode en wortels (docs/METING.md, "TLS") ------------------------------------


@pytest.fixture
def services(tmp_path, monkeypatch):
    from motomo.core import tls

    monkeypatch.setattr(tls, "pg_map", lambda: str(tmp_path / "pg"))
    monkeypatch.setenv("PGSYSCONFDIR", "")  # zo zet monkeypatch hem na de test terug zoals hij was
    monkeypatch.delenv("PGSYSCONFDIR")
    tls.ensure_tls_roots()
    return tls


def test_met_een_service_staan_host_en_sslmode_niet_in_de_bron(project, services):
    naam = services.ensure_service(AUTHCFG, "data-utrecht.db.motomo.invalid", 5432, "verify-full")
    zet_op(project, met_filter(ZONDER_WHEN))
    lagen = per_sleutel(project)
    assert len(lagen) == 9
    for laag in lagen.values():
        bron = laag.source()
        assert f"service='{naam}'" in bron
        assert f"authcfg={AUTHCFG}" in bron
        assert "dbname='o\\'brien'" in bron
        assert not re.search(r"\b(host|port|sslmode|sslrootcert|user|password)=", bron)
    assert (
        lagen['bgt_wegdeel|geometrie|"relatieve_hoogteligging" > 0']
        .source()
        .endswith('sql="relatieve_hoogteligging" > 0')
    )


def test_zonder_service_blijft_de_bron_zoals_hij_was(project, services):
    # Geen service voor deze authcfg (of PGSYSCONFDIR van de gebruiker): host en sslmode uit het motomo-project.
    zet_op(project)
    for laag in motomo_lagen(project):
        assert "host=db.example" in laag.source()
        assert "service=" not in laag.source()


def test_ensure_db_authcfg_maakt_ook_de_service(services):
    authcfg = layers.ensure_db_authcfg(db_login(), "db-test-6")
    try:
        assert services.service_for(authcfg) == services.service_name(authcfg)
        inhoud = (Path(services.pg_map()) / "pg_service.conf").read_text(encoding="utf-8")
        naam = services.service_name(authcfg)
        sectie = f"[{naam}]\nhost=data-utrecht.db.motomo.invalid\nport=5432\nsslmode=verify-full\n"
        assert sectie in inhoud
        assert WACHTWOORD not in inhoud
        assert "mila_r" not in inhoud
    finally:
        QgsApplication.authManager().removeAuthenticationConfig(authcfg)


def met_verify_full(qgz: bytes) -> bytes:
    """Het project zoals motomo het levert: sslmode=verify-full in elke bron."""
    return qgz_van(qgs_van(qgz).replace("sslmode=disable", "sslmode=verify-full"))


def test_zonder_service_met_verify_full_meldt_import_layers_de_terugval(project):
    # Review I6: de oude bron (verify-full zonder service) mag niet stil terugvallen.
    uitkomst = zet_op(project, met_verify_full(ZONDER_WHEN))
    assert uitkomst.without_service
    assert all("sslmode=verify-full" in la.source() for la in motomo_lagen(project))


def test_zonder_certificaatcontrole_is_er_niets_te_melden(project):
    assert not zet_op(project).without_service  # de fixture heeft sslmode=disable


def test_met_service_geen_terugval(project, services):
    services.ensure_service(AUTHCFG, "db.example", 5432, "verify-full")
    assert not zet_op(project, met_verify_full(ZONDER_WHEN)).without_service


def test_ensure_db_authcfg_lukt_ook_als_de_service_niet_geschreven_kan_worden(services, monkeypatch):
    # Review I3: een schrijffout in de profielmap is de terugval (oude bron), geen "Zet op mislukt".
    def vol(pad, tekst):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(services, "_schrijf", vol)
    authcfg = layers.ensure_db_authcfg(db_login(), "db-test-7")
    try:
        assert authcfg
        assert services.service_for(authcfg) is None
    finally:
        QgsApplication.authManager().removeAuthenticationConfig(authcfg)


# -- ongeldige lagen (motomoio/core#4431) ----------------------------------------------------------------

# De database van de lagen in zonder-when.qgz, zoals check_database hem noteert.
VERBINDING = ("db.example", "5432", "o'brien", "")


def controle(tabellen):
    return layers.DatabaseCheck(True, frozenset(tabellen), VERBINDING)


@pytest.mark.echte_lagen
def test_een_laag_die_na_het_laden_ongeldig_is_komt_niet_in_het_project(project):
    # Geen database (host db.example): elke laag is na het laden ongeldig.
    uitkomst = zet_op(project)
    assert uitkomst.added == ()
    assert set(uitkomst.not_valid) == {s.key for s in layers.read_layers(ZONDER_WHEN)}
    assert project.mapLayers() == {}
    assert project.layerTreeRoot().children() == []
    assert layers.removed_keys(project, PID) == []


def zoals_013(project, monkeypatch):
    """De lagen ongeldig in het project, zoals 0.1.3 ze neerzette (of zoals ze na openen zonder netwerk zijn)."""
    with monkeypatch.context() as m:
        m.setattr(layers, "is_valid", lambda laag: True)
        zet_op(project)
    return {la.id() for la in project.mapLayers().values()}


@pytest.mark.echte_lagen
def test_een_ongeldige_motomo_laag_is_niet_nieuw_maar_niet_geladen(project, monkeypatch):
    zoals_013(project, monkeypatch)
    alle = {s.key for s in layers.read_layers(ZONDER_WHEN)}
    assert layers.keys_in(project, PID) == alle
    assert layers.valid_keys_in(project, PID) == set()
    assert layers.invalid_keys_in(project, PID) == alle
    assert layers.missing_layers(ZONDER_WHEN, project, PID) == []


@pytest.mark.echte_lagen
def test_zonder_controle_wordt_een_ongeldige_laag_niet_aangeraakt(project, monkeypatch):
    ids = zoals_013(project, monkeypatch)
    uitkomst = zet_op(project)
    assert uitkomst.added == () and uitkomst.repaired == ()
    assert len(uitkomst.still_invalid) == 9
    assert {la.id() for la in project.mapLayers().values()} == ids


@pytest.mark.echte_lagen
def test_een_ongeldige_laag_die_niet_herstelt_blijft_staan_en_er_komt_geen_tweede_bij(project, monkeypatch):
    ids = zoals_013(project, monkeypatch)
    alle = {("motomo_data", s.table) for s in layers.read_layers(ZONDER_WHEN)}
    uitkomst = zet_op(project, database=controle(alle))  # bereikbaar volgens de controle, maar db.example bestaat niet
    assert uitkomst.added == () and uitkomst.repaired == ()
    assert len(uitkomst.still_invalid) == 9
    assert {la.id() for la in project.mapLayers().values()} == ids
    assert layers.removed_keys(project, PID) == []


@pytest.mark.echte_lagen
def test_een_onbereikbare_database_noemt_ook_de_ongeldige_lagen(project, monkeypatch):
    ids = zoals_013(project, monkeypatch)
    uitkomst = zet_op(project, database=layers.DatabaseCheck(reachable=False))
    assert len(uitkomst.unreachable) == 9 and uitkomst.still_invalid == ()
    assert {la.id() for la in project.mapLayers().values()} == ids


def test_lagen_op_een_tabel_die_de_controle_niet_vond_worden_niet_geladen(project, monkeypatch):
    geladen = []
    echt = layers._laad

    def laad(bron, nieuw, *a, **kw):
        geladen.extend(b.source.key for b in nieuw)
        return echt(bron, nieuw, *a, **kw)

    monkeypatch.setattr(layers, "_laad", laad)
    uitkomst = zet_op(project, database=controle({("motomo_data", "perceel"), ("public", "meetpunt")}))
    assert set(uitkomst.added) == {"perceel|geometry|", "perceel|begrenzing|"} == set(geladen)
    assert len(uitkomst.missing_table) == 7 and "meetpunt|geometrie|" in uitkomst.missing_table
    assert set(per_sleutel(project)) == {"perceel|geometry|", "perceel|begrenzing|"}
    assert layers.removed_keys(project, PID) == []


def test_een_onbekende_tabellenlijst_laadt_alles(project):
    uitkomst = zet_op(project, database=layers.DatabaseCheck(True, None, VERBINDING))
    assert len(uitkomst.added) == 9 and uitkomst.missing_table == ()


def test_een_onbereikbare_database_laadt_niets(project, monkeypatch):
    monkeypatch.setattr(layers, "_laad", lambda *a, **kw: pytest.fail("geladen zonder database"))
    uitkomst = zet_op(project, database=layers.DatabaseCheck(reachable=False))
    assert uitkomst.added == () and len(uitkomst.unreachable) == 9
    assert project.mapLayers() == {} and project.layerTreeRoot().children() == []


def test_een_weggehaalde_laag_die_wordt_overgeslagen_blijft_weggehaald(project):
    zet_op(project)
    sleutel = "meetpunt|geometrie|"
    project.removeMapLayer(per_sleutel(project)[sleutel])
    uitkomst = zet_op(project, only=[sleutel], database=controle(()))
    assert uitkomst.missing_table == (sleutel,)
    assert layers.removed_keys(project, PID) == [sleutel]


def met_andere_bronnen(qgz: bytes) -> bytes:
    """zonder-when met Meetpunt uit een GeoPackage (provider ogr), Wegdeel op een subquery en eigendom op een andere
    database: geen van drieën staat in de tabellenlijst van de gecontroleerde database."""
    qgs = qgs_van(qgz)
    blok = re.search(r"    <maplayer [^>]*>\s*<id>motomo_meetpunt_geometrie</id>.*?</maplayer>\n", qgs, re.S).group(0)
    nieuw = re.sub(
        r"<datasource>[^<]*</datasource>",
        "<datasource>/data.example/meetpunt.gpkg|layername=meetpunt</datasource>",
        blok,
    )
    nieuw = nieuw.replace(">postgres</provider>", ">ogr</provider>")
    qgs = qgs.replace(blok, nieuw)
    qgs = re.sub(
        r'(<layer-tree-layer id="motomo_meetpunt_geometrie"[^>]*providerKey=")postgres(" source=")[^"]*"',
        r'\1ogr\2/data.example/meetpunt.gpkg|layername=meetpunt"',
        qgs,
    )
    qgs = qgs.replace('"motomo_data"."bgt_wegdeel"', '"(SELECT * FROM motomo_data.bgt_wegdeel)"')
    qgs = qgs.replace(
        "&quot;motomo_data&quot;.&quot;bgt_wegdeel&quot;", "&quot;(SELECT * FROM motomo_data.bgt_wegdeel)&quot;"
    )
    # Eén regel per bron (datasource en lagenboom): alleen die van perceel__eigendom naar een andere host.
    qgs = re.sub(r"host=db\.example(?=[^\n]*perceel__eigendom)", "host=ander.example", qgs)
    return qgz_van(qgs)


def test_lagen_buiten_de_gecontroleerde_database_krijgen_geen_tabelcontrole(project):
    qgz = met_andere_bronnen(ZONDER_WHEN)
    bronnen = {s.name: s.key for s in layers.read_layers(qgz)}
    uitkomst = zet_op(project, qgz, database=controle(()))
    assert {bronnen["Meetpunt"], bronnen["Wegdeel"], bronnen["eigendom"]} <= set(uitkomst.added)
    assert len(uitkomst.missing_table) == 6


@pytest.mark.echte_lagen
def test_een_bestaande_ongeldige_laag_zonder_tabel_wordt_niet_aangeraakt(project, monkeypatch):
    zoals_013(project, monkeypatch)
    bronnen = {la.id(): la.source() for la in project.mapLayers().values()}
    monkeypatch.setattr(layers, "_zet_bron", lambda *a: pytest.fail("verbinding geprobeerd"))
    uitkomst = zet_op(project, database=controle(()))
    assert len(uitkomst.still_missing_table) == 9 and uitkomst.still_invalid == ()
    assert {la.id(): la.source() for la in project.mapLayers().values()} == bronnen


def zet_bron(laag, bron: str) -> None:
    from qgis.core import QgsDataProvider

    laag.setDataSource(bron, laag.name(), laag.providerType(), QgsDataProvider.ProviderOptions(), False)


@pytest.mark.echte_lagen
def test_een_laag_op_een_andere_host_wordt_niet_aangeraakt(project, monkeypatch):
    zoals_013(project, monkeypatch)
    laag = per_sleutel(project)["meetpunt|geometrie|"]
    zet_bron(laag, laag.source().replace("host=db.example", "host=ander.example"))
    bron = laag.source()
    alle = {("motomo_data", s.table) for s in layers.read_layers(ZONDER_WHEN)}
    uitkomst = zet_op(project, database=controle(alle))
    assert per_sleutel(project)["meetpunt|geometrie|"].source() == bron
    assert "meetpunt|geometrie|" in uitkomst.still_invalid


# -- welke bron mag herstel aanraken (herstelronde 3) ---------------------------------------------------

MOTOMO = (
    "dbname='klant' host=data.example port=5432 sslmode=verify-full key='id' table=\"motomo_data\".\"drone\" (geometry)"
)
NU = "nu0001"  # het authcfg van de huidige login; zijn service heet motomo-nu0001


def bron(verbinding: str, tabel: str = '"motomo_data"."drone" (geometry)', db: str = "klant") -> str:
    return f"dbname='{db}' {verbinding} key='id' table={tabel}"


@pytest.fixture
def profielservices(monkeypatch):
    """De eigen services van dit profiel: die van de huidige login en die van een andere organisatie."""
    bekend = {
        "motomo-nu0001": {"host": "data.example", "port": "5432", "sslmode": "verify-full"},
        "motomo-ander01": {"host": "ander.example", "port": "5432", "sslmode": "verify-full"},
        "motomo-oud0001": {"host": "data.example", "port": "5432", "sslmode": "verify-full"},
    }
    monkeypatch.setattr(layers.tls, "_eigen_services", lambda: dict(bekend))


@pytest.mark.parametrize(
    "laagbron",
    [
        bron("service='motomo-nu0001' authcfg=nu0001"),  # (i) zoals de plugin hem nu zou zetten
        bron("host=data.example port=5432 sslmode=verify-full"),  # (i) ruw
        bron("service='motomo-wees999' authcfg=wees999"),  # (ii) een id dat dit profiel niet kent
        bron("service='motomo-oud0001' authcfg=oud0001"),  # (ii) bekend, zelfde host en poort
        bron("host=data.example port=5432 sslmode=verify-full authcfg=ander9"),  # (iii) oude hostvorm
        bron("service='motomo-wees999' authcfg=wees999", '"motomo_data"."drone" (geometry) sql=soort = 1'),  # filter
    ],
    ids=["huidig", "ruw", "verweesd", "bekend-zelfde-host", "hostvorm", "eigen-filter"],
)
def test_herstel_mag_aan_deze_bronnen_komen(profielservices, laagbron):
    assert layers._zelfde_bron(laagbron, MOTOMO, NU, "motomo-nu0001")


@pytest.mark.parametrize(
    "laagbron",
    [
        bron("service='mijn-eigen-dienst' authcfg=nu0001"),  # een eigen service van de gebruiker
        bron("host=ander.example port=5432 sslmode=verify-full authcfg=nu0001"),  # andere host in de hostvorm
        bron("host=data.example port=6543 sslmode=verify-full authcfg=nu0001"),  # andere poort in de hostvorm
        bron("service='motomo-aaa111' authcfg=bbb222"),  # service en authcfg horen niet bij elkaar
        bron("service='motomo-ander01' authcfg=ander01"),  # bekende service van een andere organisatie
        bron("service='motomo-wees999' authcfg=wees999", db="andere_db"),  # andere database
        bron("service='motomo-wees999' authcfg=wees999", '"motomo_data"."perceel" (geometry)'),  # andere tabel
        bron("service='motomo-wees999' host=data.example authcfg=wees999"),  # servicevorm met host
        bron("host=data.example port=5432 user='mila' sslmode=verify-full"),  # eigen gebruiker
    ],
    ids=[
        "eigen-service",
        "andere-host",
        "andere-poort",
        "service-en-id-los",
        "andere-organisatie",
        "andere-database",
        "andere-tabel",
        "service-met-host",
        "eigen-gebruiker",
    ],
)
def test_herstel_blijft_van_deze_bronnen_af(profielservices, laagbron):
    assert not layers._zelfde_bron(laagbron, MOTOMO, NU, "motomo-nu0001")


@pytest.mark.parametrize(
    "laagbron, hoort",
    [
        (bron("service='motomo-nu0001' authcfg=nu0001"), True),
        (bron("service='motomo-nu0001' authcfg=nu0001", '"motomo_data"."perceel" (kruinlijn)'), True),  # elke tabel
        (bron("service='motomo-oud0001' authcfg=oud0001"), True),  # een ouder id voor dezelfde host
        (bron("host=data.example port=5432 sslmode=verify-full authcfg=ander9"), True),
        (bron("service='motomo-ander01' authcfg=ander01"), False),  # andere organisatie, zelfde databasenaam
        (bron("host=ander.example port=5432 sslmode=verify-full authcfg=ander01"), False),
        (bron("service='motomo-nu0001' authcfg=nu0001", db="andere_db"), False),
    ],
)
def test_of_een_laag_bij_de_database_van_de_login_hoort(profielservices, laagbron, hoort):
    login = DbLogin("mila", "geheim", "data.example", 5432, "klant")
    assert layers.bij_login(laagbron, login, NU, "motomo-nu0001") is hoort
