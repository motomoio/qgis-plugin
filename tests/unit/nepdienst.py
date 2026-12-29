# SPDX-License-Identifier: GPL-2.0-or-later
"""Een nagebootste motomo-dienst voor de toestemmingstests: transport én browser in één.

Gedraagt zich zoals de code van motomo (core, origin/main, december 2026) en better-auth 1.7.29 dat doen:

- Registratie (DCR): de client krijgt precies de scopes die hij bij registratie opgeeft, mits binnen DCR_SCOPES
  (`stack/apps/backend/src/auth/oauth-config.ts:29`; better-auth `persistOAuthClientRegistration`,
  `checkOAuthClient`).
- Autoriseren met een scope buiten de registratie: een redirect naar de client met `error=invalid_scope`
  (better-auth `authorize`, "The following scopes are invalid").
- Het token heeft de gevraagde scopes en het antwoord noemt ze in `scope`; verversen geeft nooit meer dan het
  oorspronkelijke token (better-auth `handleRefreshTokenGrant`).
- Een route met `@Scopes('catalog:write')` geeft een token zonder die scope 403 met de NestJS-vorm
  `{"statusCode":403,"message":"insufficient_scope: catalog:write","error":"Forbidden"}` en geen `WWW-Authenticate`
  (`stack/apps/backend/src/auth/auth.guard.ts:51-52`).
- De catalogus (#4425): `GET /org-catalog/projects` en `/entities` (`data:read`) en `/delivery`, en
  `PUT /org-catalog/projects/:id/entities/:entity` (`catalog:write`, `org-catalog.controller.ts`). Zonder niveau
  `wijzigen` 403 `PROJECT_NOT_EDITABLE` "Je mag dit project niet wijzigen." (ook voor een project dat er niet is;
  `catalog-refusal.ts`, `projectNotEditable`); een naam die geen entiteit kan zijn 404 `ENTITY_NOT_FOUND` met de tekst
  'Not Found' (`entity-param.pipe.ts`); de vorm is die van `refusalBody`: statusCode, error, code, message. Al
  gekoppeld is geen weigering (`datacatalog/src/samenstellen/catalogus.ts:58`). `zonder_codes`: de vormen van vóór
  #4423 (alleen statusCode, message, error).
  `toevoeg_antwoord` vervangt het antwoord van de PUT (een 402 van het abonnement, een 409).
- Loskoppelen (#4428): `GET /org-catalog/projects/:id/entities/:entity/leaving` (`data:read`, wel niveau `wijzigen`;
  `org-catalog.controller.ts:161-165`) geeft `{"entities": [...]}`: de entiteit als dit project haar laatste is, anders
  leeg (ook als ze niet aan het project hangt; `datacatalog/src/samenstellen/losmaken.ts:10-20`).
  `DELETE /org-catalog/projects/:id/entities/:entity[?confirmed=true]` (`catalog:write`, 204 zonder lichaam;
  `org-catalog.controller.ts:144-154`); zonder `confirmed=true` en met een entiteit die de catalogus verlaat 409
  `{"code":"ENTITY_LEAVES_CATALOG","entities":[...],"message":...}` zonder statusCode (`catalog-error-http.ts:29-31`).
  Een entiteit zonder project verdwijnt uit `/entities` (`losmaken.ts:31`). `voorvertoning_antwoord` en
  `los_antwoord` vervangen het antwoord van die routes.
- Project maken (#4426): `POST /org-catalog/projects` (`catalog:write`, `org-catalog.controller.ts:70-74`) met een
  lichaam met `area`. De ValidationPipe weigert een onbekend veld met 400 zonder code (`main.ts:64-70`); een lege naam
  is 400 `PROJECT_INVALID`, een vorm met meer dan 40.000 posities of een ongeldige vorm 400 `AREA_INVALID`
  (`datacatalog/src/samenstellen/project.ts`, `catalog-error-http.ts:27-30`). Het antwoord is 201 met het project
  (`CatalogProjectDto`, `area` van een vorm zonder geometrie: `{"kind": "shape"}`, `area-origin.ts:11`), niveau
  `wijzigen` voor de maker. `maak_antwoord` vervangt het antwoord; `bij_maken` loopt vlak ervoor. Een POST zonder
  `area` blijft de schrijfroute van de toestemmingstests (`_schrijf`). Een gebied uit een lijst
  (`{"kind": "areas", "areas": [...]}`) neemt hij aan als elke ref in `gebieden` staat en er hoogstens 500 zijn
  (`project-area-refs.service.ts:33-41`, `datacatalog/src/samenstellen/gebied.ts:41-50`), anders 400 `AREA_INVALID`.
- Gebieden zoeken (#4429): `GET /area-features?q=&type=` (`catalog:read`, `area-features.controller.ts:63-72`): `q`
  getrimd, leeg is 400 "Invalid query" zonder code, meer dan 100 tekens of een onbekend `type` ook; het antwoord is
  een lijst `{type, ref, label, context}` uit `gebieden` waarvan het label de term bevat, per type gesorteerd,
  hoogstens 8 per type (20 met `type`). Per gebruiker 30 per 10 s, daarboven 429 `{"statusCode": 429, "message": ...}`
  (`area-features.service.ts:48-51,102-115`). `zoek_antwoord` vervangt het antwoord; `zoek_vertraging_s` houdt per
  term het antwoord op; `zoekopdrachten` legt elke term vast. `GET /area-features/geometry` is voor een bearer dicht.
- Gebied aanpassen (#4427): `POST /org-catalog/projects/:id/area-preview` (`data:read`, 200,
  `project-area-preview.controller.ts:21-26`) en `PATCH /org-catalog/projects/:id` (`catalog:write`, 200 met het
  project, `org-catalog.controller.ts:126-130`), allebei met `CatalogProjectPatchDto` (`name`, `area`, `description`;
  een ander veld 400 zonder code). Eerst de rechten: een project dat er niet is 404 `PROJECT_NOT_FOUND`, zonder niveau
  `wijzigen` 403 `PROJECT_NOT_EDITABLE`, het werkgebied 409 `WORK_AREA_FIXED` zonder statusCode
  (`catalog-project-actions.ts:101-105`, `catalog-projects.service.ts:319-322`); dan het gebied (400 `AREA_INVALID`).
  Het gebied wordt opgeslagen zoals de dienst dat doet: zijn de vlakken (type en ref) dezelfde als opgeslagen, dan
  blijft het opgeslagen gebied staan, met zijn jaargangen; anders krijgt élk vlak de nieuwste jaargang uit
  `jaargangen` (`prepareArea` en `captureRef`, `project-shape-capture.ts:64-68`; motomoio/core#4443). De proefstand
  `{changed, fits, refusal, loses, entities: [{entity, loses, gains}]}` rekent zoals `areaChangeEffect`
  (`datacatalog/src/samenstellen/proefstand.ts`): per entiteit over alle projecten met die entiteit, een vlak alleen
  gedekt door hetzelfde vlak in dezelfde jaargang, heel Nederland dekt alles. `vol`: de poort van de database weigert
  (proefstand `fits: false` met `DATABASE_FULL`, het opslaan 402). `gebied_veranderd`: het opslaan geeft 409
  `AREA_CHANGED` (`catalog-projects.service.ts:282-285`). `proef_antwoord` en `patch_antwoord` vervangen het antwoord
  (een Response of een uitzondering); `bij_patch` loopt vlak voor het opslaan, `bij_proef` vlak voor een proefstand;
  `proef_lichamen` en `patch_lichamen` leggen de lichamen byte voor byte vast. Een vorm zonder coördinaten geeft op
  de proefstand 400 `AREA_EMPTY` (`assertShapeNotEmpty`, project-area-preview.service.ts:39-53).
- `GET /org-catalog/projects/:id` (`data:read`, org-catalog.controller.ts:76-81) geeft het project met `updatedAt`;
  het opslaan zet een nieuwe `updatedAt`, en `wijzig_gebied` doet wat een collega op motomo.nl doet: een ander
  gebied en een nieuwe `updatedAt`.

Alleen hostnamen onder `.example`; de browser roept de loopback-redirect op 127.0.0.1 echt aan.
"""

from __future__ import annotations

import base64
import hashlib
import itertools
import json
import re
import socket
import threading
import time
import urllib.request
from urllib.parse import parse_qs, urlencode, urlsplit

from motomo.api.transport import Response

API = "https://api.example"
PRM_URL = f"{API}/.well-known/oauth-protected-resource"
AS = f"{API}/api/auth"
META_URL = f"{API}/.well-known/oauth-authorization-server/api/auth"
AUTHORIZE = f"{AS}/oauth2/authorize"
TOKEN = f"{AS}/oauth2/token"
REGISTER = f"{AS}/oauth2/register"
REVOKE = f"{AS}/oauth2/revoke"
SCHRIJF_URL = f"{API}/org-catalog/projects"
LEES_URL = f"{API}/org-catalog/projects?lezen"
ZONDER_SCOPES_URL = f"{API}/geen-scopes"
ANDERE_SCOPE_URL = f"{API}/external-databases"
CATALOGUS = f"{API}/org-catalog"
TOEVOEG_PAD = re.compile(re.escape(CATALOGUS) + r"/projects/([^/?]+)/entities/([^/?]+)")
LOS_PAD = re.compile(re.escape(CATALOGUS) + r"/projects/([^/?]+)/entities/([^/?]+)(\?confirmed=[^&]*)?")
VERLAAT_PAD = re.compile(re.escape(CATALOGUS) + r"/projects/([^/?]+)/entities/([^/?]+)/leaving")
PROJECT_PAD = re.compile(re.escape(CATALOGUS) + r"/projects/([^/?]+)")
PROEF_PAD = re.compile(re.escape(CATALOGUS) + r"/projects/([^/?]+)/area-preview")
UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
ENTITEITNAAM = re.compile(r"[a-z_][a-z0-9_]{0,119}")
GEBIEDEN_URL = f"{API}/area-features"
SOORTEN = (
    "provincie",
    "gemeente",
    "wijk",
    "buurt",
    "corop",
    "veiligheidsregio",
    "landsdeel",
    "postcode_gebied",
    "postcode6_gebied",
    "woonplaats",
)

DCR_SCOPES = {"catalog:read", "catalog:write", "data:read", "databases:credentials", "offline_access"}
LEESSCOPES = "catalog:read data:read databases:credentials offline_access"


def _json(status: int, data) -> Response:
    return Response(status, {"content-type": "application/json"}, json.dumps(data).encode())


def jwt(**claims) -> str:
    def deel(data):
        return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")

    return f"{deel({'alg': 'RS256'})}.{deel(claims)}.handtekening"


def claims(token: str) -> dict:
    deel = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(deel + "=" * (-len(deel) % 4)))


class NepDienst:
    """Transport (`request`) en browser (`__call__`) van een nagebootste motomo."""

    def __init__(self, org: str = "org-1"):
        self.org = org  # de organisatie die de gebruiker in de browser kiest
        self.clients: dict[str, dict] = {}
        self.poorten: dict[str, int] = {}
        self.codes: dict[str, dict] = {}
        self.refresh_tokens: dict[str, dict] = {}
        self.access_tokens: dict[str, set[str]] = {}
        self.browser_urls: list[str] = []
        self.registraties = 0
        self.schrijfaanroepen = 0
        # Wat de gebruiker in de browser doet: "toestaan", "weigeren", "niets" (sluit het tabblad), of een lijst
        # scopes die hij toestaat (minder dan gevraagd).
        self.keuze: str | list[str] = "toestaan"
        self.browser_vertraging_s = 0.0
        self.weiger_schrijven = False  # de route weigert ook een token mét catalog:write (de rechten veranderden)
        self.gebruiker = "user-1"  # wie er in de browser is ingelogd (claim `sub`, better-auth: user.id)
        self.weglaten: set[str] = set()  # claims die nieuwe access tokens missen
        # Intrekken (better-auth /oauth2/revoke): een publieke client stuurt alleen client_id mee.
        self.revocation_endpoint: str | None = REVOKE
        self.intrekken_faalt: str | None = None  # "500" of "verbinding"
        self.ingetrokken: list[tuple[str, str]] = []  # (client_id, refresh token)
        self.aanroepen: list[tuple[str, str]] = []
        # Haken voor tests die iets laten gebeuren terwijl de gebruiker in de browser is of de code wordt ingewisseld.
        self.tijdens_browser = None
        self.bij_code = None
        self.zonder_refresh = False  # het tokenantwoord heeft geen refresh_token (geen offline_access)
        # De catalogus: projecten als dicts zoals CatalogProjectDto, entiteiten zoals CatalogEntityDto.
        self.projecten: list[dict] = []
        self.entiteiten: list[dict] = []
        self.toevoegingen: list[tuple[str, str]] = []  # (project, entiteit) per geslaagde PUT
        self.toevoeg_antwoord: Response | None = None
        self.toevoeg_vertraging_s = 0.0
        self.losgekoppeld: list[tuple[str, str, bool]] = []  # (project, entiteit, bevestigd) per geslaagde DELETE
        self.voorvertoning_antwoord: Response | None = None
        self.los_antwoord: Response | None = None
        self.los_vertraging_s = 0.0
        self.bij_los = None  # haak: loopt vlak voor de DELETE wordt afgehandeld (iemand anders wijzigt intussen)
        self.zonder_codes = False
        self.aangemaakt: list[dict] = []  # het lichaam van elke geslaagde POST /org-catalog/projects
        self.maak_antwoord: Response | None = None
        self.maak_vertraging_s = 0.0
        self.bij_maken = None
        # Gebieden zoeken: AreaFeature-dicts; `zoek_antwoord` vervangt elk antwoord (een Response of een uitzondering).
        self.gebieden: list[dict] = []
        self.zoekopdrachten: list[str] = []
        self.zoek_antwoord: Response | Exception | None = None
        self.zoek_vertraging_s: dict[str, float] = {}
        self._zoek_venster: dict[str, tuple[float, int]] = {}
        # Gebied aanpassen: de nieuwste jaargang per (type, ref); een vlak zonder staat er zonder `vintage`.
        self.jaargangen: dict[tuple[str, str], str] = {}
        self.vol = False
        self.gebied_veranderd = False
        self.proef_antwoord: Response | Exception | None = None
        self.patch_antwoord: Response | Exception | None = None
        # De toetsen onder het slot (motomoio/core#4698). Leeg: een dienst van vóór backend v0.259.4, die de velden
        # weigert als onbekend (400).
        self.toets_velden: tuple[str, ...] = ("expectedUpdatedAt", "confirmedLoss")
        self.bij_patch = None
        self.bij_proef = None
        self._versie = itertools.count(1)
        self.proef_lichamen: list[bytes] = []
        self.patch_lichamen: list[bytes] = []
        self._teller = itertools.count(1)
        self._lock = threading.Lock()

    # -- hulp voor tests --------------------------------------------------------------------------------------

    def registreer_bestaand(self, scopes: str = LEESSCOPES, port: int = 0) -> str:
        """Een client van vóór deze versie: geregistreerd met alleen de leesscopes."""
        if not port:
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                port = s.getsockname()[1]
        cid = f"cid-{next(self._teller)}"
        self.clients[cid] = {"scopes": set(scopes.split()), "redirect": f"http://127.0.0.1:{port}/callback"}
        self.poorten[cid] = port
        return cid

    def geef_refresh_token(self, client_id: str, scopes: str = LEESSCOPES) -> str:
        rt = f"rt-{next(self._teller)}"
        self.refresh_tokens[rt] = {
            "client_id": client_id,
            "scopes": scopes.split(),
            "org": self.org,
            "user": self.gebruiker,
        }
        return rt

    # -- transport --------------------------------------------------------------------------------------------

    def request(self, method, url, headers, body, timeout_s=30) -> Response:
        if method == "GET" and url.startswith(GEBIEDEN_URL + "?"):
            term = parse_qs(urlsplit(url).query).get("q", [""])[0]
            if self.zoek_vertraging_s.get(term):
                time.sleep(self.zoek_vertraging_s[term])
        if method == "PUT" and self.toevoeg_vertraging_s:
            time.sleep(self.toevoeg_vertraging_s)
        if method == "DELETE" and self.los_vertraging_s:
            time.sleep(self.los_vertraging_s)
        if method == "POST" and url == SCHRIJF_URL and self.maak_vertraging_s:
            time.sleep(self.maak_vertraging_s)
        if method == "POST" and url == SCHRIJF_URL and self.bij_maken is not None:
            haak, self.bij_maken = self.bij_maken, None
            haak()
        if method == "DELETE" and self.bij_los is not None:
            haak, self.bij_los = self.bij_los, None
            haak()
        if method == "PATCH" and self.bij_patch is not None:
            haak, self.bij_patch = self.bij_patch, None
            haak()
        if method == "POST" and url.endswith("/area-preview") and self.bij_proef is not None:
            haak, self.bij_proef = self.bij_proef, None
            haak()
        if method == "POST" and url == TOKEN and self.bij_code is not None:
            velden = {k: v[0] for k, v in parse_qs(body.decode()).items()}
            if velden.get("grant_type") == "authorization_code":
                haak, self.bij_code = self.bij_code, None
                haak()
        with self._lock:
            self.aanroepen.append((method, url))
            if url == REVOKE and self.intrekken_faalt == "verbinding":
                from motomo.api.errors import ApiError

                raise ApiError(0, None, "Geen verbinding met motomo.")
            return self._request(method, url, headers, body)

    def _request(self, method, url, headers, body) -> Response:
        if (method, url) == ("GET", PRM_URL):
            return _json(200, {"resource": "https://api.motomo.nl/", "authorization_servers": [AS]})
        if (method, url) == ("GET", META_URL):
            meta = {
                "issuer": AS,
                "authorization_endpoint": AUTHORIZE,
                "token_endpoint": TOKEN,
                "registration_endpoint": REGISTER,
            }
            if self.revocation_endpoint is not None:
                meta["revocation_endpoint"] = self.revocation_endpoint
            return _json(200, meta)
        if (method, url) == ("POST", REVOKE):
            return self._trek_in({k: v[0] for k, v in parse_qs(body.decode()).items()})
        if (method, url) == ("POST", REGISTER):
            return self._registreer(json.loads(body))
        if (method, url) == ("POST", TOKEN):
            return self._token({k: v[0] for k, v in parse_qs(body.decode()).items()})
        if method == "GET" and url == f"{CATALOGUS}/projects":
            return self._bearer(headers, "data:read") or _json(200, self.projecten)
        if method == "GET" and url == f"{CATALOGUS}/entities":
            return self._bearer(headers, "data:read") or _json(200, self.entiteiten)
        if method == "GET" and url == f"{CATALOGUS}/delivery":
            return self._bearer(headers, "data:read") or _json(200, {"state": "delivering", "databaseId": "db1"})
        if method == "PUT" and (gevonden := TOEVOEG_PAD.fullmatch(url)):
            return self._voeg_toe(headers, *gevonden.groups())
        if method == "GET" and (gevonden := VERLAAT_PAD.fullmatch(url)):
            return self._verlaat(headers, *gevonden.groups())
        if method == "DELETE" and (gevonden := LOS_PAD.fullmatch(url)):
            project_id, entiteit, query = gevonden.groups()
            return self._koppel_los(headers, project_id, entiteit, query == "?confirmed=true")
        if method == "POST" and (gevonden := PROEF_PAD.fullmatch(url)):
            return self._proef(headers, gevonden.group(1), body)
        if method == "PATCH" and (gevonden := PROJECT_PAD.fullmatch(url)):
            return self._patch(headers, gevonden.group(1), body)
        if method == "GET" and (gevonden := PROJECT_PAD.fullmatch(url)):
            return self._een_project(headers, gevonden.group(1))
        if method == "GET" and url.startswith(GEBIEDEN_URL + "/geometry"):
            return self._bearer(headers, "catalog:read") or _json(
                403, {"statusCode": 403, "message": "bearer niet toegestaan op deze route", "error": "Forbidden"}
            )
        if method == "GET" and url.startswith(GEBIEDEN_URL + "?"):
            return self._zoek(headers, url)
        if method == "POST" and url == SCHRIJF_URL and b'"area"' in (body or b""):
            return self._maak_project(headers, json.loads(body))
        if url == SCHRIJF_URL:
            return self._schrijf(headers)
        if url == LEES_URL:
            return self._bearer(headers, "catalog:read") or _json(200, [])
        if url == ANDERE_SCOPE_URL:
            return self._bearer(headers, "databases:write") or _json(200, [])
        if url == ZONDER_SCOPES_URL:
            # Een route zonder @Scopes: elke bearer wordt geweigerd, met of zonder catalog:write.
            return _json(
                403, {"statusCode": 403, "message": "bearer niet toegestaan op deze route", "error": "Forbidden"}
            )
        raise AssertionError(f"onverwachte aanroep {method} {url}")

    def _registreer(self, data) -> Response:
        gevraagd = set((data.get("scope") or " ".join(sorted(DCR_SCOPES))).split())
        if not gevraagd <= DCR_SCOPES:
            return _json(400, {"error": "invalid_scope", "error_description": "cannot request scope"})
        self.registraties += 1
        cid = f"cid-{next(self._teller)}"
        self.clients[cid] = {"scopes": gevraagd, "redirect": data["redirect_uris"][0]}
        return _json(
            201, {"client_id": cid, "scope": " ".join(sorted(gevraagd)), "redirect_uris": data["redirect_uris"]}
        )

    def _trek_in(self, f) -> Response:
        if self.intrekken_faalt == "500":
            return _json(500, {"error": "server_error"})
        if f.get("client_id") not in self.clients:
            return _json(401, {"error": "invalid_client"})
        rt = self.refresh_tokens.get(f.get("token", ""))
        if rt is not None and rt["client_id"] == f["client_id"]:
            del self.refresh_tokens[f["token"]]
            self.ingetrokken.append((f["client_id"], f["token"]))
        return Response(200, {}, b"")

    def _token(self, f) -> Response:
        if f.get("client_id") not in self.clients:
            return _json(401, {"error": "invalid_client", "error_description": "client not found"})
        if f["grant_type"] == "authorization_code":
            code = self.codes.pop(f.get("code", ""), None)
            if code is None or code["client_id"] != f["client_id"] or code["redirect"] != f.get("redirect_uri"):
                return _json(400, {"error": "invalid_grant"})
            verwacht = base64.urlsafe_b64encode(hashlib.sha256(f["code_verifier"].encode()).digest()).rstrip(b"=")
            if verwacht.decode() != code["challenge"]:
                return _json(400, {"error": "invalid_grant", "error_description": "pkce"})
            return self._uitgifte(f["client_id"], code["scopes"], code["org"], code["user"])
        if f["grant_type"] == "refresh_token":
            rt = self.refresh_tokens.pop(f.get("refresh_token", ""), None)
            if rt is None or rt["client_id"] != f["client_id"]:
                return _json(400, {"error": "invalid_grant"})
            return self._uitgifte(f["client_id"], rt["scopes"], rt["org"], rt["user"])
        return _json(400, {"error": "unsupported_grant_type"})

    def _uitgifte(self, client_id: str, scopes: list[str], org: str, user: str) -> Response:
        n = next(self._teller)
        alle = {"sub": user, "org": org, "org_name": f"Organisatie {org}", "user_name": "Mila", "n": n}
        access = jwt(**{k: v for k, v in alle.items() if k not in self.weglaten})
        self.access_tokens[access] = set(scopes)
        rt = f"rt-{n}"
        self.refresh_tokens[rt] = {"client_id": client_id, "scopes": list(scopes), "org": org, "user": user}
        antwoord = {
            "access_token": access,
            "token_type": "Bearer",
            "expires_in": 3600,
            "refresh_token": rt,
            "scope": " ".join(scopes),
        }
        if self.zonder_refresh:
            del antwoord["refresh_token"]
            del self.refresh_tokens[rt]
        return _json(200, antwoord)

    def _bearer(self, headers, scope) -> Response | None:
        token = headers.get("Authorization", "").removeprefix("Bearer ")
        if token not in self.access_tokens:
            return _json(401, {"statusCode": 401, "message": "invalid access token"})
        if scope not in self.access_tokens[token]:
            return _json(403, {"statusCode": 403, "message": f"insufficient_scope: {scope}", "error": "Forbidden"})
        return None

    def _schrijf(self, headers) -> Response:
        fout = self._bearer(headers, "catalog:write")
        if fout is None and self.weiger_schrijven:
            fout = _json(403, {"statusCode": 403, "message": "insufficient_scope: catalog:write", "error": "Forbidden"})
        if fout is not None:
            return fout
        self.schrijfaanroepen += 1
        return _json(201, {"id": "project-1"})

    def _maak_project(self, headers, data) -> Response:
        fout = self._bearer(headers, "catalog:write")
        if fout is not None:
            return fout
        onbekend = sorted(set(data) - {"name", "description", "area", *self.toets_velden})
        if onbekend:
            berichten = [f"property {veld} should not exist" for veld in onbekend]
            return _json(400, {"statusCode": 400, "message": berichten, "error": "Bad Request"})
        naam = data.get("name").strip() if isinstance(data.get("name"), str) else ""
        if not naam:
            return self._weigering(400, "Bad Request", "PROJECT_INVALID", "Geef het project een naam.")
        gebied = data.get("area")
        if isinstance(gebied, dict) and gebied.get("kind") == "areas":
            return self._maak_met_refs(data, naam, gebied)
        geometrie = gebied.get("geometry") if isinstance(gebied, dict) and gebied.get("kind") == "shape" else None
        if not isinstance(geometrie, dict) or geometrie.get("type") not in ("Polygon", "MultiPolygon"):
            return self._weigering(400, "Bad Request", "AREA_INVALID", "Kies een geldig gebied voor het project.")
        delen = [geometrie["coordinates"]] if geometrie["type"] == "Polygon" else geometrie["coordinates"]
        posities = sum(len(ring) for deel in delen for ring in deel)
        if posities > 40_000:
            tekst = "Deze vorm is te groot om te plakken (meer dan 40.000 punten). Vereenvoudig hem eerst."
            return self._weigering(400, "Bad Request", "AREA_INVALID", tekst)
        if self.maak_antwoord is not None:
            return self.maak_antwoord
        project = {
            "id": f"6f1c1d6a-0000-4000-8000-{next(self._teller):012d}",
            "name": naam,
            "area": {"kind": "shape"},
            "shape": {"key": "k", "areaKm2": 1.0, "fixedAt": "2026-12-25T10:00:00.000Z"},
            "entities": [],
            "level": "wijzigen",
            "workArea": False,
            "description": (data.get("description") or "").strip() or None,
        }
        self.projecten.append(project)
        self.aangemaakt.append(data)
        return _json(201, project)

    def _maak_met_refs(self, data: dict, naam: str, gebied: dict) -> Response:
        refs = gebied.get("areas")
        velden = {"type", "ref", "label", "context", "vintage"}
        if (
            set(gebied) != {"kind", "areas"}
            or not isinstance(refs, list)
            or not refs
            or not all(isinstance(r, dict) and set(r) <= velden for r in refs)
            or any("context" in r and not (isinstance(r["context"], str) and r["context"]) for r in refs)
        ):
            return self._weigering(400, "Bad Request", "AREA_INVALID", "Kies een geldig gebied voor het project.")
        if len(refs) > 500:
            tekst = "Een gebied heeft hoogstens 500 vlakken."
            return None, self._weigering(400, "Bad Request", "AREA_INVALID", tekst)
        bekend = {(g["type"], g["ref"]) for g in self.gebieden}
        onbekend = [r for r in refs if (r.get("type"), r.get("ref")) not in bekend]
        if onbekend:
            tekst = "Onbekend gebied: " + ", ".join(f"{r.get('type')} {r.get('ref')}" for r in onbekend) + "."
            return self._weigering(400, "Bad Request", "AREA_INVALID", tekst)
        if self.maak_antwoord is not None:
            return self.maak_antwoord
        project = {
            "id": f"6f1c1d6a-0000-4000-8000-{next(self._teller):012d}",
            "name": naam,
            "area": {"kind": "areas", "areas": refs},
            "shape": {"key": "k", "areaKm2": 1.0, "fixedAt": "2026-12-25T10:00:00.000Z"},
            "entities": [],
            "level": "wijzigen",
            "workArea": False,
            "description": (data.get("description") or "").strip() or None,
        }
        self.projecten.append(project)
        self.aangemaakt.append(data)
        return _json(201, project)

    def _zoek(self, headers, url: str) -> Response:
        fout = self._bearer(headers, "catalog:read")
        if fout is not None:
            return fout
        params = {k: v[0] for k, v in parse_qs(urlsplit(url).query, keep_blank_values=True).items()}
        term = params.get("q", "").strip()
        self.zoekopdrachten.append(term)  # elke zoekopdracht die de dienst bereikte, ook een geweigerde
        token = headers.get("Authorization", "").removeprefix("Bearer ")
        nu = time.monotonic()
        gebruiker = claims(token).get("sub", "?")
        begin, aantal = self._zoek_venster.get(gebruiker, (nu, 0))
        if nu - begin >= 10:
            begin, aantal = nu, 0
        if aantal >= 30:
            tekst = "Te veel zoekopdrachten, probeer het over een paar seconden opnieuw"
            return _json(429, {"statusCode": 429, "message": tekst})
        self._zoek_venster[gebruiker] = (begin, aantal + 1)
        if self.zoek_antwoord is not None:
            if isinstance(self.zoek_antwoord, Exception):
                raise self.zoek_antwoord
            return self.zoek_antwoord
        soort = params.get("type")
        if not term or len(term) > 100 or (soort is not None and soort not in SOORTEN):
            return _json(400, {"statusCode": 400, "message": "Invalid query", "error": "Bad Request"})
        # Per type in de volgorde van AREA_TYPES, daarbinnen op naam, en per type afgekapt: 8 zonder `type`, 20 met
        # (`searchPlan`, area-features.service.ts:66-73; `mapSearchData`, area-types.ts:160-176).
        limiet = 20 if soort else 8
        gevonden = []
        for t in SOORTEN if soort is None else (soort,):
            van_type = sorted(
                (g for g in self.gebieden if g["type"] == t and term.lower() in g["label"].lower()),
                key=lambda g: g["label"],
            )
            gevonden += van_type[:limiet]
        return _json(200, gevonden)

    def _weigering(self, status: int, error: str, code: str, message: str) -> Response:
        if self.zonder_codes:
            return _json(status, {"statusCode": status, "message": message, "error": error})
        return _json(status, {"statusCode": status, "error": error, "code": code, "message": message})

    def _voeg_toe(self, headers, project_id: str, entiteit: str) -> Response:
        fout = self._bearer(headers, "catalog:write")
        if fout is not None:
            return fout
        if not ENTITEITNAAM.fullmatch(entiteit):
            return self._weigering(404, "Not Found", "ENTITY_NOT_FOUND", "Not Found")
        project = next((p for p in self.projecten if p["id"] == project_id), None)
        if project is None or project.get("level") != "wijzigen":
            return self._weigering(403, "Forbidden", "PROJECT_NOT_EDITABLE", "Je mag dit project niet wijzigen.")
        if self.toevoeg_antwoord is not None:
            return self.toevoeg_antwoord
        self.toevoegingen.append((project_id, entiteit))
        if entiteit not in project["entities"]:
            project["entities"].append(entiteit)
        rij = next((e for e in self.entiteiten if e["entity"] == entiteit), None)
        if rij is None:
            rij = {"entity": entiteit, "known": True, "refresh": "auto", "aspects": [], "projectIds": []}
            # Zoals de verrijking van GET /entities het geeft: een tabel die nog op de eerste vulling wacht.
            self.entiteiten.append(
                {
                    **rij,
                    "title": entiteit.capitalize(),
                    "table": entiteit,
                    "state": {
                        "filled": False,
                        "updatedAt": None,
                        "rows": None,
                        "bytes": None,
                        "failed": False,
                        "update": {"kind": "pending"},
                    },
                }
            )
            rij = self.entiteiten[-1]
        if project_id not in rij["projectIds"]:
            rij["projectIds"].append(project_id)
        # Het antwoord is de kale weergave (`viewOf` in catalogus.ts:29-34), zonder stand.
        return _json(200, {k: rij[k] for k in ("entity", "known", "refresh", "aspects", "projectIds")})

    def _mag_wijzigen(self, project_id: str, entiteit: str) -> tuple[dict | None, Response | None]:
        if not ENTITEITNAAM.fullmatch(entiteit):
            return None, self._weigering(404, "Not Found", "ENTITY_NOT_FOUND", "Not Found")
        project = next((p for p in self.projecten if p["id"] == project_id), None)
        if project is None or project.get("level") != "wijzigen":
            return None, self._weigering(403, "Forbidden", "PROJECT_NOT_EDITABLE", "Je mag dit project niet wijzigen.")
        return project, None

    def _verlaat_lijst(self, project_id: str, entiteit: str) -> list[str]:
        houders = [p["id"] for p in self.projecten if entiteit in p["entities"]]
        return [entiteit] if houders == [project_id] else []

    def _verlaat(self, headers, project_id: str, entiteit: str) -> Response:
        fout = self._bearer(headers, "data:read")
        if fout is not None:
            return fout
        _, fout = self._mag_wijzigen(project_id, entiteit)
        if fout is not None:
            return fout
        if self.voorvertoning_antwoord is not None:
            return self.voorvertoning_antwoord
        return _json(200, {"entities": self._verlaat_lijst(project_id, entiteit)})

    def _koppel_los(self, headers, project_id: str, entiteit: str, bevestigd: bool) -> Response:
        fout = self._bearer(headers, "catalog:write")
        if fout is not None:
            return fout
        project, fout = self._mag_wijzigen(project_id, entiteit)
        if fout is not None:
            return fout
        if self.los_antwoord is not None:
            return self.los_antwoord
        verlaat = self._verlaat_lijst(project_id, entiteit)
        if verlaat and not bevestigd:
            tekst = "Deze entiteit verdwijnt uit je catalogus, met zijn tabel. Bevestig om door te gaan."
            return _json(409, {"code": "ENTITY_LEAVES_CATALOG", "entities": verlaat, "message": tekst})
        if entiteit in project["entities"]:
            project["entities"].remove(entiteit)
        for rij in self.entiteiten:
            if rij["entity"] == entiteit and project_id in rij.get("projectIds", []):
                rij["projectIds"].remove(project_id)
        self.entiteiten = [r for r in self.entiteiten if r["entity"] != entiteit or r.get("projectIds")]
        self.losgekoppeld.append((project_id, entiteit, bevestigd))
        return Response(204, {}, b"")

    # -- gebied aanpassen --------------------------------------------------------------------------------------

    def _voorbereid(self, headers, project_id: str, body, scope: str) -> tuple[dict | None, dict | None, Response | None]:  # noqa: E501
        """Wat proefstand en opslaan allebei doen vóór de poorten: scope, rechten, werkgebied, invoer. Geeft het
        project en het gebied zoals het zou worden opgeslagen, of het foutantwoord."""
        fout = self._bearer(headers, scope)
        if fout is not None:
            return None, None, fout
        if not UUID.fullmatch(project_id):
            tekst = "Validation failed (uuid is expected)"
            return None, None, _json(400, {"statusCode": 400, "message": tekst, "error": "Bad Request"})
        project = next((p for p in self.projecten if p["id"] == project_id), None)
        if project is None:
            return None, None, self._weigering(404, "Not Found", "PROJECT_NOT_FOUND", "Dit project bestaat niet.")
        if project.get("level") != "wijzigen":
            tekst = "Je mag dit project niet wijzigen."
            return None, None, self._weigering(403, "Forbidden", "PROJECT_NOT_EDITABLE", tekst)
        if project.get("workArea"):
            tekst = "Het werkgebied pas je aan in de instellingen van je organisatie."
            return None, None, _json(409, {"code": "WORK_AREA_FIXED", "message": tekst})
        try:
            data = json.loads(body or b"")
        except ValueError:
            data = None
        if not isinstance(data, dict):
            return None, None, _json(400, {"statusCode": 400, "message": "Bad Request", "error": "Bad Request"})
        onbekend = sorted(set(data) - {"name", "description", "area", *self.toets_velden})
        if onbekend:
            berichten = [f"property {veld} should not exist" for veld in onbekend]
            return None, None, _json(400, {"statusCode": 400, "message": berichten, "error": "Bad Request"})
        if "area" not in data:
            return project, None, None
        gebied, fout = self._gebied_voor(project, data["area"])
        return project, gebied, fout

    def _gebied_voor(self, project: dict, gebied) -> tuple[dict | None, Response | None]:
        ongeldig = self._weigering(400, "Bad Request", "AREA_INVALID", "Kies een geldig gebied voor het project.")
        soort = gebied.get("kind") if isinstance(gebied, dict) else None
        opgeslagen = self._opgeslagen(project)
        if soort == "none" and set(gebied) == {"kind"}:
            return {"kind": "none"}, None
        if soort == "shape":
            geometrie = gebied.get("geometry")
            if set(gebied) != {"kind", "geometry"} or not isinstance(geometrie, dict):
                return None, ongeldig
            if geometrie.get("type") not in ("Polygon", "MultiPolygon"):
                return None, ongeldig
            return {"kind": "shape", "geometry": geometrie}, None
        if soort != "areas":
            return None, ongeldig
        refs = gebied.get("areas")
        velden = {"type", "ref", "label", "context", "vintage"}
        if (
            set(gebied) != {"kind", "areas"}
            or not isinstance(refs, list)
            or not all(isinstance(r, dict) and set(r) <= velden for r in refs)
            or not all(isinstance(r.get(v), str) and r[v] for r in refs for v in ("type", "ref", "label"))
            or any(v in r and not (isinstance(r[v], str) and r[v]) for r in refs for v in ("context", "vintage"))
        ):
            return None, ongeldig
        had = [(a["type"], a["ref"]) for a in opgeslagen.get("areas", [])] if opgeslagen.get("kind") == "areas" else []
        sleutels = [(r["type"], r["ref"]) for r in refs]
        groeit = bool(set(sleutels) - set(had)) or len(sleutels) > len(had)
        if groeit and len(sleutels) > 500:
            return None, self._weigering(400, "Bad Request", "AREA_INVALID", "Een gebied heeft hoogstens 500 vlakken.")
        bekend = {(g["type"], g["ref"]) for g in self.gebieden} | set(had)
        onbekend = [r for r in refs if (r["type"], r["ref"]) not in bekend]
        if onbekend:
            tekst = "Onbekend gebied: " + ", ".join(f"{r['type']} {r['ref']}" for r in onbekend) + "."
            return None, self._weigering(400, "Bad Request", "AREA_INVALID", tekst)
        if opgeslagen.get("kind") == "areas" and sorted(sleutels) == sorted(had):
            return opgeslagen, None  # hetzelfde gebied: het opgeslagen gebied blijft, met zijn jaargangen
        vastgelegd = []
        for r in refs:
            ref = {k: v for k, v in r.items() if k != "vintage"}
            jaargang = self.jaargangen.get((r["type"], r["ref"]))
            vastgelegd.append({**ref, "vintage": jaargang} if jaargang else ref)
        return {"kind": "areas", "areas": vastgelegd}, None

    @staticmethod
    def _opgeslagen(project: dict) -> dict:
        """Het opgeslagen gebied, met de vorm: `area` in het antwoord heeft bij een vorm geen geometrie."""
        return project.get("_vastgelegd") or project.get("area") or {"kind": "none"}

    @staticmethod
    def _stukken(gebieden: list[dict]) -> tuple[bool, set[str]]:
        overal = False
        stukken: set[str] = set()
        for g in gebieden:
            soort = g.get("kind")
            if soort == "none" or (soort == "areas" and not g.get("areas")):
                overal = True
            elif soort == "areas":
                stukken |= {f"a:{a['type']}:{a['ref']}:{a.get('vintage', '')}" for a in g["areas"]}
            elif soort == "shape":
                stukken.add("s:" + json.dumps(g.get("geometry"), sort_keys=True))
            else:
                stukken.add("r:" + json.dumps(g, sort_keys=True))
        return overal, stukken

    def _dekt(self, dekking: list[dict], gedekt: list[dict]) -> bool:
        if not gedekt:
            return True
        if not dekking:
            return False
        buiten_overal, buiten = self._stukken(dekking)
        binnen_overal, binnen = self._stukken(gedekt)
        if buiten_overal:
            return True
        return not binnen_overal and binnen <= buiten

    def _effect(self, project: dict, gebied: dict) -> dict:
        oud = self._opgeslagen(project)
        changed = self._stukken([oud]) != self._stukken([gebied]) or oud.get("kind") != gebied.get("kind")
        entiteiten = []
        if changed:
            for naam in project.get("entities", []):
                anderen = [
                    self._opgeslagen(p)
                    for p in self.projecten
                    if naam in p.get("entities", []) and p["id"] != project["id"]
                ]
                voor, na = [*anderen, oud], [*anderen, gebied]
                verlies, winst = not self._dekt(na, voor), not self._dekt(voor, na)
                entiteiten.append({"entity": naam, "loses": verlies, "gains": winst})
        return {"changed": changed, "loses": any(e["loses"] for e in entiteiten), "entities": entiteiten}

    def wijzig_gebied(self, project_id: str, area: dict) -> None:
        """Een collega wijzigt het gebied op motomo.nl: een ander gebied en een nieuwe `updatedAt`."""
        project = next(p for p in self.projecten if p["id"] == project_id)
        project.pop("_vastgelegd", None)
        project["area"] = area
        project["updatedAt"] = self._nieuwe_versie()

    def _nieuwe_versie(self) -> str:
        return f"2026-12-26T10:{next(self._versie):02d}:00.000Z"

    def _antwoord(self, project: dict) -> dict:
        antwoord = {k: v for k, v in project.items() if not k.startswith("_")}
        antwoord.setdefault("updatedAt", "2026-12-01T09:00:00.000Z")
        return antwoord

    def _een_project(self, headers, project_id: str) -> Response:
        fout = self._bearer(headers, "data:read")
        if fout is not None:
            return fout
        if not UUID.fullmatch(project_id):
            tekst = "Validation failed (uuid is expected)"
            return _json(400, {"statusCode": 400, "message": tekst, "error": "Bad Request"})
        project = next((p for p in self.projecten if p["id"] == project_id), None)
        if project is None:
            return self._weigering(404, "Not Found", "PROJECT_NOT_FOUND", "Dit project bestaat niet.")
        return _json(200, self._antwoord(project))

    def _vol_weigering(self) -> dict:
        return {"code": "DATABASE_FULL", "message": "Dit past niet in de database van je abonnement."}

    def _proef(self, headers, project_id: str, body) -> Response:
        self.proef_lichamen.append(bytes(body or b""))
        project, gebied, fout = self._voorbereid(headers, project_id, body, "data:read")
        if fout is not None:
            return fout
        if self.proef_antwoord is not None:
            if isinstance(self.proef_antwoord, Exception):
                raise self.proef_antwoord
            return self.proef_antwoord
        if gebied is None:
            return _json(200, {"changed": False, "fits": True, "refusal": None, "loses": False, "entities": []})
        if gebied["kind"] == "shape" and not gebied["geometry"].get("coordinates"):
            return self._weigering(400, "Bad Request", "AREA_EMPTY", "Het gebied is leeg.")
        effect = self._effect(project, gebied)
        weigering = self._vol_weigering() if self.vol else None
        stand = {"changed": effect["changed"], "fits": weigering is None, "refusal": weigering}
        return _json(200, {**stand, "loses": effect["loses"], "entities": effect["entities"]})

    def _patch(self, headers, project_id: str, body) -> Response:
        project, gebied, fout = self._voorbereid(headers, project_id, body, "catalog:write")
        if fout is not None:
            return fout
        if self.patch_antwoord is not None:
            if isinstance(self.patch_antwoord, Exception):
                raise self.patch_antwoord
            return self.patch_antwoord
        if gebied is not None and self.vol:
            weigering = self._vol_weigering()
            return self._weigering(402, "Payment Required", weigering["code"], weigering["message"])
        toets = self._toets(project, gebied, json.loads(body))
        if toets is not None:
            return toets
        if gebied is not None and self.gebied_veranderd:
            tekst = "Het gebied van dit project is intussen door iemand anders gewijzigd. Probeer het opnieuw."
            return _json(409, {"code": "AREA_CHANGED", "message": tekst})
        self.patch_lichamen.append(bytes(body or b""))
        if gebied is not None:
            project["_vastgelegd"] = gebied
            project["area"] = {"kind": "shape"} if gebied["kind"] == "shape" else gebied
            vorm = {"key": "k2", "areaKm2": 2.0, "fixedAt": "2026-12-26T10:00:00.000Z"}
            project["shape"] = None if gebied["kind"] == "none" else vorm
            project["updatedAt"] = self._nieuwe_versie()
        antwoord = self._antwoord(project)
        if project.get("entities"):
            antwoord["updatedEntities"] = len(project["entities"])
        return _json(200, antwoord)

    def _toets(self, project: dict, gebied: dict | None, data: dict) -> Response | None:
        """`expectedUpdatedAt` en `confirmedLoss` zoals de dienst ze toetst (`project-patch.dto.ts:34-48`,
        `assertStandHolds` en `assertLossConfirmed` in `catalog-projects.service.ts`): `null`, een tijdstip zonder zone
        of een lijst die geen lijst van namen is, is 400; een andere `updatedAt` 409 `PROJECT_CHANGED`; een entiteit
        die verliest en niet in de lijst staat 409 `AREA_LOSES_DATA` met alles wat verliest. Het proefantwoord doet
        niets met de velden."""
        ongeldig = _json(400, {"statusCode": 400, "message": ["ongeldig veld"], "error": "Bad Request"})
        if "expectedUpdatedAt" in data:
            verwacht = data["expectedUpdatedAt"]
            if not isinstance(verwacht, str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT[\d:.]+(Z|[+-]\d\d:\d\d)", verwacht):
                return ongeldig
            if verwacht != self._antwoord(project)["updatedAt"]:
                tekst = "Dit project is intussen gewijzigd. Er is niets opgeslagen. Laad het project opnieuw en probeer het dan nog eens."  # noqa: E501
                return _json(409, {"code": "PROJECT_CHANGED", "message": tekst})
        if "confirmedLoss" in data:
            bevestigd = data["confirmedLoss"]
            if not isinstance(bevestigd, list) or not all(isinstance(naam, str) for naam in bevestigd):
                return ongeldig
            if gebied is not None:
                verliest = [e["entity"] for e in self._effect(project, gebied)["entities"] if e["loses"]]
                if set(verliest) - set(bevestigd):
                    tekst = (
                        f"Door dit gebied kan data verdwijnen van: {', '.join(verliest)}. Er is niets opgeslagen. "
                        "Bevestig het verlies om het gebied op te slaan."
                    )
                    return _json(409, {"code": "AREA_LOSES_DATA", "entities": verliest, "message": tekst})
        return None

    # -- browser ----------------------------------------------------------------------------------------------

    def __call__(self, url: str) -> None:
        """Speelt de browser na `open_browser`: in een eigen draad, zoals QDesktopServices niet blokkeert."""
        self.browser_urls.append(url)
        threading.Thread(target=self._browser, args=(url,), daemon=True).start()

    def _browser(self, url: str) -> None:
        if self.browser_vertraging_s:
            time.sleep(self.browser_vertraging_s)
        if self.tijdens_browser is not None:
            haak, self.tijdens_browser = self.tijdens_browser, None
            haak(url)
        q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        client = self.clients.get(q["client_id"])
        terug = q["redirect_uri"]
        if client is None or client["redirect"] != terug:
            return  # better-auth toont dan een foutpagina bij zichzelf; de plugin hoort niets
        gevraagd = q.get("scope", "").split()
        if not set(gevraagd) <= client["scopes"]:
            self._terug(terug, {"error": "invalid_scope", "state": q["state"], "iss": AS})
            return
        if self.keuze == "niets":
            return
        if self.keuze == "weigeren":
            self._terug(terug, {"error": "access_denied", "state": q["state"], "iss": AS})
            return
        toegestaan = gevraagd if self.keuze == "toestaan" else [s for s in gevraagd if s in self.keuze]
        code = f"code-{next(self._teller)}"
        self.codes[code] = {
            "client_id": q["client_id"],
            "redirect": terug,
            "scopes": toegestaan,
            "challenge": q["code_challenge"],
            "org": self.org,
            "user": self.gebruiker,
        }
        self._terug(terug, {"code": code, "state": q["state"], "iss": AS})

    @staticmethod
    def _terug(redirect: str, params: dict) -> None:
        try:
            urllib.request.urlopen(f"{redirect}?{urlencode(params)}", timeout=5).read()  # noqa: S310 - 127.0.0.1
        except OSError:
            pass  # de plugin luistert niet meer (afgebroken): zoals een browser die "kan niet verbinden" toont
