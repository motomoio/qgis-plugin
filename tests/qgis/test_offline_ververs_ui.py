# SPDX-License-Identifier: GPL-2.0-or-later
"""Lagen van een offline kopie verversen vanuit "Mijn projecten", van klik tot melding (motomoio/core#4840).

Zonder database. De kopie is echt: een GeoPackage van GDAL met `motomo_kopie` en een project met lagen erop, met de
sleutels uit het `.qgz` van motomo in `fixtures`. Nagemaakt zijn de dienst (`ZetOpRoutes`), wat de database zou zeggen
(`leesbaar`) en de taak (`NepTaak`): die schrijft niets en doet wat de test zegt. De echte taak staat in
test_offline_ververs_taak.py."""

import json
from types import SimpleNamespace

import pytest
from fakes import json_response
from osgeo import gdal, ogr
from qgis.core import QgsProject, QgsTask, QgsVectorLayer
from qgis.PyQt.QtCore import QCoreApplication, pyqtSignal
from test_layers import met_extra_laag
from test_offline_paneel import entiteit, rijen
from test_projects_tab import (
    BASIS,
    PID,
    PROJECTEN,
    ZONDER,
    pomp,
    tabs_sluiten,  # noqa: F401 - autouse: de tabs na elke test sluiten
)
from test_zet_op import DB_URL, ZONDER_WHEN, ZetOpOpzet, ZetOpRoutes, qgz_antwoord

from motomo.api.catalog import NO_DB_LOGIN
from motomo.api.errors import ApiError
from motomo.core import layers, stijlopslag
from motomo.core.offline_inventaris import REDEN_GEEN_LEESRECHT
from motomo.core.offline_kopie import gpkg_tabel
from motomo.core.offline_lezen import in_bewerking, kandidaten, kopie_bestand
from motomo.core.offline_project import EIGENSCHAP, KOPIE_PROPERTY, LAAG_OVER
from motomo.core.offline_verversen import (
    REDEN_ANDER_BESTAND,
    REDEN_IN_BEWERKING,
    REDEN_NIEUW_FILTER,
    REDEN_PROJECT_WEG,
    REDEN_UIT_PROJECT,
    Overgeslagen,
    Verversplan,
)
from motomo.tasks.offline_kopie import MOTOMO_KOPIE, Gekopieerd, KopieFout
from motomo.tasks.offline_verversen import ANDERE_LOGIN, GEEN_VERBINDING, MISLUKT, Uitkomst
from motomo.ui import offline_paneel as op
from motomo.ui import offline_venster as ov
from motomo.ui import projects_tab

KOPIE, BRON, NIEUWER = "2026-12-29T10:00:00.000Z", "2026-12-20T08:00:00.000Z", "2026-12-28T08:00:00.000Z"
FILTER = "\"id\" = 'a'"
TABELLEN = (("pand_actueel", "geometrie"), ("perceel", "geometry"), ("meetpunt", "geometrie"))
# (laag, brontabel, geometriekolom, filter); de sleutels staan zo in het .qgz van motomo.
LAGEN = (
    ("Pand", "pand_actueel", "geometrie", ""),
    ("Pand gefilterd", "pand_actueel", "geometrie", FILTER),
    ("Perceelnummer", "perceel", "geometry", ""),
    ("Meetpunt", "meetpunt", "geometrie", ""),
)
LEES_BRONLAGEN = layers.read_layers
PANDEN = "Ververst: Pand, Pand gefilterd."
# In het .qgz en niet in deze kopie.
ERBIJ = ("Perceel", "Wegdeel", "Wijk <'Oost'>", "eigendom", "gebruik", "x")


def reden(tekst):
    """Zoals hij tussen haakjes in de melding staat."""
    return f"({tekst[:-1]})"


def maak_gpkg(pad):
    gdal.UseExceptions()
    try:
        bestand = gdal.GetDriverByName("GPKG").Create(str(pad), 0, 0, 0, gdal.GDT_Unknown)
        for tabel, kolom in TABELLEN:
            laag = bestand.CreateLayer(gpkg_tabel(tabel, kolom), geom_type=ogr.wkbPoint)
            laag.CreateField(ogr.FieldDefn("id", ogr.OFTString))
            for waarde in ("a", "b"):
                rij = ogr.Feature(laag.GetLayerDefn())
                rij["id"] = waarde
                laag.CreateFeature(rij)
        laag = bestand.CreateLayer(MOTOMO_KOPIE, geom_type=ogr.wkbNone)
        for kolom in ("brontabel", "geometriekolom", "gekopieerd_op", "bron_bijgewerkt"):
            laag.CreateField(ogr.FieldDefn(kolom, ogr.OFTString))
        laag.CreateField(ogr.FieldDefn("rijen", ogr.OFTInteger64))
        for tabel, kolom in TABELLEN:
            rij = ogr.Feature(laag.GetLayerDefn())
            for naam, waarde in zip(
                ("brontabel", "geometriekolom", "gekopieerd_op", "bron_bijgewerkt", "rijen"),
                (tabel, kolom, KOPIE, BRON, 2),
            ):
                rij[naam] = waarde
            laag.CreateFeature(rij)
        rij = laag = bestand = None
    finally:
        gdal.DontUseExceptions()


def voeg_laag_toe(gpkg, naam, tabel, filter_="", **eigenschappen):
    laag = QgsVectorLayer(f"{gpkg}|layername={tabel}" + (f"|subset={filter_}" if filter_ else ""), naam, "ogr")
    assert laag.isValid()
    for sleutel, waarde in eigenschappen.items():
        laag.setCustomProperty(f"motomo/{sleutel}", waarde)
    laag.setReadOnly(True)
    assert QgsProject.instance().addMapLayer(laag) is not None
    return laag


@pytest.fixture
def kopie(tmp_path, monkeypatch):
    """De offline map als het open project. `leesbaar` keurt alles goed; `gevraagd` houdt bij waarvoor het werd
    gevraagd."""
    assert (layers.PROJECT_PROPERTY, layers.KEY_PROPERTY) == ("motomo/project", "motomo/key")
    project = QgsProject.instance()
    project.clear()
    gpkg = tmp_path / "proef.gpkg"
    maak_gpkg(gpkg)
    lagen = {
        naam: voeg_laag_toe(gpkg, naam, gpkg_tabel(tabel, kolom), filter_, project=PID, key=f"{tabel}|{kolom}|")
        for naam, tabel, kolom, filter_ in reversed(LAGEN)  # een nieuwe laag komt bovenaan
    }
    voeg_laag_toe(gpkg, LAAG_OVER, MOTOMO_KOPIE, kopie="1")
    assert KOPIE_PROPERTY == "motomo/kopie"
    assert project.writeEntry(*EIGENSCHAP, json.dumps({"projecten": [{"id": PID, "naam": "Proef"}]}))
    gevraagd = []

    def leesbaar(tabellen, authcfg, service, login):
        gevraagd.append(tuple(tabel.gpkg_tabel for tabel in tabellen))
        return {}

    monkeypatch.setattr(projects_tab.layers, "ensure_db_authcfg", lambda login, database_id: "cfg0001")
    monkeypatch.setattr(projects_tab.tls, "service_for", lambda authcfg: "motomo-cfg0001")
    monkeypatch.setattr(projects_tab, "leesbaar", leesbaar)
    yield SimpleNamespace(gpkg=str(gpkg), pad=kopie_bestand(project), lagen=lagen, gevraagd=gevraagd, project=project)
    lagen.clear()
    project.clear()


class NepTaak(QgsTask):
    """Staat in de taakbeheerder in de wacht, zodat hij nooit vanzelf loopt. `klaar` is van `TaakBeheer`; de test
    roept hem aan met `eind`."""

    tabel_begonnen = pyqtSignal(int, int, str)
    tabel_ververst = pyqtSignal(str)
    gemaakt = []

    def __init__(self, tabellen, gpkg, filters, login, service, bijgewerkt):
        super().__init__("nep")
        self.tabellen = tuple(tabel.gpkg_tabel for tabel in tabellen)
        self.gpkg, self.filters, self.login, self.service, self.bijgewerkt = gpkg, filters, login, service, bijgewerkt
        self.geannuleerd = 0
        self.hold()
        self.gemaakt.append(self)

    def cancel(self):
        self.geannuleerd += 1

    def eind(self, *ververst, fout=None, niet=(), afgebroken=False, kapot=()):
        kopieen = tuple(Gekopieerd(tabel, "geometrie", tabel, 2, NIEUWER, ()) for tabel in ververst)
        self.klaar(fout, Uitkomst(kopieen, tuple(niet), afgebroken, tuple(kapot)))

    def ruim_op(self):
        super().cancel()


@pytest.fixture(autouse=True)
def taken(monkeypatch):
    monkeypatch.setattr(projects_tab, "VerversTask", NepTaak)
    NepTaak.gemaakt = []
    yield NepTaak.gemaakt
    for taak in NepTaak.gemaakt:
        taak.ruim_op()
    QCoreApplication.processEvents()


def catalogus(**bijgewerkt):
    return json_response(200, [entiteit(tabel, bijgewerkt.get(tabel, BRON)) for tabel, _kolom in TABELLEN])


def zonder(*namen):
    """Het .qgz van motomo met alleen lagen die in de kopie zitten, behalve `namen`."""
    return lambda qgz: [b for b in LEES_BRONLAGEN(qgz) if b.name not in {*ERBIJ, *namen}]


def rustig(o):
    return not o.tab.bezig and not [taak for taak in o.tab._beheer.taken if not isinstance(taak, NepTaak)]


def open_tab(**antwoorden):
    """Ingelogd en vergeleken; standaard is alleen `pand_actueel` nieuwer dan de kopie."""
    antwoorden.setdefault("entities", catalogus(pand_actueel=NIEUWER))
    o = ZetOpOpzet(ZetOpRoutes(**antwoorden))
    o.ouder.show()
    pomp(lambda: rustig(o))
    o.paneel = o.tab.kopie_paneel
    return o


def begin(o, taken):
    """Klik op de knop en wacht tot de taak er is."""
    assert o.paneel.ververs.isEnabled()
    o.paneel.ververs.click()
    pomp(lambda: taken)
    return taken[-1]


def meldingen(o):
    return o.meldingen + o.succes


def tot_melding(o, laag_ids=None):
    """Vraag te verversen en wacht op de ene melding."""
    o.paneel.ververs_gevraagd.emit(laag_ids)
    pomp(lambda: meldingen(o) and rustig(o))
    (melding,) = meldingen(o)
    assert o.tab.kopie_ververs_stand == "rust" and not o.paneel.voortgang.isVisible()
    return melding


def tip(o):
    return o.paneel.ververs.toolTip()


def aantal(o, pad):
    return o.routes.calls.count(f"{BASIS}{pad}")


# -- de teksten ------------------------------------------------------------------------------------------


def tekst(ververst=(), niet=(), over=(), erbij=(), afgebroken=False):
    plan = Verversplan((), tuple(Overgeslagen(naam, naam, waarom) for naam, waarom in over), tuple(erbij))
    kopieen = tuple(Gekopieerd(tabel, "", tabel, 1, None, ()) for tabel in ververst)
    return op.uitkomst_tekst(plan, Uitkomst(kopieen, tuple(niet), afgebroken), {"t1": ("A", "B"), "t2": ("C",)})


def test_uitkomst_tekst():
    assert tekst() == "Er is niets ververst."
    assert op.uitkomst_tekst(Verversplan((), (), ()), None, {}) == "Er is niets ververst."
    assert tekst(("t1", "t2")) == "Ververst: A, B, C."
    assert tekst(niet=[("t1", "Zo is het.")]) == "Niet ververst: A (Zo is het); B (Zo is het)."
    assert tekst(("t2",), [("t1", "Waarom.")], [("D", "Daarom. Echt.")], ["E", "F"], True) == " ".join(
        (
            "Ververst: C.",
            "Niet ververst: D (Daarom. Echt); A (Waarom); B (Waarom).",
            "In het motomo-project staan lagen die niet in deze kopie zitten: E, F.",
            "Maak vanuit het online project een nieuwe offline map om ze mee te nemen.",
            "Het verversen is gestopt. Wat al ververst was, blijft ververst; de rest is onveranderd.",
        )
    )


def test_geen_tekst_van_het_verversen_gaat_over_het_maken():
    teksten = [
        waarde
        for module in (op, projects_tab.offline_verversen)
        for naam, waarde in vars(module).items()
        if naam.isupper() and isinstance(waarde, str)
    ]
    assert op.GEEN_SERVICE_VERVERSEN in teksten and MISLUKT in teksten
    assert not [t for t in teksten if "offline map maken" in t.lower() or "map gemaakt" in t.lower()]


# -- de hulp in offline_lezen ----------------------------------------------------------------------------


def test_in_bewerking_ziet_ook_een_eigen_laag(kopie):
    eigen = voeg_laag_toe(kopie.gpkg, "Zelf", "pand_actueel")
    eigen.setReadOnly(False)
    assert not in_bewerking(kopie.project, kopie.gpkg, "pand_actueel")
    assert eigen.startEditing()
    assert in_bewerking(kopie.project, kopie.gpkg, "pand_actueel")
    assert not in_bewerking(kopie.project, kopie.gpkg, "meetpunt")
    assert not in_bewerking(kopie.project, kopie.gpkg + ".ander", "pand_actueel")
    assert eigen.rollBack()


def test_kopie_bestand(kopie):
    assert {k.gpkg for k in kandidaten(kopie.project)} == {kopie_bestand(kopie.project)}
    kopie.project.removeMapLayer(kopie.project.mapLayersByName(LAAG_OVER)[0].id())
    assert kopie_bestand(kopie.project) is None


# -- de knop en het menu ---------------------------------------------------------------------------------


def test_knop_en_menu_volgen_de_standen(kopie):
    o = ZetOpOpzet(ZetOpRoutes(), ingelogd=False)
    paneel = o.tab.kopie_paneel
    o.tab.project_geopend()
    assert not paneel.ververs.isEnabled() and paneel.ververs.toolTip() == op.TIP_GEEN_SESSIE
    assert paneel._per_laag == frozenset()

    meetpunt_weg = json_response(200, [entiteit("pand_actueel", NIEUWER), entiteit("perceel", BRON)])
    o = open_tab(entities=meetpunt_weg)
    assert o.paneel.ververs.isEnabled() and tip(o) == op.TIP_VERVERS
    assert o.paneel._per_laag == {laag.id() for naam, laag in kopie.lagen.items() if naam != "Meetpunt"}

    o.routes.antwoorden["/entities"] = catalogus()
    o.tab.vernieuwen()
    pomp(lambda: rustig(o))
    assert not o.paneel.ververs.isEnabled() and tip(o) == op.TIP_NIETS_VEROUDERD
    assert o.paneel._per_laag == {laag.id() for laag in kopie.lagen.values()}


def test_inloggen_werkt_de_knop_bij(kopie):
    o = ZetOpOpzet(ZetOpRoutes(entities=catalogus()), ingelogd=False)
    o.ingelogd = True
    o.tab.sessie_bijgewerkt()
    assert o.tab.kopie_paneel.ververs.toolTip() == op.TIP_NIET_VERGELEKEN
    pomp(lambda: rustig(o))
    assert o.tab.kopie_paneel.ververs.toolTip() == op.TIP_NIETS_VEROUDERD


def test_knop_ververst_de_verouderde_lagen(kopie, taken, monkeypatch):
    monkeypatch.setattr(projects_tab.layers, "read_layers", zonder())
    o = open_tab()
    kopie.gevraagd.clear()
    taak = begin(o, taken)
    assert kopie.gevraagd == [("pand_actueel",)]
    assert (taak.tabellen, taak.gpkg, taak.service) == (("pand_actueel",), kopie.pad, "motomo-cfg0001")
    assert taak.filters == {"pand_actueel": (FILTER,)}
    assert (taak.login.username, taak.login.database) == ("mila_r", "data")
    assert taak.bijgewerkt()["pand_actueel"] == NIEUWER
    assert o.tab.kopie_ververs_stand == "verversen"
    assert not o.paneel.ververs.isEnabled() and tip(o) == op.TIP_BEZIG and o.paneel._per_laag == frozenset()

    taak.tabel_begonnen.emit(1, 1, "pand_actueel")
    assert o.paneel.voortgang.text() == ov.TABEL_REGEL.format(nummer=1, totaal=1, tabel="pand_actueel")
    assert o.paneel.annuleren.isEnabled()

    eerder = aantal(o, "/entities")
    o.routes.antwoorden["/entities"] = catalogus()
    taak.eind("pand_actueel")
    assert o.succes == [PANDEN] and o.meldingen == []
    assert not o.paneel.voortgang.isVisible() and o.tab.kopie_ververs_stand == "rust"
    pomp(lambda: rustig(o))
    assert aantal(o, "/entities") == eerder + 1
    assert tip(o) == op.TIP_NIETS_VEROUDERD
    assert meldingen(o) == [PANDEN]


def test_stand_wordt_vers_bepaald(kopie, taken, monkeypatch):
    monkeypatch.setattr(projects_tab.layers, "read_layers", zonder())
    o = open_tab()
    o.routes.antwoorden["/entities"] = catalogus()
    assert o.paneel.ververs.isEnabled()
    assert tot_melding(o) == op.NIETS_VERVERST
    assert taken == [] and tip(o) == op.TIP_NIETS_VEROUDERD  # het paneel is bijgewerkt


def test_per_laag(kopie, taken):
    o = open_tab()
    o.paneel.ververs_gevraagd.emit((kopie.lagen["Meetpunt"].id(),))
    pomp(lambda: taken)
    assert taken[0].tabellen == ("meetpunt",)
    taken[0].eind("meetpunt")
    assert o.succes == ["Ververst: Meetpunt."]


def test_per_laag_op_een_gedeelde_tabel(kopie, taken):
    """De zusterlaag en een eigen laag krijgen dezelfde inhoud: hun filter telt mee en de melding noemt ze."""
    voeg_laag_toe(kopie.gpkg, "Zelf", "pand_actueel", "\"id\" = 'b'")
    o = open_tab()
    o.paneel.ververs_gevraagd.emit((kopie.lagen["Pand"].id(),))
    pomp(lambda: taken)
    assert taken[0].tabellen == ("pand_actueel",)
    assert taken[0].filters == {"pand_actueel": (FILTER, "\"id\" = 'b'")}
    taken[0].eind("pand_actueel")
    assert o.succes == ["Ververst: Pand, Pand gefilterd, Zelf."]


def test_een_verzoek_dat_niet_meer_kan_doet_niets(kopie, taken):
    """Een menu dat open stond: de laag is intussen weg, er is uitgelogd, of er is een ander project."""
    o = open_tab()
    laag_id = kopie.lagen["Meetpunt"].id()
    n = len(o.routes.calls)

    def vraag_en_niets():
        for laag_ids in ((laag_id,), None):
            o.paneel.ververs_gevraagd.emit(laag_ids)
            assert o.tab.kopie_ververs_stand == "rust"

    o.paneel.ververs_gevraagd.emit(("onbekend",))
    o.ingelogd = False
    vraag_en_niets()
    o.ingelogd = True
    kopie.project.clear()
    vraag_en_niets()
    assert o.routes.calls[n:] == [] and taken == [] and meldingen(o) == []


def test_twee_keer_klikken(kopie, taken):
    o = open_tab()
    eerder = aantal(o, "/delivery")
    o.paneel.ververs.click()
    o.paneel.ververs.click()
    pomp(lambda: taken and rustig(o))
    o.paneel.ververs_gevraagd.emit(None)
    pomp(lambda: rustig(o))
    assert len(taken) == 1 and aantal(o, "/delivery") == eerder + 1


# -- wat niet ververst wordt -----------------------------------------------------------------------------


def test_laag_uit_het_motomo_project_en_laag_erbij(kopie, taken):
    o = open_tab(entities=catalogus(pand_actueel=NIEUWER, meetpunt=NIEUWER))
    kopie.lagen["Meetpunt"].setCustomProperty(layers.KEY_PROPERTY, "meetpunt|geometrie|oud filter")
    voor = sorted(kopie.project.mapLayers())
    taak = begin(o, taken)
    assert taak.tabellen == ("pand_actueel",)
    taak.eind("pand_actueel")
    (melding,) = o.succes
    # De berichtenbalk leest HTML: de naam uit het .qgz is ontsnapt. Meetpunt staat er al in met een reden.
    erbij = "Perceel, Wegdeel, Wijk &lt;'Oost'&gt;, eigendom, gebruik, x"
    assert melding == " ".join(
        (PANDEN, f"Niet ververst: Meetpunt {reden(REDEN_UIT_PROJECT)}.", op.NIET_IN_KOPIE.format(lagen=erbij))
    )
    assert sorted(kopie.project.mapLayers()) == voor


def test_een_laag_die_erbij_kwam(kopie, taken):
    o = open_tab(**{f"projects__{PID}__qgis": qgz_antwoord(met_extra_laag(ZONDER_WHEN))})
    begin(o, taken).eind("pand_actueel")
    (melding,) = o.succes
    nieuw = {b.name for b in layers.read_layers(met_extra_laag(ZONDER_WHEN))} - {
        b.name for b in layers.read_layers(ZONDER_WHEN)
    }
    assert nieuw and all(naam in melding.split(op.NIET_IN_KOPIE.split("{")[0])[1] for naam in nieuw)


UIT_PROJECT = "Pand gefilterd (De laag staat zo niet meer in het motomo-project)"


def verouder_sleutel(kopie, naam="Pand gefilterd"):
    """De laag staat met een ander filter in motomo dan in de kopie."""
    kopie.lagen[naam].setCustomProperty(layers.KEY_PROPERTY, "pand_actueel|geometrie|oud filter")


@pytest.mark.parametrize("per_laag", [False, True])
def test_overgeslagen_zusterlaag(kopie, taken, monkeypatch, per_laag):
    """Haar tabel ververst via een andere laag: ze wordt gemeld met haar reden, en toont wel de nieuwe inhoud."""
    monkeypatch.setattr(projects_tab.layers, "read_layers", zonder())
    o = open_tab()
    verouder_sleutel(kopie)
    o.paneel.ververs_gevraagd.emit((kopie.lagen["Pand"].id(),) if per_laag else None)
    pomp(lambda: taken)
    assert taken[0].tabellen == ("pand_actueel",) and taken[0].filters == {"pand_actueel": (FILTER,)}
    taken[0].eind("pand_actueel")
    assert meldingen(o) == o.succes == [f"Ververst: Pand. Toont wel de nieuwe inhoud: {UIT_PROJECT}."]


def test_per_laag_op_een_laag_uit_het_project(kopie, taken, monkeypatch):
    """Haar zusterlaag mag wel, maar daar is niet om gevraagd."""
    monkeypatch.setattr(projects_tab.layers, "read_layers", zonder())
    o = open_tab()
    verouder_sleutel(kopie)
    assert tot_melding(o, (kopie.lagen["Pand gefilterd"].id(),)) == f"Niet ververst: {UIT_PROJECT}."
    assert taken == []


def test_alleen_het_filter_gewijzigd_in_motomo(kopie, taken, monkeypatch):
    """Dezelfde laag heet niet ook nog "niet in deze kopie"."""
    nieuw = layers.SourceLayer("pand_actueel|geometrie|nieuw filter", "pand_actueel", "Pand gefilterd", None)
    monkeypatch.setattr(projects_tab.layers, "read_layers", lambda qgz: [*zonder()(qgz), nieuw])
    o = open_tab()
    verouder_sleutel(kopie)
    begin(o, taken).eind("pand_actueel")
    assert meldingen(o) == [f"Ververst: Pand. Toont wel de nieuwe inhoud: {UIT_PROJECT}."]


def test_twee_projecten_op_een_tabel(kopie, taken, monkeypatch):
    """Het tweede project is niet op te halen."""
    monkeypatch.setattr(projects_tab.layers, "read_layers", zonder())
    kopie.lagen["Pand gefilterd"].setCustomProperty(layers.PROJECT_PROPERTY, ZONDER)
    o = open_tab()
    begin(o, taken).eind("pand_actueel")
    r = reden(REDEN_PROJECT_WEG)
    assert meldingen(o) == [f"Ververst: Pand. Toont wel de nieuwe inhoud: Pand gefilterd {r}."]


def test_tabel_met_overgeslagen_zusterlaag_niet_gewisseld(kopie, taken, monkeypatch):
    monkeypatch.setattr(projects_tab.layers, "read_layers", zonder())
    o = open_tab()
    verouder_sleutel(kopie)
    begin(o, taken).eind(niet=[("pand_actueel", REDEN_GEEN_LEESRECHT)])
    assert meldingen(o) == o.meldingen == [f"Niet ververst: {UIT_PROJECT}; Pand {reden(REDEN_GEEN_LEESRECHT)}."]


@pytest.mark.parametrize("bekend", [True, False])
def test_kapot_filter_van_een_laag(kopie, taken, monkeypatch, bekend):
    """Alleen de laag met het filter krijgt dat als reden; de andere noemt haar."""
    monkeypatch.setattr(projects_tab.layers, "read_layers", zonder())
    o = open_tab()
    kapot = (("pand_actueel", FILTER),) if bekend else ()
    begin(o, taken).eind(niet=[("pand_actueel", REDEN_NIEUW_FILTER)], kapot=kapot)
    if bekend:
        pand = "Pand (Het filter van Pand gefilterd werkt niet op de nieuwe inhoud)"
        assert o.meldingen == [f"Niet ververst: {pand}; Pand gefilterd {reden(REDEN_NIEUW_FILTER)}."]
    else:
        r = "(Het filter van een laag op deze tabel werkt niet op de nieuwe inhoud)"
        assert o.meldingen == [f"Niet ververst: Pand {r}; Pand gefilterd {r}."]


def test_kapot_filter_van_een_eigen_laag(kopie, taken, monkeypatch):
    monkeypatch.setattr(projects_tab.layers, "read_layers", zonder())
    eigen = "\"id\" = 'b'"
    voeg_laag_toe(kopie.gpkg, "Zelf", "pand_actueel", eigen)
    o = open_tab()
    begin(o, taken).eind(niet=[("pand_actueel", REDEN_NIEUW_FILTER)], kapot=(("pand_actueel", eigen),))
    r = "(Het filter van Zelf werkt niet op de nieuwe inhoud)"
    zelf = f"Zelf {reden(REDEN_NIEUW_FILTER)}"
    assert o.meldingen == [f"Niet ververst: Pand {r}; Pand gefilterd {r}; {zelf}."]


def test_overgeslagen_zusterlaag_na_annuleren(kopie, taken, monkeypatch):
    monkeypatch.setattr(projects_tab.layers, "read_layers", zonder())
    o = open_tab()
    kopie.lagen["Pand gefilterd"].setCustomProperty(layers.KEY_PROPERTY, "pand_actueel|geometrie|anders")
    begin(o, taken).eind(afgebroken=True)
    assert o.meldingen == [f"Niet ververst: Pand gefilterd {reden(REDEN_UIT_PROJECT)}. {op.GESTOPT}"]


def test_project_niet_op_te_halen(kopie, taken):
    o = open_tab(**{f"projects__{PID}__qgis": json_response(404, {"statusCode": 404, "message": "weg"})})
    r = reden(REDEN_PROJECT_WEG)
    assert tot_melding(o) == f"Niet ververst: Pand {r}; Pand gefilterd {r}."
    assert taken == []


@pytest.mark.parametrize("eigenschap", [True, False])
def test_andere_organisatie(kopie, taken, eigenschap):
    """Ook als de eigenschap van de kopie onleesbaar is: dan tellen de projecten van de lagen."""
    if not eigenschap:
        kopie.project.writeEntry(*EIGENSCHAP, "{")
    o = open_tab()
    assert o.paneel.ververs.isEnabled()
    o.routes.antwoorden["/projects"] = json_response(200, [p for p in PROJECTEN if p["id"] != PID])
    eerder = o.routes.calls.count(DB_URL)
    o.paneel.ververs_gevraagd.emit(None)
    pomp(lambda: meldingen(o))
    assert meldingen(o) == [op.ANDERE_ORGANISATIE_VERVERSEN]
    assert taken == [] and o.routes.calls.count(DB_URL) == eerder
    assert o.tab.kopie_ververs_stand == "rust"


def test_laag_in_bewerking(kopie, taken, monkeypatch):
    monkeypatch.setattr(projects_tab.layers, "read_layers", zonder())
    o = open_tab(entities=catalogus(pand_actueel=NIEUWER, meetpunt=NIEUWER))
    laag = kopie.lagen["Pand gefilterd"]
    laag.setReadOnly(False)
    assert laag.startEditing()
    taak = begin(o, taken)
    assert taak.tabellen == ("meetpunt",)
    taak.eind("meetpunt")
    r = reden(REDEN_IN_BEWERKING)
    assert meldingen(o) == [f"Ververst: Meetpunt. Niet ververst: Pand {r}; Pand gefilterd {r}."]
    assert laag.isEditable() and laag.rollBack()


@pytest.mark.parametrize("wanneer", ["vooraf", "tijdens het nagaan"])
def test_eigen_laag_in_bewerking(kopie, taken, monkeypatch, wanneer):
    """Een laag van het lid zelf, op dezelfde tabel: `verversplan` kent hem niet, en toch blijft de tabel staan."""
    monkeypatch.setattr(projects_tab.layers, "read_layers", zonder())
    eigen = voeg_laag_toe(kopie.gpkg, "Zelf", "pand_actueel")
    eigen.setReadOnly(False)
    o = open_tab()
    if wanneer == "vooraf":
        assert eigen.startEditing()
    else:
        echt = o.tab._kopie_ververs_starten
        monkeypatch.setattr(o.tab, "_kopie_ververs_starten", lambda *a: eigen.startEditing() and echt(*a))
    r = reden(REDEN_IN_BEWERKING)
    assert tot_melding(o) == f"Niet ververst: Pand {r}; Pand gefilterd {r}."
    assert taken == [] and eigen.isEditable() and eigen.rollBack()


def test_tabel_niet_meer_leesbaar(kopie, taken, monkeypatch):
    monkeypatch.setattr(projects_tab.layers, "read_layers", zonder())
    o = open_tab(entities=catalogus(pand_actueel=NIEUWER, meetpunt=NIEUWER))
    weg = {("pand_actueel", "geometrie"): REDEN_GEEN_LEESRECHT}
    monkeypatch.setattr(projects_tab, "leesbaar", lambda *_: weg)
    taak = begin(o, taken)
    assert taak.tabellen == ("meetpunt",)
    taak.eind("meetpunt")
    r = reden(REDEN_GEEN_LEESRECHT)
    assert o.succes == [f"Ververst: Meetpunt. Niet ververst: Pand {r}; Pand gefilterd {r}."]


def test_geen_enkele_tabel_meer_leesbaar(kopie, taken, monkeypatch):
    monkeypatch.setattr(projects_tab.layers, "read_layers", zonder())
    o = open_tab()
    monkeypatch.setattr(projects_tab, "leesbaar", lambda *_: {("pand_actueel", "geometrie"): REDEN_GEEN_LEESRECHT})
    r = reden(REDEN_GEEN_LEESRECHT)
    assert tot_melding(o) == f"Niet ververst: Pand {r}; Pand gefilterd {r}."
    assert taken == [] and o.succes == []


def test_een_laag_in_een_ander_bestand(kopie, taken, monkeypatch, tmp_path):
    """Het bestand van de kopie is dat van de laag op `motomo_kopie`, niet dat van de eerste laag in de boom."""
    monkeypatch.setattr(projects_tab.layers, "read_layers", zonder())
    ander = tmp_path / "ander.gpkg"
    maak_gpkg(ander)
    eerste = kandidaten(kopie.project)[0]
    laag = kopie.project.mapLayer(eerste.laag_id)
    laag.setDataSource(laag.source().replace(kopie.gpkg, str(ander)), laag.name(), "ogr")
    assert laag.isValid() and kandidaten(kopie.project)[0].gpkg != kopie.pad
    o = open_tab(entities=catalogus(pand_actueel=NIEUWER, perceel=NIEUWER, meetpunt=NIEUWER))
    taak = begin(o, taken)
    assert taak.gpkg == kopie.pad
    taak.eind(*taak.tabellen)
    (melding,) = o.succes
    assert melding.endswith(f"Niet ververst: {eerste.naam} {reden(REDEN_ANDER_BESTAND)}.")
    assert eerste.naam + "," not in melding and eerste.naam + "." not in melding


# -- fouten ----------------------------------------------------------------------------------------------


def gooi(fout):
    def doe(*_args):
        raise fout

    return doe


@pytest.mark.parametrize("geval", ["onbereikbaar", "andere login", "onverwacht", "dienst", "service", "levering"])
def test_fout_bij_het_voorbereiden(kopie, taken, monkeypatch, geval):
    o = open_tab()
    logboek = []
    monkeypatch.setattr(projects_tab.QgsMessageLog, "logMessage", lambda tekst, *_args, **_kw: logboek.append(tekst))
    if geval == "onbereikbaar":
        monkeypatch.setattr(projects_tab, "leesbaar", gooi(stijlopslag.Onbereikbaar()))
        verwacht = GEEN_VERBINDING
    elif geval == "andere login":
        monkeypatch.setattr(projects_tab, "leesbaar", gooi(stijlopslag.AndereLogin()))
        verwacht = ANDERE_LOGIN
    elif geval == "onverwacht":
        monkeypatch.setattr(projects_tab, "leesbaar", gooi(RuntimeError("password=geheim")))
        verwacht = "Het verversen is mislukt. Er is niets ververst."
    elif geval == "dienst":
        o.routes.login = json_response(409, {"statusCode": 409, "code": NO_DB_LOGIN, "message": "x"})
        verwacht = f"Er is niets ververst. {projects_tab.ZET_OP_UITLEG[NO_DB_LOGIN]}"
    elif geval == "service":
        monkeypatch.setattr(projects_tab.tls, "service_for", lambda authcfg: None)
        verwacht = op.GEEN_SERVICE_VERVERSEN
    else:
        uit = json_response(200, {"state": "not-delivering", "reason": "organization-off"})
        o.routes.antwoorden["/delivery"] = uit
        verwacht = "Er is niets ververst. Je organisatie staat uit."
    assert tot_melding(o) == verwacht
    assert taken == [] and o.succes == []
    assert o.paneel.ververs.isEnabled()
    assert not [regel for regel in logboek if "geheim" in regel]
    if geval == "onverwacht":
        assert logboek == ["offline map verversen: RuntimeError"]


def test_geen_verbinding_met_motomo(kopie, taken):
    o = open_tab()
    o.routes.antwoorden["/projects"] = ApiError(0, None, "Geen verbinding met motomo.")
    assert tot_melding(o) == "Er is niets ververst. Geen verbinding met motomo."


def test_fout_uit_de_taak(kopie, taken, monkeypatch):
    monkeypatch.setattr(projects_tab.layers, "read_layers", zonder())
    o = open_tab(entities=catalogus(pand_actueel=NIEUWER, meetpunt=NIEUWER))
    begin(o, taken).eind("pand_actueel", fout=KopieFout(MISLUKT))
    assert o.meldingen == [f"{MISLUKT} {PANDEN}"] and o.succes == []  # een fout is geen succes


def test_fout_voor_de_eerste_tabel(kopie, taken, monkeypatch):
    monkeypatch.setattr(projects_tab.layers, "read_layers", zonder())
    o = open_tab()
    begin(o, taken).eind(fout=KopieFout(GEEN_VERBINDING))
    assert o.meldingen == [GEEN_VERBINDING]


# -- stoppen ---------------------------------------------------------------------------------------------


def test_annuleren(kopie, taken, monkeypatch):
    monkeypatch.setattr(projects_tab.layers, "read_layers", zonder())
    o = open_tab()
    taak = begin(o, taken)
    o.paneel.annuleren.click()
    assert taak.geannuleerd == 1
    assert o.paneel.voortgang.text() == ov.WORDT_GEANNULEERD and not o.paneel.annuleren.isEnabled()
    taak.tabel_begonnen.emit(1, 1, "pand_actueel")  # was nog onderweg
    assert o.paneel.voortgang.text() == ov.WORDT_GEANNULEERD
    taak.eind(afgebroken=True)
    assert o.meldingen == [op.GESTOPT] and not o.paneel.voortgang.isVisible()


def test_annuleren_voor_de_taak_begon(kopie, taken, monkeypatch):
    """Een taak in de wachtrij meldt zich al binnen `cancel()` af."""
    monkeypatch.setattr(projects_tab.layers, "read_layers", zonder())
    o = open_tab()
    taak = begin(o, taken)
    monkeypatch.setattr(taak, "cancel", lambda: taak.eind(afgebroken=True))
    o.paneel.annuleren.click()
    assert o.meldingen == [op.GESTOPT]
    assert o.tab.kopie_ververs_stand == "rust" and not o.paneel.voortgang.isVisible()


def test_project_gewisseld_tijdens_het_verversen(kopie, taken):
    o = open_tab()
    taak = begin(o, taken)
    kopie.project.clear()
    assert taak.geannuleerd == 1 and meldingen(o) == []
    n = len(o.routes.calls)
    taak.eind("pand_actueel", afgebroken=True)
    assert meldingen(o) == [op.PROJECT_GEWISSELD] and o.tab.kopie_ververs_stand == "rust"
    pomp(lambda: rustig(o))
    assert o.routes.calls[n:] == []  # het andere project laadt zelf


def test_project_gewisseld_tijdens_het_voorbereiden(kopie, taken):
    o = open_tab()
    kopie.gevraagd.clear()
    o.paneel.ververs_gevraagd.emit(None)
    assert o.tab.kopie_ververs_stand == "voorbereiden" and not o.paneel.annuleren.isEnabled()
    assert o.paneel.voortgang.text() == op.VOORBEREIDEN
    kopie.project.clear()
    assert meldingen(o) == [op.PROJECT_GEWISSELD] and o.tab.kopie_ververs_stand == "rust"
    pomp(lambda: rustig(o))  # het late antwoord
    assert meldingen(o) == [op.PROJECT_GEWISSELD] and kopie.gevraagd == [] and taken == []


def test_dock_dicht_tijdens_het_verversen(kopie, taken):
    o = open_tab()
    taak = begin(o, taken)
    o.tab.annuleer()
    assert taak.geannuleerd == 1
    assert o.tab.kopie_ververs_stand == "rust" and o.tab._kopie_ververs is None
    assert not o.paneel.voortgang.isVisible() and o.tab._ververs_bij_tonen
    assert tip(o) == op.TIP_BEZIG  # de oude taak ruimt nog op: geen tweede ernaast
    o.paneel.ververs_gevraagd.emit(None)
    assert o.tab.kopie_ververs_stand == "rust"

    taak.tabel_begonnen.emit(1, 1, "pand_actueel")
    taak.eind("pand_actueel", afgebroken=True)
    taak.taskTerminated.emit()
    pomp(lambda: o.paneel.ververs.isEnabled())
    assert not o.paneel.voortgang.isVisible() and meldingen(o) == []


def test_dock_dicht_tijdens_het_voorbereiden(kopie, taken):
    o = open_tab()
    kopie.gevraagd.clear()
    o.paneel.ververs_gevraagd.emit(None)
    o.tab.annuleer()
    assert o.tab.kopie_ververs_stand == "rust" and o.tab._ververs_bij_tonen
    pomp(lambda: rustig(o))
    assert kopie.gevraagd == [] and taken == [] and meldingen(o) == []


def test_uitloggen_tijdens_het_verversen(kopie, taken):
    o = open_tab()
    taak = begin(o, taken)
    o.ingelogd = False
    o.tab.sessie_bijgewerkt()
    assert taak.geannuleerd == 1 and o.tab.kopie_ververs_stand == "rust"
    assert not o.paneel.voortgang.isVisible() and tip(o) == op.TIP_GEEN_SESSIE
    assert not o.tab._ververs_bij_tonen  # zoals altijd na uitloggen
    taak.eind("pand_actueel", afgebroken=True)
    assert meldingen(o) == [] and tip(o) == op.TIP_GEEN_SESSIE


@pytest.mark.parametrize("gebeurtenis", ["ander project", "dock dicht", "fout na ander project"])
def test_hoofdwachtwoord_en_dan_iets_anders(kopie, taken, monkeypatch, gebeurtenis):
    """Het venster voor het hoofdwachtwoord verwerkt events: daarna kan alles anders zijn."""
    o = open_tab()
    kopie.gevraagd.clear()
    geweest = []

    def venster(login, database_id):
        geweest.append(True)
        if gebeurtenis == "dock dicht":
            o.tab.annuleer()
        else:
            kopie.project.clear()
        if gebeurtenis.startswith("fout"):
            raise layers.AuthStoreError("niet bewaard")
        return "cfg0001"

    monkeypatch.setattr(projects_tab.layers, "ensure_db_authcfg", venster)
    o.paneel.ververs_gevraagd.emit(None)
    pomp(lambda: geweest and rustig(o))
    assert kopie.gevraagd == [] and taken == []
    assert meldingen(o) == ([] if gebeurtenis == "dock dicht" else [op.PROJECT_GEWISSELD])


def test_tijdens_het_verversen_leest_het_paneel_het_bestand_niet(kopie, taken, monkeypatch):
    """De taak schrijft er dan in. Na afloop wordt alles opnieuw gelezen en vergeleken."""
    o = open_tab()
    taak = begin(o, taken)
    voor = rijen(o.paneel)
    gelezen = []
    echt = projects_tab.offline_lagen
    monkeypatch.setattr(projects_tab, "offline_lagen", lambda project: gelezen.append(1) or echt(project))
    o.tab.vernieuwen()
    o.tab._lagen_bijwerken()
    pomp(lambda: rustig(o))
    assert gelezen == [] and rijen(o.paneel) == voor and tip(o) == op.TIP_BEZIG
    taak.eind("pand_actueel")
    pomp(lambda: rustig(o))
    assert gelezen and o.paneel.ververs.isEnabled()


@pytest.fixture
def gelezen(monkeypatch):
    """Telt hoe vaak het tabblad de rijen uit het GeoPackage leest."""
    keren, echt = [], projects_tab.offline_lagen
    monkeypatch.setattr(projects_tab, "offline_lagen", lambda project: keren.append(1) or echt(project))
    return keren


def stop(o, taak):
    """Het einde van een geannuleerde taak, in de volgorde van QGIS."""
    taak.eind(afgebroken=True)
    taak.taskTerminated.emit()


def test_na_dock_dicht_leest_het_paneel_pas_na_de_taak(kopie, taken, gelezen):
    """De geannuleerde taak schrijft nog even door, ook als het dock alweer open is."""
    o = open_tab()
    taak = begin(o, taken)
    gelezen.clear()
    o.tab.annuleer()
    o.tab.ververs_als_nodig()
    o.tab._lagen_bijwerken()
    pomp(lambda: rustig(o))
    assert gelezen == [] and tip(o) == op.TIP_BEZIG and len(rijen(o.paneel)) == len(LAGEN)

    n = aantal(o, "/entities")
    o.routes.antwoorden["/entities"] = catalogus()
    stop(o, taak)
    pomp(lambda: tip(o) == op.TIP_NIETS_VEROUDERD and rustig(o))
    assert gelezen and aantal(o, "/entities") == n + 1 and meldingen(o) == []


def test_dock_blijft_dicht_tot_na_de_taak(kopie, taken, gelezen):
    """Dan wel de rijen, en vergelijken bij het tonen."""
    o = open_tab()
    taak = begin(o, taken)
    o.ouder.hide()
    o.tab.annuleer()
    gelezen.clear()
    n = len(o.routes.calls)
    stop(o, taak)
    pomp(lambda: gelezen)
    pomp(lambda: rustig(o))
    assert o.routes.calls[n:] == [] and o.tab._ververs_bij_tonen


def test_na_uitloggen_leest_het_paneel_pas_na_de_taak(kopie, taken, gelezen):
    o = open_tab()
    taak = begin(o, taken)
    gelezen.clear()
    o.ingelogd = False
    o.tab.sessie_bijgewerkt()
    o.tab._lagen_bijwerken()
    assert gelezen == []
    datum = op.GEKOPIEERD.format(tijd=op.tijd_tekst(KOPIE))  # de standen gelden niet meer
    assert rijen(o.paneel) == [(naam, datum) for naam, *_ in LAGEN]
    n = len(o.routes.calls)
    stop(o, taak)
    pomp(lambda: gelezen)
    assert rijen(o.paneel) == [(naam, datum) for naam, *_ in LAGEN]
    pomp(lambda: rustig(o))
    assert o.routes.calls[n:] == [] and not o.tab._ververs_bij_tonen and tip(o) == op.TIP_GEEN_SESSIE


@pytest.mark.parametrize("dock_dicht", [False, True])
def test_hetzelfde_project_opnieuw_open_tijdens_de_taak(kopie, taken, gelezen, tmp_path, dock_dicht):
    o = open_tab()
    qgz = str(tmp_path / "proef.qgz")
    assert kopie.project.write(qgz)
    taak = begin(o, taken)
    if dock_dicht:
        o.tab.annuleer()
    gelezen.clear()
    kopie.project.clear()
    o.tab.project_gesloten()
    assert o.paneel.isHidden()
    assert kopie.project.read(qgz)
    o.tab.project_geopend()
    pomp(lambda: rustig(o))
    assert gelezen == [] and o.paneel.isHidden()  # er is nog niets om te tonen
    stop(o, taak)
    pomp(lambda: gelezen and rustig(o) and o.paneel.ververs.isEnabled())
    assert len(rijen(o.paneel)) == len(LAGEN) and o.paneel.isVisible()
    assert meldingen(o) == ([] if dock_dicht else [op.PROJECT_GEWISSELD])


def test_een_ander_project_wordt_meteen_gelezen(kopie, taken, gelezen, tmp_path):
    """De taak schrijft in een ander bestand."""
    o = open_tab()
    taak = begin(o, taken)
    gelezen.clear()
    kopie.project.clear()
    ander = tmp_path / "ander.gpkg"
    maak_gpkg(ander)
    voeg_laag_toe(ander, "Ander pand", "pand_actueel", project=PID, key="pand_actueel|geometrie|")
    kopie.project.writeEntry(*EIGENSCHAP, json.dumps({"projecten": [{"id": PID, "naam": "Ander"}]}))
    o.tab.project_geopend()
    assert gelezen and [naam for naam, _stand in rijen(o.paneel)] == ["Ander pand"]
    pomp(lambda: rustig(o))
    assert tip(o) == op.TIP_BEZIG
    stop(o, taak)
    pomp(lambda: o.paneel.ververs.isEnabled())
    assert meldingen(o) == [op.PROJECT_GEWISSELD]


def test_een_fout_na_een_leeg_plan_komt_in_het_logboek(kopie, taken, monkeypatch):
    monkeypatch.setattr(projects_tab.layers, "read_layers", zonder())
    o = open_tab()
    o.routes.antwoorden["/entities"] = catalogus()
    logboek = []
    monkeypatch.setattr(projects_tab.QgsMessageLog, "logMessage", lambda tekst, *_a, **_kw: logboek.append(tekst))
    monkeypatch.setattr(o.tab, "_offline_terugzetten", gooi(RuntimeError("password=geheim")))
    o.paneel.ververs_gevraagd.emit(None)
    pomp(lambda: logboek and rustig(o))
    assert logboek == ["offline map verversen: RuntimeError"] and meldingen(o) == [op.NIETS_VERVERST]
