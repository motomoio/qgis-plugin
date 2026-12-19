# SPDX-License-Identifier: GPL-2.0-or-later
"""Eén ingang voor een aanroep die de catalogus wijzigt: mist de sessie het recht `catalog:write`, dan eerst
toestemming vragen, daarna de aanroep één keer opnieuw. Importeert bewust niets uit qgis; het venster met Doorgaan en
Annuleren en de taken staan in ui/schrijven.py.

Het verloop, verdeeld over twee taken met het venster ertussen:

1. `probeer(aanroep)`: heeft de sessie de scope (bewaard bij het token), dan gewoon de aanroep. Mist hij, of antwoordt
   de dienst 403 `insufficient_scope`, dan `ToestemmingNodig`; er is dan niets gewijzigd.
2. Na Doorgaan: `met_toestemming(aanroep, ...)`: één toestemmingsvraag in de browser, dan één herhaling. Mislukt de
   vraag of geeft de dienst de scope niet, dan `NietUitgevoerd` en blijft de leessessie zoals hij was. Een 403
   `insufficient_scope` daarna is ook `NietUitgevoerd`: nooit een tweede vraag voor dezelfde schrijfactie.
"""

from __future__ import annotations

from typing import Callable, TypeVar

from .. import config
from ..api.errors import ApiError, NotLoggedIn
from .loopback import LoginCancelled, LoginTimedOut
from .oauth import AndereOrganisatie, OAuthSession, OpslagFout, ScopeNietToegestaan

T = TypeVar("T")

GEEN_TOESTEMMING = "Je gaf geen toestemming om je catalogus te wijzigen. Er is niets gewijzigd."
TE_LANG = "De toestemming in je browser duurde te lang. Er is niets gewijzigd."
NIET_TOEGEKEND = "motomo gaf de plugin geen toestemming om je catalogus te wijzigen. Er is niets gewijzigd."
OPNIEUW_AANMELDEN = (
    "motomo kent deze toestemming niet toe aan de huidige aanmelding van de plugin. Er is niets gewijzigd. "
    "Probeer het nog eens: de plugin meldt zich dan opnieuw aan bij motomo."
)
ANDERE_ORGANISATIE = (
    "Je koos in je browser een andere organisatie dan die waarmee je bent ingelogd. Er is niets gewijzigd en je "
    "blijft ingelogd zoals je was."
)
MISLUKT = "Toestemming vragen is mislukt: {reden} Er is niets gewijzigd."
ONBEKEND = "Toestemming vragen is mislukt. Er is niets gewijzigd."


class ToestemmingNodig(Exception):
    """De sessie mist de scope; er is niets gewijzigd. `na_weigering`: de dienst weigerde ondanks een bewaarde scope.
    `stand` gaat mee naar `met_toestemming`, zodat twee acties die tegelijk de scope misten één keer vragen."""

    def __init__(self, stand: int, na_weigering: bool):
        super().__init__("toestemming nodig")
        self.stand = stand
        self.na_weigering = na_weigering


class NietUitgevoerd(Exception):
    """De schrijfactie is niet uitgevoerd; de tekst is voor de gebruiker en bevat nooit een token of code."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message

    def __str__(self) -> str:
        return self.message


def mist_scope(fout: BaseException) -> bool:
    """Is dit de 403 waarmee de dienst zegt dat het token een scope mist? motomo's REST geeft
    `{"statusCode":403,"message":"insufficient_scope: <scope>"}` zonder kopregel (auth.guard.ts); de OAuth-vorm met
    `error` en `WWW-Authenticate: Bearer error="insufficient_scope"` (RFC 6750) wordt ook herkend (errors.py)."""
    if not isinstance(fout, ApiError) or fout.status != 403:
        return False
    return fout.code == "insufficient_scope" or fout.message.split(":", 1)[0].strip() == "insufficient_scope"


class Schrijfrecht:
    """Zie de moduletekst. Alle methoden draaien in een werkthread (netwerk en wachten op de browser)."""

    def __init__(self, sessie: OAuthSession, scope: str = config.SCHRIJFSCOPE):
        self._sessie = sessie
        self.scope = scope

    def probeer(self, aanroep: Callable[[], T]) -> T:
        stand = self._sessie.toestemming_stand()
        if not self._sessie.access_token():
            raise NotLoggedIn()
        if not self._sessie.heeft_scope(self.scope):
            raise ToestemmingNodig(stand, na_weigering=False)
        try:
            return aanroep()
        except ApiError as fout:
            if mist_scope(fout):
                raise ToestemmingNodig(stand, na_weigering=True) from None
            raise

    def met_toestemming(
        self, aanroep: Callable[[], T], cancelled: Callable[[], bool] = lambda: False, stand: int | None = None
    ) -> T:
        if not self._sessie.access_token():
            raise NotLoggedIn()
        try:
            sessie = self._sessie.vraag_scope(self.scope, cancelled, sinds=stand)
        except NotLoggedIn:
            raise
        except ScopeNietToegestaan:
            raise NietUitgevoerd(OPNIEUW_AANMELDEN) from None
        except LoginCancelled:
            raise NietUitgevoerd(GEEN_TOESTEMMING) from None
        except LoginTimedOut:
            raise NietUitgevoerd(TE_LANG) from None
        except AndereOrganisatie:
            raise NietUitgevoerd(ANDERE_ORGANISATIE) from None
        except (ApiError, OpslagFout) as fout:
            raise NietUitgevoerd(MISLUKT.format(reden=_zin(str(fout)))) from None
        except Exception:
            raise NietUitgevoerd(ONBEKEND) from None
        if self.scope not in sessie.scopes:
            raise NietUitgevoerd(NIET_TOEGEKEND)
        return self.na_toestemming(aanroep)

    def na_toestemming(self, aanroep: Callable[[], T]) -> T:
        """De aanroep na een geslaagde toestemming: weigert de dienst nog steeds, dan niet nog eens vragen."""
        try:
            return aanroep()
        except ApiError as fout:
            if mist_scope(fout):
                raise NietUitgevoerd(NIET_TOEGEKEND) from None
            raise


def _zin(tekst: str) -> str:
    tekst = tekst.strip()
    return tekst if tekst.endswith((".", "!", "?")) else tekst + "."
