# SPDX-License-Identifier: GPL-2.0-or-later
"""De vorm van een nieuw project uit QGIS (#4426): het kaartbeeld of de geselecteerde vlakken van een laag, omgerekend
naar WGS84 (EPSG:4326) met de transformatiecontext van het project, met het oppervlak ellipsoïdisch gemeten
(QgsDistanceArea). Geeft een `Gebied` van core/nieuw_project.py, of gooit `GebiedFout` met een zin voor de gebruiker;
er gaat dan niets naar motomo.

Op de hoofdthread: een laag en de kaart mogen alleen daar gelezen worden. De plugin herstelt en vereenvoudigt niets:
een ongeldig vlak of een te grote vorm krijgt een melding, zodat het gebied is wat de gebruiker zag.
"""

from __future__ import annotations

import json
import math

from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCoordinateTransformContext,
    QgsDistanceArea,
    QgsFeatureRequest,
    QgsGeometry,
    QgsMapSettings,
    QgsPointXY,
    QgsVectorLayer,
)

from .nieuw_project import MAX_PUNTEN, Gebied, GebiedFout, vorm

WGS84 = "EPSG:4326"
ELLIPSOIDE = "EPSG:7030"  # WGS 84: de vorm is al omgerekend naar EPSG:4326
VERDICHTEN = 15  # extra punten per rand van het kaartbeeld: een rechte rand in RD is in WGS84 een (licht) gebogen lijn

KAARTBEELD = "het kaartbeeld"
KAARTBEELD_GEDRAAID = "het (gedraaide) kaartbeeld"
VLAKKEN = "{aantal} vlakken uit {laag}"
VLAK = "1 vlak uit {laag}"

GEEN_KAARTBEELD = "Het kaartbeeld is niet te bepalen; zoom de kaart naar het gebied en probeer het opnieuw."
KAART_ZONDER_CRS = (
    "De kaart heeft geen geldig coördinatenstelsel, dus de plugin kan het kaartbeeld niet omrekenen. Stel eerst het "
    "coördinatenstelsel van het project in."
)
GEEN_LAAG = "Kies een laag met vlakken."
GEEN_VECTORLAAG = "{laag} is geen vectorlaag. Kies een laag met vlakken."
GEEN_VLAKKEN = "{laag} heeft {soort}, geen vlakken. Kies een laag met vlakken (polygonen)."
LAAG_ZONDER_CRS = (
    "{laag} heeft geen geldig coördinatenstelsel, dus de plugin kan de vlakken niet omrekenen. Stel eerst het "
    "coördinatenstelsel van de laag in."
)
GEEN_SELECTIE = "Selecteer eerst een of meer vlakken in {laag}."
ONGELDIG_EEN = (
    "Een van de geselecteerde vlakken in {laag} is ongeldig (bijvoorbeeld een rand die zichzelf snijdt). Herstel de "
    "geometrie eerst, of selecteer alleen geldige vlakken."
)
ONGELDIG = (
    "{aantal} van de geselecteerde vlakken in {laag} zijn ongeldig (bijvoorbeeld een rand die zichzelf snijdt). "
    "Herstel de geometrie eerst, of selecteer alleen geldige vlakken."
)
# Vóór het samenvoegen op de hoofdthread: een selectie ver boven de grens van de dienst wordt toch geweigerd, en
# samenvoegen kost dan lang. Ruim, omdat samenvoegen gedeelde randen wegneemt.
MAX_VOORAF = 10 * MAX_PUNTEN
SELECTIE_TE_GROOT = (
    "De geselecteerde vlakken in {laag} hebben samen {punten} punten; motomo neemt er hooguit {max} aan. Vereenvoudig "
    "de vlakken eerst (minder punten), of kies minder vlakken."
)
ALLEEN_LEEG = "De geselecteerde vlakken in {laag} hebben geen geometrie. Selecteer vlakken met een vorm."
OMREKENEN_MISLUKT = (
    "De vorm kon niet worden omgerekend naar WGS84 (EPSG:4326). Kies een kleiner gebied of controleer het "
    "coördinatenstelsel."
)
SAMENVOEGEN_MISLUKT = "De geselecteerde vlakken konden niet worden samengevoegd. Selecteer minder of andere vlakken."
VLAKSOORT = "vlakken"


def _duizendtal(n: int) -> str:
    return f"{n:,}".replace(",", ".")


def oppervlak_km2(geometrie: QgsGeometry, context: QgsCoordinateTransformContext) -> float:
    """Het oppervlak van een vorm in EPSG:4326, ellipsoïdisch (WGS 84), in km²."""
    meter = QgsDistanceArea()
    meter.setSourceCrs(QgsCoordinateReferenceSystem(WGS84), context)
    meter.setEllipsoid(ELLIPSOIDE)
    return meter.measureArea(geometrie) / 1e6


def _naar_wgs84(geometrie: QgsGeometry, bron: QgsCoordinateReferenceSystem, context) -> QgsGeometry:
    doel = QgsCoordinateReferenceSystem(WGS84)
    uit = QgsGeometry(geometrie)
    if bron != doel:
        try:
            resultaat = uit.transform(QgsCoordinateTransform(bron, doel, context))
        except Exception:  # QgsCsException: een punt buiten wat de projectie kan
            raise GebiedFout(OMREKENEN_MISLUKT) from None
        if resultaat != Qgis.GeometryOperationResult.Success:
            raise GebiedFout(OMREKENEN_MISLUKT)
    return uit


def _als_geojson(geometrie: QgsGeometry) -> dict:
    """De vorm als GeoJSON-dict; een tekst die geen JSON is (een oneindige coördinaat) geeft OMREKENEN_MISLUKT."""
    try:
        data = json.loads(geometrie.asJson())
    except ValueError:
        raise GebiedFout(OMREKENEN_MISLUKT) from None
    if not isinstance(data, dict):
        raise GebiedFout(OMREKENEN_MISLUKT)
    return data


def _alleen_eindige_getallen(waarde) -> bool:
    """Of elke coördinaat een eindig getal is; `null` (zo schrijft JSON een NaN) of een tekst niet."""
    if isinstance(waarde, list):
        return all(_alleen_eindige_getallen(w) for w in waarde)
    return isinstance(waarde, (int, float)) and not isinstance(waarde, bool) and math.isfinite(waarde)


def _gebied(geometrie: QgsGeometry, beschrijving: str, context) -> Gebied:
    """De omgerekende vorm als `Gebied`; `vorm` rondt af op zes decimalen en houdt de grenzen van de dienst aan."""
    if geometrie.isNull() or geometrie.isEmpty():
        raise GebiedFout(OMREKENEN_MISLUKT)
    data = _als_geojson(geometrie)
    coordinaten = data.get("coordinates")
    if not isinstance(coordinaten, list) or not _alleen_eindige_getallen(coordinaten):
        # Een ongeldige coördinaat komt van het omrekenen, niet van de vorm die de gebruiker koos.
        raise GebiedFout(OMREKENEN_MISLUKT)
    km2 = oppervlak_km2(geometrie, context)
    return vorm(data, beschrijving, km2)


def _samenvoegen(vlakken: list[QgsGeometry]) -> QgsGeometry:
    return QgsGeometry.unaryUnion(vlakken) if len(vlakken) > 1 else QgsGeometry(vlakken[0])


def uit_kaartbeeld(instellingen: QgsMapSettings | None, context: QgsCoordinateTransformContext) -> Gebied:
    """Het zichtbare kaartbeeld, ook als de kaart gedraaid is: dan het gedraaide vlak, niet de omhullende."""
    if instellingen is None:
        raise GebiedFout(GEEN_KAARTBEELD)
    bron = instellingen.destinationCrs()
    if not bron.isValid():
        raise GebiedFout(KAART_ZONDER_CRS)
    grootte = instellingen.outputSize()
    if grootte.width() <= 0 or grootte.height() <= 0 or instellingen.visibleExtent().isEmpty():
        raise GebiedFout(GEEN_KAARTBEELD)
    # De vier hoeken (gedraaid: niet de omhullende); fromQPolygonF maakt van een open reeks een lijn, dus zelf sluiten.
    hoeken = [QgsPointXY(punt) for punt in instellingen.visiblePolygon()]
    vlak = QgsGeometry.fromPolygonXY([hoeken + hoeken[:1]]) if len(hoeken) >= 3 else QgsGeometry()
    if vlak.isNull() or vlak.isEmpty() or vlak.area() <= 0:
        raise GebiedFout(GEEN_KAARTBEELD)
    vlak = vlak.densifyByCount(VERDICHTEN)
    beschrijving = KAARTBEELD_GEDRAAID if instellingen.rotation() % 360 else KAARTBEELD
    return _gebied(_naar_wgs84(vlak, bron, context), beschrijving, context)


def _soort(laag: QgsVectorLayer) -> str:
    soort = laag.geometryType()
    if soort == Qgis.GeometryType.Polygon:
        return VLAKSOORT
    if soort == Qgis.GeometryType.Line:
        return "lijnen"
    if soort == Qgis.GeometryType.Point:
        return "punten"
    return "geen geometrie"


def uit_selectie(laag, context: QgsCoordinateTransformContext) -> Gebied:
    """De geselecteerde vlakken van `laag`, samengevoegd tot één vorm. Een lege geometrie telt niet mee; een ongeldige
    houdt het tegen."""
    if laag is None:
        raise GebiedFout(GEEN_LAAG)
    naam = laag.name()
    if not isinstance(laag, QgsVectorLayer) or not laag.isValid():
        raise GebiedFout(GEEN_VECTORLAAG.format(laag=naam))
    soort = _soort(laag)
    if soort != VLAKSOORT:
        raise GebiedFout(GEEN_VLAKKEN.format(laag=naam, soort=soort))
    if not laag.crs().isValid():
        raise GebiedFout(LAAG_ZONDER_CRS.format(laag=naam))
    if laag.selectedFeatureCount() == 0:
        raise GebiedFout(GEEN_SELECTIE.format(laag=naam))
    gelezen: list[QgsGeometry] = []
    posities = 0
    for feature in laag.getSelectedFeatures(QgsFeatureRequest().setNoAttributes()):
        geometrie = feature.geometry()
        if geometrie is None or geometrie.isNull() or geometrie.isEmpty():
            continue
        gelezen.append(geometrie)
        posities += geometrie.constGet().nCoordinates()
    if posities > MAX_VOORAF:
        raise GebiedFout(SELECTIE_TE_GROOT.format(laag=naam, punten=_duizendtal(posities), max=_duizendtal(MAX_PUNTEN)))
    vlakken = [g for g in gelezen if g.isGeosValid()]
    ongeldig = len(gelezen) - len(vlakken)
    if ongeldig == 1:
        raise GebiedFout(ONGELDIG_EEN.format(laag=naam))
    if ongeldig:
        raise GebiedFout(ONGELDIG.format(aantal=ongeldig, laag=naam))
    if not vlakken:
        raise GebiedFout(ALLEEN_LEEG.format(laag=naam))
    samen = _samenvoegen(vlakken)
    if samen.isNull() or samen.isEmpty():
        raise GebiedFout(SAMENVOEGEN_MISLUKT)
    if samen.constGet() is not None and samen.constGet().hasCurvedSegments():
        samen = QgsGeometry(samen.constGet().segmentize())  # GeoJSON kent geen bogen
    beschrijving = VLAK.format(laag=naam) if len(vlakken) == 1 else VLAKKEN.format(aantal=len(vlakken), laag=naam)
    return _gebied(_naar_wgs84(samen, laag.crs(), context), beschrijving, context)
