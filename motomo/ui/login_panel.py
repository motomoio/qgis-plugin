# SPDX-License-Identifier: GPL-2.0-or-later
"""De statusregel onderin het dock: inloggen, toegang aanvragen en wisselen van account."""

from __future__ import annotations

from typing import Callable

from qgis.core import QgsApplication, QgsTask
from qgis.PyQt.QtCore import QObject, QUrl, pyqtSignal
from qgis.PyQt.QtGui import QDesktopServices
from qgis.PyQt.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from .. import config
from ..api.errors import ApiError
from ..auth.loopback import LoginCancelled, LoginTimedOut
from ..auth.oauth import OAuthSession
from ..auth.store import SessionStoreError

NIET_INGELOGD = "Niet ingelogd"
HERVATTEN = "Sessie hervatten…"
BEZIG = "Bezig met inloggen in je browser…"
TE_LANG = "Inloggen duurde te lang. Probeer het opnieuw."
MISLUKT = "Inloggen is mislukt."


def open_url_in_browser(url: str) -> None:
    QDesktopServices.openUrl(QUrl(url))


class BrowserOpener(QObject):
    """open_browser voor OAuthSession: login draait in een taak, maar de browser opent op de hoofdthread."""

    _open = pyqtSignal(str)

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._open.connect(open_url_in_browser)

    def __call__(self, url: str) -> None:
        self._open.emit(url)


class LoginPanel(QWidget):
    sessie_verlopen = pyqtSignal(str)
    sessie_gewijzigd = pyqtSignal()

    def __init__(
        self,
        session: OAuthSession,
        parent: QWidget | None = None,
        open_url: Callable[[str], None] = open_url_in_browser,
    ):
        super().__init__(parent)
        self._session = session
        self._open_url = open_url
        self._task: QgsTask | None = None
        self._hervat_taak: QgsTask | None = None

        self.status = QLabel(self)
        self.melding = QLabel(self)
        self.melding.setWordWrap(True)
        self.inloggen = QPushButton("Inloggen", self)
        self.toegang = QPushButton("Toegang aanvragen", self)
        self.wissel = QPushButton("wissel…", self)
        self.annuleren = QPushButton("Annuleren", self)

        rij = QHBoxLayout()
        rij.setContentsMargins(0, 0, 0, 0)
        rij.addWidget(self.status, 1)
        for knop in (self.inloggen, self.toegang, self.wissel, self.annuleren):
            rij.addWidget(knop)
        kolom = QVBoxLayout(self)
        kolom.setContentsMargins(4, 2, 4, 2)
        kolom.addWidget(self.melding)
        kolom.addLayout(rij)

        self.inloggen.clicked.connect(self._inloggen)
        self.toegang.clicked.connect(lambda: self._open_url(config.REQUEST_MAILTO))
        self.wissel.clicked.connect(self._wisselen)
        self.annuleren.clicked.connect(self._annuleren)
        self.sessie_verlopen.connect(self._verlopen)
        self.sessie_gewijzigd.connect(self.refresh_state)
        # De callbacks komen uit een werkthread; een signal brengt ze naar de hoofdthread.
        session.on_logged_out = self.sessie_verlopen.emit
        session.on_session_changed = self.sessie_gewijzigd.emit
        self.hervat()
        self.refresh_state()

    def hervat(self) -> None:
        """Ligt er een refresh token, dan de sessie stil hervatten in een taak (geen netwerk op de hoofdthread)."""
        if self._hervat_taak is not None or self._task is not None or not self._session.has_stored_session():
            return
        self._hervat_taak = QgsTask.fromFunction(
            "motomo: sessie hervatten", lambda task: self._session.refresh(), on_finished=self._hervat_klaar
        )
        QgsApplication.taskManager().addTask(self._hervat_taak)

    def _hervat_klaar(self, fout: BaseException | None, resultaat=None) -> None:
        # Geen melding bij een mislukking: een verlopen sessie meldt `sessie_verlopen` zelf.
        self._hervat_taak = None
        self.refresh_state()

    def refresh_state(self) -> None:
        bezig = self._task is not None
        hervatten = self._hervat_taak is not None and not bezig
        sessie = None if bezig or hervatten else self._session.session()
        if hervatten:
            self.status.setText(HERVATTEN)
        elif bezig:
            self.status.setText(BEZIG)
        elif sessie is not None:
            delen = [d for d in (sessie.user_name, sessie.org_name) if d]
            self.status.setText(" · ".join(delen) if delen else "Ingelogd")
        else:
            self.status.setText(NIET_INGELOGD)
        self.melding.setVisible(bool(self.melding.text()))
        self.inloggen.setHidden(bezig or hervatten or sessie is not None)
        self.toegang.setHidden(bezig or hervatten or sessie is not None)
        self.wissel.setHidden(bezig or hervatten or sessie is None)
        self.annuleren.setHidden(not bezig)

    def shutdown(self) -> None:
        """Bij het uitladen van de plugin: een lopende login afbreken en niets meer terugkoppelen."""
        self._session.on_logged_out = None
        self._session.on_session_changed = None
        if self._hervat_taak is not None:
            self._hervat_taak.cancel()
        if self._task is not None:
            self._task.cancel()

    def _melding(self, tekst: str) -> None:
        self.melding.setText(tekst)

    def _inloggen(self) -> None:
        if self._task is not None or self._hervat_taak is not None:
            return
        self._melding("")

        def werk(task: QgsTask):
            return self._session.login(cancelled=task.isCanceled)

        self._task = QgsTask.fromFunction("motomo: inloggen", werk, on_finished=self._klaar)
        QgsApplication.taskManager().addTask(self._task)
        self.refresh_state()

    def _wisselen(self) -> None:
        try:
            self._session.logout()
        except SessionStoreError as fout:
            self._melding(str(fout))
            self.refresh_state()
            return
        self._inloggen()

    def _annuleren(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self.annuleren.setEnabled(False)

    def _klaar(self, fout: BaseException | None, resultaat=None) -> None:
        # Een taak die zonder uitzondering is afgebroken valt hier ook in: dan terug naar niet ingelogd.
        self._task = None
        self.annuleren.setEnabled(True)
        if isinstance(fout, ApiError):
            self._melding(fout.message)
        elif isinstance(fout, SessionStoreError):
            self._melding(str(fout))
        elif isinstance(fout, LoginTimedOut):
            self._melding(TE_LANG)
        elif fout is not None and not isinstance(fout, LoginCancelled):
            self._melding(MISLUKT)
        self.refresh_state()

    def _verlopen(self, tekst: str) -> None:
        self._melding(tekst)
        self.refresh_state()
