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
from .oauth import (
    AndereGebruiker,
    AndereOrganisatie,
    IdentiteitOnbekend,
    OAuthSession,
    OpslagFout,
    ScopeNietToegestaan,
    SessieGewijzigd,
)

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
ANDERE_GEBRUIKER = (
    "In je browser is iemand anders bij motomo ingelogd dan in de plugin. Er is niets gewijzigd en je blijft "
    "ingelogd zoals je was. Log in je browser in als jezelf en probeer het opnieuw."
)
OPNIEUW_INLOGGEN = "Log opnieuw in bij motomo om je catalogus te kunnen wijzigen. Er is niets gewijzigd."
SESSIE_GEWIJZIGD = "Je logde uit of opnieuw in terwijl de toestemming liep. Er is niets gewijzigd."
ANDERE_SCOPE = "motomo vraagt voor deze actie een recht dat de plugin niet kan aanvragen. Er is niets gewijzigd."
REGISTRATIE_GEWEIGERD = "motomo staat de plugin niet toe om te vragen of hij je catalogus mag wijzigen."
GEWEIGERD = "motomo weigerde het verzoek (status {status})."
MISLUKT = "Toestemming vragen is mislukt: {reden} Er is niets gewijzigd."
ONBEKEND = "Toestemming vragen is mislukt. Er is niets gewijzigd."
AFGEBROKEN = "De schrijfactie is afgebroken. Er is niets gewijzigd."
# De taak van een schrijfactie stopte zonder uitkomst (geannuleerd in de taakbeheerder van QGIS): of de aanroep al weg
# was, is niet bekend. Hier en niet in ui/schrijven.py, zodat ook core/ hem kan herkennen.
ACTIE_AFGEBROKEN = "De schrijfactie is afgebroken."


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


def ontbrekende_scopes(fout: ApiError) -> set[str] | None:
    """Welke scopes de dienst mist volgens de 403: uit `insufficient_scope: a b` (motomo) of `scope` in de kopregel.
    None als dat er niet bij staat."""
    voor, teken, na = fout.message.partition(":")
    if teken and voor.strip() == "insufficient_scope" and na.split():
        return set(na.split())
    scope = fout.details.get("scope")
    if isinstance(scope, str) and scope.split():
        return set(scope.split())
    return None


def _reden(fout: ApiError) -> str:
    """Een vaste Nederlandse zin; nooit de ruwe tekst van de dienst (die is Engels en niet voor gebruikers)."""
    if fout.code == "invalid_scope":
        return REGISTRATIE_GEWEIGERD
    if fout.status == 0:
        return _zin(fout.message)  # een tekst van de plugin zelf, bijvoorbeeld "Geen verbinding met motomo."
    return GEWEIGERD.format(status=fout.status)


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
                if not self._eigen_scope(fout):
                    raise NietUitgevoerd(ANDERE_SCOPE) from None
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
        except SessieGewijzigd:
            raise NietUitgevoerd(SESSIE_GEWIJZIGD) from None
        except LoginCancelled:
            raise NietUitgevoerd(GEEN_TOESTEMMING) from None
        except LoginTimedOut:
            raise NietUitgevoerd(TE_LANG) from None
        except AndereOrganisatie:
            raise NietUitgevoerd(ANDERE_ORGANISATIE) from None
        except AndereGebruiker:
            raise NietUitgevoerd(ANDERE_GEBRUIKER) from None
        except IdentiteitOnbekend:
            raise NietUitgevoerd(OPNIEUW_INLOGGEN) from None
        except ApiError as fout:
            raise NietUitgevoerd(MISLUKT.format(reden=_reden(fout))) from None
        except OpslagFout as fout:
            raise NietUitgevoerd(MISLUKT.format(reden=_zin(str(fout)))) from None
        except Exception:
            raise NietUitgevoerd(ONBEKEND) from None
        if cancelled():
            raise NietUitgevoerd(AFGEBROKEN)  # de toestemming is er, maar de gebruiker wilde de actie niet meer
        if self.scope not in sessie.scopes:
            raise NietUitgevoerd(NIET_TOEGEKEND)
        return self.na_toestemming(aanroep)

    def na_toestemming(self, aanroep: Callable[[], T]) -> T:
        """De aanroep na een geslaagde toestemming: weigert de dienst nog steeds, dan niet nog eens vragen."""
        try:
            return aanroep()
        except ApiError as fout:
            if mist_scope(fout):
                raise NietUitgevoerd(NIET_TOEGEKEND if self._eigen_scope(fout) else ANDERE_SCOPE) from None
            raise

    def _eigen_scope(self, fout: ApiError) -> bool:
        """Mist alleen onze eigen scope (of zegt de dienst niet welke)? Alleen dan helpt toestemming vragen."""
        ontbreekt = ontbrekende_scopes(fout)
        return ontbreekt is None or ontbreekt == {self.scope}


def _zin(tekst: str) -> str:
    tekst = tekst.strip()
    return tekst if tekst.endswith((".", "!", "?")) else tekst + "."
