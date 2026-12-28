# SPDX-License-Identifier: GPL-2.0-or-later
"""De vorm van een nieuw project uit QGIS (#4426): het kaartbeeld of de geselecteerde vlakken van een laag, omgerekend
naar WGS84 met de transformatiecontext van het project, met het oppervlak ellipsoïdisch gemeten."""

from __future__ import annotations

import math

import pytest
from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsFeature,
    QgsGeometry,
    QgsMapSettings,
    QgsProject,
    QgsRectangle,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import QSize

from motomo.core import nieuw_project as np
from motomo.core import vorm_uit_qgis as vorm

RD = QgsCoordinateReferenceSystem("EPSG:28992")
CONTEXT = QgsProject.instance().transformContext()


def kaart(extent, crs=RD, rotatie=0.0, grootte=(400, 300)):
    instellingen = QgsMapSettings()
    instellingen.setDestinationCrs(crs)
    instellingen.setOutputSize(QSize(*grootte))
    instellingen.setExtent(extent)
    instellingen.setRotation(rotatie)
    return instellingen


def laag(soort="Polygon", crs="EPSG:28992", wkts=(), naam="Gemeenten"):
    uri = f"{soort}?crs={crs}" if crs else soort
    lg = QgsVectorLayer(uri, naam, "memory")
    assert lg.isValid()
    features = []
    for wkt in wkts:
        f = QgsFeature(lg.fields())
        f.setGeometry(QgsGeometry.fromWkt(wkt) if wkt else QgsGeometry())
        features.append(f)
    ok, _ = lg.dataProvider().addFeatures(features)
    assert ok
    return lg


def vierkant(x, y, zijde=1000):
    return f"POLYGON(({x} {y},{x + zijde} {y},{x + zijde} {y + zijde},{x} {y + zijde},{x} {y}))"


def ringen(gebied):
    geometrie = gebied.area["geometry"]
    delen = [geometrie["coordinates"]] if geometrie["type"] == "Polygon" else geometrie["coordinates"]
    return [ring for deel in delen for ring in deel]


def binnen_nederland(gebied):
    for ring in ringen(gebied):
        for lon, lat in ring:
            assert 3 < lon < 8 and 50 < lat < 54
            assert len(str(lon).split(".")[-1]) <= 6


# -- het kaartbeeld ----------------------------------------------------------------------------------------------


def test_het_kaartbeeld_wordt_een_vlak_in_wgs84_met_het_oppervlak_ellipsoidisch():
    # 10 x 7,5 km rond Amersfoort; de verhouding van het venster (4:3) laat het kaartbeeld gelijk.
    gebied = vorm.uit_kaartbeeld(kaart(QgsRectangle(150000, 460000, 160000, 467500)), CONTEXT)
    assert gebied.area["kind"] == "shape"
    assert gebied.area["geometry"]["type"] == "Polygon"
    binnen_nederland(gebied)
    assert gebied.beschrijving == vorm.KAARTBEELD
    # RD wijkt hier minder dan 0,1 % af van het ware oppervlak; een oppervlak in graden zou ~0,01 zijn.
    assert gebied.km2 == pytest.approx(75.0, rel=0.002)
    # De randen zijn verdicht, zodat de vorm in WGS84 de rechte randen in RD volgt.
    assert gebied.punten > 20


def test_een_gedraaid_kaartbeeld_neemt_het_zichtbare_gedraaide_gebied():
    recht = vorm.uit_kaartbeeld(kaart(QgsRectangle(150000, 460000, 160000, 467500)), CONTEXT)
    gedraaid = vorm.uit_kaartbeeld(kaart(QgsRectangle(150000, 460000, 160000, 467500), rotatie=30), CONTEXT)
    assert gedraaid.beschrijving == vorm.KAARTBEELD_GEDRAAID
    # Het zichtbare gebied is even groot, maar ligt anders: niet de omhullende rechthoek.
    assert gedraaid.km2 == pytest.approx(recht.km2, rel=0.01)
    lons = [p[0] for r in ringen(gedraaid) for p in r]
    lats = [p[1] for r in ringen(gedraaid) for p in r]
    omhullend = (max(lons) - min(lons)) * (max(lats) - min(lats))
    lons_r = [p[0] for r in ringen(recht) for p in r]
    lats_r = [p[1] for r in ringen(recht) for p in r]
    assert omhullend > 1.2 * (max(lons_r) - min(lons_r)) * (max(lats_r) - min(lats_r))


def test_een_kaart_zonder_geldig_crs_geeft_een_melding():
    with pytest.raises(np.GebiedFout) as gevangen:
        vorm.uit_kaartbeeld(kaart(QgsRectangle(0, 0, 10, 10), crs=QgsCoordinateReferenceSystem()), CONTEXT)
    assert gevangen.value.message == vorm.KAART_ZONDER_CRS


def test_zonder_kaart_of_met_een_leeg_kaartbeeld_een_melding():
    with pytest.raises(np.GebiedFout) as gevangen:
        vorm.uit_kaartbeeld(None, CONTEXT)
    assert gevangen.value.message == vorm.GEEN_KAARTBEELD
    with pytest.raises(np.GebiedFout) as gevangen:
        vorm.uit_kaartbeeld(kaart(QgsRectangle(150000, 460000, 160000, 467500), grootte=(0, 0)), CONTEXT)
    assert gevangen.value.message == vorm.GEEN_KAARTBEELD


def test_een_kaartbeeld_buiten_wat_wgs84_kan_geeft_een_melding():
    mercator = QgsCoordinateReferenceSystem("EPSG:3857")
    with pytest.raises(np.GebiedFout) as gevangen:
        vorm.uit_kaartbeeld(kaart(QgsRectangle(-4e7, -3e7, 4e7, 3e7), crs=mercator), CONTEXT)
    # Bij het omrekenen slaat de lengte om (3.44 en 4.4): de sprong over de datumgrens houdt hem tegen.
    assert gevangen.value.message == np.BUITEN_WGS84


# -- de geselecteerde vlakken ------------------------------------------------------------------------------------


def test_geselecteerde_vlakken_worden_samengevoegd_en_omgerekend():
    lg = laag(wkts=[vierkant(150000, 460000), vierkant(151000, 460000), vierkant(160000, 470000)])
    lg.selectByIds([1, 2])
    gebied = vorm.uit_selectie(lg, CONTEXT)
    assert gebied.area["geometry"]["type"] == "Polygon"  # twee aangrenzende vierkanten worden één vlak
    binnen_nederland(gebied)
    assert gebied.km2 == pytest.approx(2.0, rel=0.002)
    assert gebied.beschrijving == "2 vlakken uit Gemeenten"


def test_een_vlak_en_losse_vlakken_met_een_gat_worden_een_multipolygoon_met_gat():
    met_gat = (
        "POLYGON((150000 460000,153000 460000,153000 463000,150000 463000,150000 460000),"
        "(151000 461000,152000 461000,152000 462000,151000 462000,151000 461000))"
    )
    lg = laag(wkts=[met_gat, vierkant(160000, 470000)])
    lg.selectAll()
    gebied = vorm.uit_selectie(lg, CONTEXT)
    geometrie = gebied.area["geometry"]
    assert geometrie["type"] == "MultiPolygon"
    assert sorted(len(deel) for deel in geometrie["coordinates"]) == [1, 2]  # één deel met een gat
    assert gebied.km2 == pytest.approx(9.0 - 1.0 + 1.0, rel=0.002)
    lg.selectByIds([1])
    assert vorm.uit_selectie(lg, CONTEXT).beschrijving == "1 vlak uit Gemeenten"


def test_een_multipolygoonlaag_in_een_ander_crs():
    wgs = laag(
        soort="MultiPolygon",
        crs="EPSG:4326",
        wkts=["MULTIPOLYGON(((5 52,5.01 52,5.01 52.01,5 52.01,5 52)),((6 52,6.01 52,6.01 52.01,6 52.01,6 52)))"],
    )
    wgs.selectAll()
    gebied = vorm.uit_selectie(wgs, CONTEXT)
    assert gebied.area["geometry"]["type"] == "MultiPolygon"
    # Ellipsoïdisch: 0,01 graad bij 52° N is ~0,685 x 1,113 km.
    assert gebied.km2 == pytest.approx(2 * 0.6857 * 1.1132, rel=0.01)


def test_een_laag_zonder_selectie_geeft_een_melding():
    lg = laag(wkts=[vierkant(150000, 460000)])
    with pytest.raises(np.GebiedFout) as gevangen:
        vorm.uit_selectie(lg, CONTEXT)
    assert gevangen.value.message == vorm.GEEN_SELECTIE.format(laag="Gemeenten")


def test_zonder_laag_een_melding():
    with pytest.raises(np.GebiedFout) as gevangen:
        vorm.uit_selectie(None, CONTEXT)
    assert gevangen.value.message == vorm.GEEN_LAAG


@pytest.mark.parametrize(
    ("soort", "wkt", "woord"),
    [("LineString", "LINESTRING(150000 460000,151000 461000)", "lijnen"), ("Point", "POINT(150000 460000)", "punten")],
)
def test_lijnen_of_punten_in_plaats_van_vlakken_geven_een_melding(soort, wkt, woord):
    lg = laag(soort=soort, wkts=[wkt], naam="Wegen")
    lg.selectAll()
    with pytest.raises(np.GebiedFout) as gevangen:
        vorm.uit_selectie(lg, CONTEXT)
    assert gevangen.value.message == vorm.GEEN_VLAKKEN.format(laag="Wegen", soort=woord)


def test_een_laag_zonder_geldig_crs_geeft_een_melding():
    lg = laag(crs="", wkts=[vierkant(150000, 460000)])
    lg.setCrs(QgsCoordinateReferenceSystem())
    lg.selectAll()
    with pytest.raises(np.GebiedFout) as gevangen:
        vorm.uit_selectie(lg, CONTEXT)
    assert gevangen.value.message == vorm.LAAG_ZONDER_CRS.format(laag="Gemeenten")


def test_een_ongeldig_vlak_in_de_selectie_geeft_een_melding_en_niets_wordt_hersteld():
    zandloper = "POLYGON((150000 460000,151000 461000,151000 460000,150000 461000,150000 460000))"
    lg = laag(wkts=[zandloper, vierkant(160000, 470000)])
    lg.selectAll()
    with pytest.raises(np.GebiedFout) as gevangen:
        vorm.uit_selectie(lg, CONTEXT)
    assert gevangen.value.message == vorm.ONGELDIG_EEN.format(laag="Gemeenten")
    l2 = laag(wkts=[zandloper, zandloper])
    l2.selectAll()
    with pytest.raises(np.GebiedFout) as gevangen:
        vorm.uit_selectie(l2, CONTEXT)
    assert gevangen.value.message == vorm.ONGELDIG.format(aantal=2, laag="Gemeenten")


def test_lege_geometrie_telt_niet_mee_en_alleen_leeg_geeft_een_melding():
    lg = laag(wkts=["", vierkant(150000, 460000)])
    lg.selectAll()
    gebied = vorm.uit_selectie(lg, CONTEXT)
    assert gebied.beschrijving == "1 vlak uit Gemeenten"
    leeg = laag(wkts=["", ""])
    leeg.selectAll()
    with pytest.raises(np.GebiedFout) as gevangen:
        vorm.uit_selectie(leeg, CONTEXT)
    assert gevangen.value.message == vorm.ALLEEN_LEEG.format(laag="Gemeenten")


def test_te_veel_punten_geeft_de_melding_met_vereenvoudigen():
    # Een cirkel met 50.000 punten.
    stappen = 50_000
    punten = ",".join(
        f"{155000 + 5000 * math.cos(2 * math.pi * i / stappen)} {465000 + 5000 * math.sin(2 * math.pi * i / stappen)}"
        for i in range(stappen)
    )
    lg = laag(wkts=[f"POLYGON(({punten},{155000 + 5000} 465000))"])
    lg.selectAll()
    with pytest.raises(np.GebiedFout) as gevangen:
        vorm.uit_selectie(lg, CONTEXT)
    assert "Vereenvoudig" in gevangen.value.message and "40.000" in gevangen.value.message


def test_oppervlak_is_ellipsoidisch_in_km2():
    geometrie = QgsGeometry.fromWkt("POLYGON((5 52,5.01 52,5.01 52.01,5 52.01,5 52))")
    assert vorm.oppervlak_km2(geometrie, CONTEXT) == pytest.approx(0.6857 * 1.1132, rel=0.01)


# -- reviewronde -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("waarde", [None, float("nan"), float("inf"), "x"])
def test_een_ongeldige_coordinaat_na_het_omrekenen_meldt_dat_het_omrekenen_mislukte(monkeypatch, waarde):
    ring = [[5.0, 52.0], [waarde, 52.0], [5.1, 52.1], [5.0, 52.0]]
    monkeypatch.setattr(vorm, "_als_geojson", lambda _g: {"type": "Polygon", "coordinates": [ring]})
    with pytest.raises(np.GebiedFout) as gevangen:
        vorm.uit_kaartbeeld(kaart(QgsRectangle(150000, 460000, 160000, 467500)), CONTEXT)
    assert gevangen.value.message == vorm.OMREKENEN_MISLUKT


def test_een_te_grote_selectie_wordt_geweigerd_voor_het_samenvoegen(monkeypatch):
    assert vorm.MAX_VOORAF == 10 * np.MAX_PUNTEN
    samengevoegd = []
    echt = vorm._samenvoegen
    monkeypatch.setattr(vorm, "MAX_VOORAF", 14)
    monkeypatch.setattr(vorm, "_samenvoegen", lambda vlakken: samengevoegd.append(vlakken) or echt(vlakken))
    lg = laag(wkts=[vierkant(150000, 460000), vierkant(151000, 460000), vierkant(160000, 470000)])
    lg.selectAll()
    with pytest.raises(np.GebiedFout) as gevangen:
        vorm.uit_selectie(lg, CONTEXT)
    assert gevangen.value.message == vorm.SELECTIE_TE_GROOT.format(punten="15", max="40.000", laag="Gemeenten")
    assert samengevoegd == []
    lg.selectByIds([1, 2])  # 10 posities: onder de grens, dus samenvoegen zoals altijd
    assert vorm.uit_selectie(lg, CONTEXT).area["geometry"]["type"] == "Polygon"
    assert len(samengevoegd) == 1


def test_de_tips_noemen_geen_menupad():
    tips = (vorm.ONGELDIG, vorm.ONGELDIG_EEN, vorm.SELECTIE_TE_GROOT, vorm.KAART_ZONDER_CRS, vorm.LAAG_ZONDER_CRS)
    for tekst in tips:
        assert ">" not in tekst
    assert "Herstel de geometrie" in vorm.ONGELDIG and "Herstel de geometrie" in vorm.ONGELDIG_EEN
    assert "Vereenvoudig de vlakken" in vorm.SELECTIE_TE_GROOT
