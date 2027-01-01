# SPDX-License-Identifier: GPL-2.0-or-later
from qgis.gui import QgsDockWidget
from qgis.PyQt.QtWidgets import QTabWidget, QVBoxLayout, QWidget

from ..auth.schrijfrecht import Schrijfrecht
from .login_panel import LoginPanel
from .projects_tab import ProjectsTab
from .register_tab import RegisterTab
from .stijlen_tab import StijlenTab


class MotomoDock(QgsDockWidget):
    def __init__(
        self,
        session,
        client,
        melding,
        kaartbeeld=lambda: None,
        toon_op_kaart=lambda extent: None,
        parent=None,
        succes=None,
        kaartbrug=lambda: None,
        kaart=lambda: None,
        geselecteerde_lagen=lambda: [],
        open_project=None,
    ):
        super().__init__("motomo", parent)
        self.setObjectName("MotomoDock")
        self.tabs = QTabWidget(self)
        ingelogd = lambda: session.session() is not None  # noqa: E731
        self.register = RegisterTab(
            client,
            melding,
            kaartbeeld,
            parent=self,
            ingelogd=ingelogd,
            schrijfrecht=Schrijfrecht(session),
            # Na een toevoeging (of als de uitkomst niet bekend is): Mijn projecten haalt de stand opnieuw op.
            na_wijziging=lambda: self.projecten.vernieuwen(),
        )
        self.tabs.addTab(self.register, "Register")
        self.login = LoginPanel(session, self)
        self.projecten = ProjectsTab(
            client,
            melding,
            ingelogd=ingelogd,
            inloggen=self.login.inloggen.click,
            in_catalogus=self.register.markeer_in_catalogus,
            toon_op_kaart=toon_op_kaart,
            kaartbeeld=kaartbeeld,
            succes=succes,
            kaartbrug=kaartbrug,
            parent=self,
            schrijfrecht=Schrijfrecht(session),
            kaart=kaart,  # de kaart van QGIS: het kaartbeeld als gebied van een nieuw project
            open_project=open_project,
        )
        self.tabs.addTab(self.projecten, "Mijn projecten")
        self.stijlen = StijlenTab(
            client,
            melding,
            ingelogd=ingelogd,
            inloggen=self.login.inloggen.click,
            succes=succes,
            geselecteerde_lagen=geselecteerde_lagen,
            parent=self,
        )
        self.tabs.addTab(self.stijlen, "Stijlen")
        self.login.sessie_gewijzigd.connect(self.projecten.sessie_bijgewerkt)
        self.login.sessie_verlopen.connect(lambda _: self.projecten.sessie_bijgewerkt())
        self.login.sessie_gewijzigd.connect(self.register.sessie_bijgewerkt)
        self.login.sessie_verlopen.connect(lambda _: self.register.sessie_bijgewerkt())
        self.login.sessie_gewijzigd.connect(self.stijlen.sessie_bijgewerkt)
        self.login.sessie_verlopen.connect(lambda _: self.stijlen.sessie_bijgewerkt())
        self.projecten.sessie_bijgewerkt()
        self.stijlen.sessie_bijgewerkt()
        inhoud = QWidget(self)
        kolom = QVBoxLayout(inhoud)
        kolom.setContentsMargins(0, 0, 0, 0)
        kolom.addWidget(self.tabs, 1)
        kolom.addWidget(self.login)  # de statusregel onderin
        self.setWidget(inhoud)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        # Werd een toevoeging of loskoppeling afgebroken toen het dock dichtging, dan nu de stand ophalen, ook op
        # Mijn projecten.
        self.register.ververs_als_nodig()
        self.projecten.ververs_als_nodig()
        self.stijlen.ververs_als_nodig()

    def closeEvent(self, event) -> None:
        # Een gesloten dock heeft geen lopende aanvragen meer; het tabblad laadt opnieuw bij het volgende tonen.
        self.register.annuleer()
        self.projecten.annuleer()
        self.stijlen.annuleer()
        super().closeEvent(event)

    def project_geopend(self) -> None:
        """Er is een QGIS-project geopend."""
        self.projecten.project_geopend()
        self.stijlen.project_geopend()

    def project_gesloten(self) -> None:
        """Het QGIS-project is leeggemaakt: een nieuw project, of vóór een ander opengaat."""
        self.projecten.project_gesloten()
        self.stijlen.project_gesloten()

    def shutdown(self) -> None:
        """Bij het uitladen van de plugin: alle lopende taken afbreken en niets meer terugkoppelen."""
        self.register.sluit()
        self.projecten.sluit()
        self.stijlen.sluit()
        self.login.shutdown()
