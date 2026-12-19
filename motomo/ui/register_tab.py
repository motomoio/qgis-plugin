# SPDX-License-Identifier: GPL-2.0-or-later
"""Het tabblad "Register": zoeken in het openbare register van bronnen en entiteiten, met of zonder inloggen.
Ingelogd staat bij een entiteit in het detailgedeelte "Voeg toe aan project…" (toevoeg_paneel.py): de eerste
schrijfactie van de plugin, via `SchrijfActie` (schrijven.py)."""

from __future__ import annotations

import html
import math
from collections.abc import Iterable
from typing import Callable

from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsMessageLog,
    QgsProject,
    QgsTask,
)
from qgis.PyQt import sip
from qgis.PyQt.QtCore import QEvent, QSize, Qt, QTimer, QUrl, pyqtSignal
from qgis.PyQt.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..api import catalog
from ..api.catalog import Project, kan_entiteit_zijn
from ..api.client import ApiClient
from ..api.errors import ApiError
from ..api.links import aanklikbare_link
from ..api.records import Bbox, Record, RecordPage, Verwant, search
from ..auth.schrijfrecht import Schrijfrecht
from ..core import toevoegen
from ..core.register_details import als_html, regels, tekst_html
from ..core.verversing import verversing_label
from .login_panel import open_url_in_browser
from .schrijven import SchrijfActie, vraag_in_venster
from .taken import TaakBeheer, afgeschermd
from .toevoeg_paneel import Terug, ToevoegPaneel

ONVERWACHT = "Het register doorzoeken is mislukt."
BEZIG = "Bezig met zoeken…"
GEEN_RESULTATEN = "Geen resultaten."
KAARTBEELD_ONBEKEND = (
    'Het kaartbeeld is niet te bepalen, dus er is niet gezocht. Zet "alleen in kaartbeeld" uit om overal te zoeken.'
)
SOORTEN = (("Entiteiten", "entiteiten"), ("Bronnen", "bronnen"))
TOON_DETAILS = "Toon details"
VERBERG_DETAILS = "Verberg details"
VERWANT = "verwant:"  # eigen linkdoel voor een verwant item; tekst uit de dienst wordt nooit zo'n link
MAX_VERWANT = 100  # zoveel verwante items als link; de rest als aantal
MAX_TOOLTIP = 2_000
ENTITEITEN = "entiteiten"  # alleen een entiteit kan in een project


def verversing_tekst(iso: str | None) -> str:
    if not iso:
        return ""
    return "Verversing: " + verversing_label(iso)


def begrens_wgs84(west: float, zuid: float, oost: float, noord: float) -> Bbox | None:
    """Houdt een bbox binnen de wereld (±180/±90); None als er niets bruikbaars overblijft."""
    if not all(math.isfinite(waarde) for waarde in (west, zuid, oost, noord)):
        return None
    west, oost = max(west, -180.0), min(oost, 180.0)
    zuid, noord = max(zuid, -90.0), min(noord, 90.0)
    if west >= oost or zuid >= noord:
        return None
    return (west, zuid, oost, noord)


def kaartbeeld_wgs84(canvas) -> Bbox | None:
    """Het zichtbare kaartbeeld als (west, zuid, oost, noord) in EPSG:4326, begrensd op de wereld;
    None als dat niet te bepalen is."""
    try:
        bron = canvas.mapSettings().destinationCrs()
        if not bron.isValid():
            return None
        doel = QgsCoordinateReferenceSystem("EPSG:4326")
        extent = QgsCoordinateTransform(bron, doel, QgsProject.instance()).transformBoundingBox(canvas.extent())
        if extent.isEmpty() or extent.isNull():
            return None
        return begrens_wgs84(extent.xMinimum(), extent.yMinimum(), extent.xMaximum(), extent.yMaximum())
    except Exception:
        return None


def tooltip_html(tekst: str) -> str:
    """De beschrijving als tooltip: geëscapet (een tooltip die op HTML lijkt, toont Qt anders als HTML) en afgekapt."""
    if not tekst:
        return ""
    kort = tekst[:MAX_TOOLTIP] + ("…" if len(tekst) > MAX_TOOLTIP else "")
    return "<p>" + html.escape(kort) + "</p>"


def _label_html(label: str, waarde_html: str) -> str:
    return waarde_html if not label else f"<b>{html.escape(label)}:</b> {waarde_html}"


def _verwant_titel(verwanten: tuple[Verwant, ...]) -> str:
    """ "Bronnen" of "Entiteiten" als alle verwante items in die verzameling staan, anders "Verwant"."""
    verzamelingen = {v.collection for v in verwanten if v.collection is not None}
    if len(verzamelingen) == 1:
        return next(tekst for tekst, id in SOORTEN if id in verzamelingen)
    return "Verwant"


class RecordRow(QWidget):
    """Eén regel in de lijst: titel, verversing, het label "in je catalogus" en de link naar motomo.nl. Met het
    pijltje klapt eronder de metadata uit hetzelfde zoekantwoord uit; die wordt pas bij het eerste uitklappen
    opgebouwd."""

    uitgeklapt = pyqtSignal(bool)
    hoogte_gewijzigd = pyqtSignal()  # het detail kreeg andere inhoud (het toevoegpaneel)

    def __init__(
        self,
        record: Record,
        open_url: Callable[[str], None],
        parent: QWidget | None = None,
        toon_verwant: Callable[[Verwant], None] = lambda verwant: None,
        collection: str | None = None,
        maak_paneel: Callable[[str, QWidget], ToevoegPaneel] | None = None,
        kan_schrijven: Callable[[], bool] = lambda: False,
    ):
        super().__init__(parent)
        self.record = record
        self._open_url = open_url
        self._toon_verwant = toon_verwant
        self._regels = regels(record)
        self._maak_paneel = maak_paneel
        self._kan_schrijven = kan_schrijven
        # Alleen een entiteit met een naam die de schrijfroute aanneemt; of ze als tabel te leveren is, zegt de dienst.
        self.toevoegbaar = maak_paneel is not None and collection == ENTITEITEN and kan_entiteit_zijn(record.id)
        self.detail: QWidget | None = None
        self.detail_labels: list[QLabel] = []
        self.verwant_label: QLabel | None = None
        self.toevoeg: ToevoegPaneel | None = None
        self.uitklap = QToolButton(self)
        self.uitklap.setAutoRaise(True)
        self.uitklap.setCheckable(True)
        self.uitklap.setArrowType(Qt.ArrowType.RightArrow)
        self.uitklap.setToolTip(TOON_DETAILS)
        self.uitklap.setAccessibleName(TOON_DETAILS)
        self.uitklap.setHidden(not self._heeft_detail())
        self.uitklap.toggled.connect(self._klap)
        self.titel = QLabel(self)
        self.titel.setTextFormat(Qt.TextFormat.PlainText)  # tekst uit de dienst: nooit als HTML
        self.titel.setText(record.title)
        lettertype = self.titel.font()
        lettertype.setBold(True)
        self.titel.setFont(lettertype)
        self.titel.setWordWrap(True)
        self.verversing = QLabel(self)
        self.verversing.setTextFormat(Qt.TextFormat.PlainText)
        self.verversing.setText(verversing_tekst(record.update_frequency))
        self.verversing.setVisible(bool(self.verversing.text()))
        self.in_catalogus = QLabel("in je catalogus", self)
        self.in_catalogus.setHidden(True)
        self.bekijk = QPushButton("Bekijk op motomo.nl", self)
        self.bekijk.setFlat(True)
        self.bekijk.setEnabled(record.web_url is not None)
        if record.web_url is not None:
            url = record.web_url
            self.bekijk.clicked.connect(lambda: open_url(url))
        self.setToolTip(tooltip_html(record.description))

        boven = QHBoxLayout()
        boven.setContentsMargins(0, 0, 0, 0)
        boven.addWidget(self.uitklap, 0, Qt.AlignmentFlag.AlignTop)
        boven.addWidget(self.titel, 1)
        onder = QHBoxLayout()
        onder.setContentsMargins(0, 0, 0, 0)
        onder.addWidget(self.verversing)
        onder.addWidget(self.in_catalogus)
        onder.addStretch(1)
        onder.addWidget(self.bekijk)
        self._kolom = QVBoxLayout(self)
        self._kolom.setContentsMargins(4, 2, 4, 2)
        self._kolom.addLayout(boven)
        self._kolom.addLayout(onder)
        self._kolom.addStretch(1)  # ruimte over komt onderaan, niet tussen titel en verversing
        self.breedte_dicht = self.sizeHint().width()
        self.hoogte_dicht = self.sizeHint().height()

    def set_in_catalogus(self, ja: bool) -> None:
        self.in_catalogus.setVisible(ja)

    def _heeft_detail(self) -> bool:
        return bool(self._regels or self.record.related or (self.toevoegbaar and self._kan_schrijven()))

    def sessie_bijgewerkt(self) -> None:
        """Ingelogd of uit: het toevoegpaneel verschijnt of gaat weg (met wat erin stond), en het pijltje mee."""
        ingelogd = self._kan_schrijven()
        if self.toevoeg is not None:
            if not ingelogd:
                self.toevoeg.zet_terug()
            self.toevoeg.setVisible(ingelogd)
        elif ingelogd and self.toevoegbaar and self.detail is not None:
            self._voeg_paneel_toe(self.detail)
        self.uitklap.setHidden(not self._heeft_detail())
        if self.uitklap.isHidden() and self.uitklap.isChecked():
            self.uitklap.setChecked(False)
        self.hoogte_gewijzigd.emit()

    def _voeg_paneel_toe(self, detail: QWidget) -> None:
        if self._maak_paneel is None:
            return
        self.toevoeg = self._maak_paneel(self.record.id, detail)
        self.toevoeg.gewijzigd.connect(self.hoogte_gewijzigd.emit)
        detail.layout().addWidget(self.toevoeg)

    def _klap(self, open: bool) -> None:
        if open and self.detail is None:
            self.detail = self._bouw_detail()
            self._kolom.insertWidget(self._kolom.count() - 1, self.detail)
        if self.detail is not None:
            self.detail.setVisible(open)
        self.uitklap.setArrowType(Qt.ArrowType.DownArrow if open else Qt.ArrowType.RightArrow)
        tekst = VERBERG_DETAILS if open else TOON_DETAILS
        self.uitklap.setToolTip(tekst)
        self.uitklap.setAccessibleName(tekst)
        self.uitgeklapt.emit(open)

    def _tekstlabel(self, tekst_html: str, ouder: QWidget) -> QLabel:
        """Een label met HTML die de plugin zelf maakt; tekst uit de dienst is daarin al geëscapet (`als_html`)."""
        label = QLabel(ouder)
        label.setTextFormat(Qt.TextFormat.RichText)
        label.setText(tekst_html)
        label.setWordWrap(True)
        label.setOpenExternalLinks(False)
        label.setTextInteractionFlags(
            Qt.TextInteractionFlag.LinksAccessibleByMouse | Qt.TextInteractionFlag.LinksAccessibleByKeyboard
        )
        self.detail_labels.append(label)
        return label

    def _bouw_detail(self) -> QWidget:
        detail = QWidget(self)
        kolom = QVBoxLayout(detail)
        kolom.setContentsMargins(self.uitklap.sizeHint().width(), 0, 0, 4)
        kolom.setSpacing(2)
        for label, waarde in self._regels:
            regel = self._tekstlabel(_label_html(label, als_html(waarde)), detail)
            regel.linkActivated.connect(self._open_link)
            kolom.addWidget(regel)
        if self.record.related:
            stukken = []
            for i, verwant in enumerate(self.record.related[:MAX_VERWANT]):
                titel = tekst_html(verwant.title)
                # Alleen een item met een bekende verzameling is in het register te zoeken.
                stukken.append(titel if verwant.collection is None else f'<a href="{VERWANT}{i}">{titel}</a>')
            if len(self.record.related) > MAX_VERWANT:
                stukken.append(f"… en {len(self.record.related) - MAX_VERWANT} meer")
            self.verwant_label = self._tekstlabel(
                _label_html(_verwant_titel(self.record.related), ", ".join(stukken)), detail
            )
            self.verwant_label.linkActivated.connect(self._open_verwant)
            kolom.addWidget(self.verwant_label)
        if self.toevoegbaar and self._kan_schrijven():
            self._voeg_paneel_toe(detail)
        return detail

    def _open_link(self, url: str) -> None:
        # Nogmaals gecontroleerd, wat er ook in het label terechtkwam: letterlijk https:// of mailto:, strikt
        # geldig volgens Qt met datzelfde schema, en door `aanklikbare_link`.
        if not url.startswith(("https://", "mailto:")):
            return
        qurl = QUrl(url, QUrl.ParsingMode.StrictMode)
        if qurl.isValid() and qurl.scheme() == url.split(":", 1)[0] and aanklikbare_link(url):
            self._open_url(url)

    def _open_verwant(self, doel: str) -> None:
        nummer = doel[len(VERWANT) :] if doel.startswith(VERWANT) else ""
        if not nummer.isdigit() or int(nummer) >= len(self.record.related):
            return
        verwant = self.record.related[int(nummer)]
        if verwant.collection is not None:
            self._toon_verwant(verwant)


class RegisterTab(QWidget):
    def __init__(
        self,
        client: ApiClient,
        melding: Callable[[str], None],
        kaartbeeld: Callable[[], Bbox | None] = lambda: None,
        open_url: Callable[[str], None] = open_url_in_browser,
        vertraging_ms: int = 400,
        parent: QWidget | None = None,
        ingelogd: Callable[[], bool] = lambda: False,
        schrijfrecht: Schrijfrecht | None = None,
        na_wijziging: Callable[[], None] = lambda: None,
    ):
        super().__init__(parent)
        self._client = client
        self._ingelogd = ingelogd
        self._na_wijziging = na_wijziging
        self._melding = melding
        self._kaartbeeld = kaartbeeld
        self._open_url = open_url
        self._volgnummer = 0  # alleen het antwoord op de laatste aanvraag mag de lijst bijwerken
        self._beheer = TaakBeheer()  # houdt lopende taken in leven en schermt hun terugroep af
        self._geladen = False
        self._weergegeven: dict | None = None  # parameters van wat er nu in de lijst staat
        self._volgende: int | None = None
        self._in_catalogus: frozenset[str] = frozenset()
        self.bezig = False
        # De ene ingang voor de schrijfactie (toestemming en één herhaling); zonder schrijfrecht geen knop.
        self._schrijven = (
            SchrijfActie(self._beheer, schrijfrecht, vraag_in_venster(self)) if schrijfrecht is not None else None
        )
        self.schrijf_bezig = False  # hoogstens één toevoeging tegelijk, uit welke regel ook
        self._ververs_bij_tonen = False  # een toevoeging werd afgebroken: de uitkomst is niet bekend

        self.zoek = QLineEdit(self)
        self.zoek.setPlaceholderText("Zoek in het register…")
        self.zoek.setClearButtonEnabled(True)
        self.soort = QComboBox(self)
        for tekst, _ in SOORTEN:
            self.soort.addItem(tekst)
        self.alleen_kaartbeeld = QCheckBox("alleen in kaartbeeld", self)
        self.status = QLabel(self)
        self.lijst = QListWidget(self)
        self.lijst.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        self.meer = QPushButton("Meer laden", self)
        self.meer.setHidden(True)

        self.tijdklok = QTimer(self)
        self.tijdklok.setSingleShot(True)
        self.tijdklok.setInterval(vertraging_ms)
        self.tijdklok.timeout.connect(lambda: self._zoeken(0))

        rij = QHBoxLayout()
        rij.setContentsMargins(0, 0, 0, 0)
        rij.addWidget(self.soort)
        rij.addWidget(self.alleen_kaartbeeld, 1)
        kolom = QVBoxLayout(self)
        kolom.addWidget(self.zoek)
        kolom.addLayout(rij)
        kolom.addWidget(self.status)
        kolom.addWidget(self.lijst, 1)
        kolom.addWidget(self.meer)

        self.zoek.textChanged.connect(lambda _: self.tijdklok.start())
        self.soort.currentIndexChanged.connect(lambda _: self.tijdklok.start())
        self.alleen_kaartbeeld.toggled.connect(lambda _: self.tijdklok.start())
        self.meer.clicked.connect(self._meer_laden)
        self.destroyed.connect(self._beheer.sluit)
        self.lijst.viewport().installEventFilter(self)

    def eventFilter(self, bron, event) -> bool:
        # Een smaller of breder dock: de uitgeklapte regels krijgen de hoogte die bij de nieuwe breedte past.
        # Eerst het type, dan pas de lijst; een fout mag het filter niet uit (in PyQt6 is dat een qFatal).
        if event.type() != QEvent.Type.Resize:
            return False
        if sip.isdeleted(self.lijst) or bron is not self.lijst.viewport():  # bij het sluiten kan de lijst al weg zijn
            return False
        try:
            for i in range(self.lijst.count()):
                item = self.lijst.item(i)
                rij = self.lijst.itemWidget(item)
                if rij is not None and rij.uitklap.isChecked():
                    self._pas_hoogte_aan(item, rij)
        except Exception as fout:
            # Niet stil, maar ook niet uit het filter: in PyQt6 breekt dat het proces af.
            QgsMessageLog.logMessage(
                f"Register: de hoogte van een uitgeklapte regel is niet bijgewerkt ({type(fout).__name__}: {fout})",
                "motomo",
                Qgis.MessageLevel.Warning,
            )
        return False

    def _pas_hoogte_aan(self, item: QListWidgetItem, rij: RecordRow) -> None:
        """Dicht: de hoogte van toen. Open: het detail breekt af op de zichtbare breedte van de lijst, ook als de
        dichte regel breder is (dan schuift alleen die regel), en de hoogte wordt daarbij uitgerekend."""
        hoogte = rij.hoogte_dicht
        if rij.uitklap.isChecked() and rij.detail is not None:
            marges = rij.layout().contentsMargins()
            breedte = max(1, self.lijst.viewport().width() - marges.left() - marges.right())
            rij.detail.setMaximumWidth(breedte)
            hoogte += rij.layout().spacing() + rij.detail.heightForWidth(breedte)
        else:
            hoogte = rij.sizeHint().height()
        item.setSizeHint(QSize(rij.breedte_dicht, hoogte))

    def toon_verwant(self, verwant: Verwant) -> None:
        """Zoekt precies het verwante item (`ids`) in zijn verzameling; zoekveld en keuzelijst tonen dat item."""
        soorten = [id for _, id in SOORTEN]
        if verwant.collection not in soorten:
            return
        for widget in (self.zoek, self.soort):
            widget.blockSignals(True)
        try:
            self.soort.setCurrentIndex(soorten.index(verwant.collection))
            self.zoek.setText(verwant.id)
        finally:
            for widget in (self.zoek, self.soort):
                widget.blockSignals(False)
        self._zoeken(0, {"collection": verwant.collection, "q": "", "bbox": None, "ids": (verwant.id,)})

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.ververs_als_nodig()
        if not self._geladen:
            # De eerste keer dat het tabblad zichtbaar wordt: het hele register, zodat het niet leeg begint.
            self._geladen = True
            self._zoeken(0)

    def markeer_in_catalogus(self, ids: Iterable[str]) -> None:
        """Zet het label "in je catalogus" op de regels waarvan `Record.id` in `ids` zit."""
        self._in_catalogus = frozenset(ids)
        for i in range(self.lijst.count()):
            self._markeer(self.lijst.itemWidget(self.lijst.item(i)))

    def _markeer(self, rij: RecordRow) -> None:
        rij.set_in_catalogus(rij.record.id in self._in_catalogus)

    def _rijen(self) -> list[RecordRow]:
        return [self.lijst.itemWidget(self.lijst.item(i)) for i in range(self.lijst.count())]

    # -- toevoegen aan een project ---------------------------------------------------------------------------

    def kan_schrijven(self) -> bool:
        return self._schrijven is not None and self._ingelogd()

    def sessie_bijgewerkt(self) -> None:
        """Aanroepen als de sessie kan zijn gewijzigd: de knop "Voeg toe aan project…" volgt het inloggen. Uitgelogd
        vervalt een lopende toevoeging (en een open toestemmingsvenster), zoals bij `annuleer()`: een late uitkomst
        zet dan niets meer."""
        if not self.kan_schrijven() and (self.schrijf_bezig or self._schrijven_loopt()):
            self.annuleer()
            self._ververs_bij_tonen = False  # uitgelogd: er is niets te verversen
        for rij in self._rijen():
            if rij is not None:
                rij.sessie_bijgewerkt()

    def _schrijven_loopt(self) -> bool:
        return any(rij is not None and rij.toevoeg is not None and rij.toevoeg.stand != "rust" for rij in self._rijen())

    def ververs_als_nodig(self) -> None:
        """Een toevoeging werd afgebroken (dock dicht): zodra het dock weer zichtbaar is, ververst Mijn projecten,
        welk tabblad er ook voor staat."""
        if self._ververs_bij_tonen:
            self._ververs_bij_tonen = False
            afgeschermd(self._na_wijziging)

    def _maak_paneel(self, entiteit: str, ouder: QWidget) -> ToevoegPaneel:
        return ToevoegPaneel(entiteit, self, ouder)

    def open_url(self, url: str) -> None:
        self._open_url(url)

    def laad_projecten(self, paneel: ToevoegPaneel, terug: Terug) -> None:
        """De projecten zoals de dienst ze nu geeft, met het niveau van de gebruiker; nooit een oude lijst."""
        client = self._client
        self._beheer.start(
            "motomo: projecten laden",
            lambda _taak: catalog.projects(client),
            lambda fout, projecten: self._naar_paneel(paneel, terug, fout, projecten),
        )

    def voeg_toe(self, paneel: ToevoegPaneel, project: Project, terug: Terug) -> bool:
        if self._schrijven is None or self.schrijf_bezig:
            return False
        self.schrijf_bezig = True
        client, entiteit = self._client, paneel.entiteit

        def klaar(fout: BaseException | None, resultaat) -> None:
            self._toegevoegd(entiteit, fout)
            self._naar_paneel(paneel, terug, fout, resultaat)

        aanroep = lambda: catalog.add_entity(client, project.id, entiteit)  # noqa: E731 - draait in de taak
        self._schrijven.start("motomo: entiteit toevoegen", aanroep, klaar)
        return True

    def _toegevoegd(self, entiteit: str, fout: BaseException | None) -> None:
        """Op de hoofdthread, ook als de regel intussen weg is (een nieuwe zoekopdracht)."""
        self.schrijf_bezig = False
        if not self.kan_schrijven():
            return  # intussen uitgelogd: niets markeren, niets verversen
        if fout is None:
            # Meteen "in je catalogus", zonder te verversen; Mijn projecten haalt de stand van de vulling op.
            self.markeer_in_catalogus(self._in_catalogus | {entiteit})
            afgeschermd(self._na_wijziging)
            return
        if toevoegen.weigering(fout).onzeker:
            afgeschermd(self._na_wijziging)  # de uitkomst is niet bekend: laat de dienst zeggen hoe het staat

    @staticmethod
    def _naar_paneel(paneel: ToevoegPaneel, terug: Terug, fout, resultaat) -> None:
        if sip.isdeleted(paneel):
            return  # de regel is weg (nieuwe zoekopdracht of het tabblad sluit)
        afgeschermd(terug, fout, resultaat)

    def _zoeken(self, offset: int, parameters: dict | None = None) -> None:
        self.tijdklok.stop()
        if parameters is None:
            bbox = self._kaartbeeld() if self.alleen_kaartbeeld.isChecked() else None
            if self.alleen_kaartbeeld.isChecked() and bbox is None:
                # Niet stil zonder bbox zoeken: dat toont ook resultaten buiten het kaartbeeld.
                self._volgnummer += 1  # een lopende aanvraag mag deze melding niet overschrijven
                self.bezig = False
                self._melding(KAARTBEELD_ONBEKEND)
                self._status_bijwerken()
                return
            parameters = {
                "collection": SOORTEN[self.soort.currentIndex()][1],
                "q": self.zoek.text(),
                "bbox": bbox,
            }
        self._volgnummer += 1
        volgnummer = self._volgnummer
        self.bezig = True
        self.status.setText(BEZIG)
        self.meer.setEnabled(False)

        def werk(task: QgsTask):
            # Draait buiten de hoofdthread: geen widgets aanraken.
            return search(self._client, offset=offset, **parameters)

        def klaar(fout: BaseException | None, pagina: RecordPage | None) -> None:
            self._klaar(volgnummer, offset, parameters, fout, pagina)

        self._beheer.start("motomo: register doorzoeken", werk, klaar)

    def annuleer(self) -> None:
        """Lopende taken afbreken (dock gesloten); een latere terugroep raakt het tabblad niet meer."""
        self._beheer.annuleer()
        self._volgnummer += 1
        self.bezig = False
        if self.schrijf_bezig:
            self.schrijf_bezig = False
            self._ververs_bij_tonen = True
        for rij in self._rijen():
            if rij is not None and rij.toevoeg is not None:
                rij.toevoeg.afgebroken()
        if self._weergegeven is None:
            self._geladen = False  # er staat niets in de lijst: bij het volgende tonen opnieuw laden
        self._status_bijwerken()

    def sluit(self) -> None:
        """Bij unload: annuleren en daarna nooit meer een terugroep uitvoeren."""
        self._beheer.sluit()

    def _meer_laden(self) -> None:
        if self._volgende is not None and not self.bezig and self._weergegeven is not None:
            self._zoeken(self._volgende, self._weergegeven)

    def _klaar(self, volgnummer, offset, parameters, fout, pagina) -> None:
        # Op de hoofdthread. Een oudere aanvraag is ingehaald: zijn antwoord en zijn fout zijn niet meer van belang.
        if volgnummer != self._volgnummer:
            return
        self.bezig = False
        if fout is not None:
            self._melding(fout.message if isinstance(fout, ApiError) else ONVERWACHT)
            self._status_bijwerken()
            return
        if pagina is None:  # de taak is afgebroken
            self._status_bijwerken()
            return
        if offset == 0:
            self.lijst.clear()
        for record in pagina.items:
            self._toevoegen(record, parameters.get("collection"))
        self._weergegeven = parameters
        self._volgende = pagina.next_offset
        self._matched = pagina.matched
        self._status_bijwerken()

    def _toevoegen(self, record: Record, collection: str | None = None) -> None:
        rij = RecordRow(
            record,
            self._open_url,
            toon_verwant=self.toon_verwant,
            collection=collection,
            maak_paneel=self._maak_paneel if self._schrijven is not None else None,
            kan_schrijven=self.kan_schrijven,
        )
        self._markeer(rij)
        item = QListWidgetItem(self.lijst)
        item.setSizeHint(rij.sizeHint())
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsSelectable)
        self.lijst.setItemWidget(item, rij)
        rij.uitgeklapt.connect(lambda _: self._pas_hoogte_aan(item, rij))
        rij.hoogte_gewijzigd.connect(lambda: self._hoogte_na_wijziging(item, rij))

    def _hoogte_na_wijziging(self, item: QListWidgetItem, rij: RecordRow) -> None:
        """Als `_pas_hoogte_aan`, voor een terugroep die kan komen als de lijst al leeg is gemaakt (een nieuwe
        zoekopdracht) maar de regel nog niet weg is. Een fout mag het slot niet uit: in PyQt6 breekt dat het
        proces af."""
        try:
            if sip.isdeleted(rij) or self.lijst.row(item) < 0:
                return
            self._pas_hoogte_aan(item, rij)
        except RuntimeError:
            return  # het item is intussen opgeruimd

    def _status_bijwerken(self) -> None:
        if self._weergegeven is None:
            self.status.setText("")
        elif self.lijst.count() == 0:
            self.status.setText(GEEN_RESULTATEN)
        else:
            self.status.setText(f"{self.lijst.count()} van {self._matched}")
        self.meer.setEnabled(True)
        self.meer.setVisible(self._volgende is not None)
