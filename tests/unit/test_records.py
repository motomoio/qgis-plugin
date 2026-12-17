# SPDX-License-Identifier: GPL-2.0-or-later
import pytest
from fakes import FakeTokens, FakeTransport, json_response

from motomo import config
from motomo.api.client import ApiClient
from motomo.api.errors import ApiError
from motomo.api.records import Contact, Record, RecordPage, Verwant, search

LANDELIJK = {
    "type": "Polygon",
    "coordinates": [[[3.2, 50.75], [7.22, 50.75], [7.22, 53.7], [3.2, 53.7], [3.2, 50.75]]],
}
BASIS = f"{config.API_URL}/records/collections"


def feature(id, titel, *, geometry=LANDELIJK, links=(), **eigenschappen):
    return {
        "id": id,
        "type": "Feature",
        "geometry": geometry,
        "properties": {"type": "dataset", "title": titel, "description": f"Over {titel}", **eigenschappen},
        "links": [
            {"rel": "self", "href": f"{BASIS}/entiteiten/items/{id}"},
            {"rel": "alternate", "type": "text/html", "href": f"https://motomo.nl/data/{id}"},
            *links,
        ],
    }


def antwoord(features, matched, volgende=None):
    links = [{"rel": "self", "href": f"{BASIS}/entiteiten/items?limit=50&offset=0"}]
    if volgende is not None:
        links.append({"rel": "next", "href": f"{BASIS}/entiteiten/items?limit=50&offset={volgende}"})
    return json_response(
        200, {"type": "FeatureCollection", "features": features, "numberMatched": matched, "links": links}
    )


def client(*antwoorden, token="t"):
    transport = FakeTransport(*antwoorden)
    return ApiClient(transport, FakeTokens(token)), transport


def test_twee_records_met_matched_en_volgende_pagina():
    c, _ = client(
        antwoord(
            [
                feature(
                    "pand",
                    "Pand",
                    keywords=["gebouw", "bag"],
                    updateFrequency="P1M",
                    links=[
                        {"rel": "related", "href": f"{BASIS}/bronnen/items/bag"},
                        {"rel": "related", "href": f"{BASIS}/bronnen/items/bgt"},
                    ],
                ),
                feature("pand_actueel", "Panden actueel"),
            ],
            matched=133,
            volgende=50,
        )
    )
    pagina = search(c, "entiteiten")
    assert isinstance(pagina, RecordPage)
    assert (pagina.matched, pagina.next_offset) == (133, 50)
    eerste, tweede = pagina.items
    assert eerste == Record(
        id="pand",
        title="Pand",
        description="Over Pand",
        keywords=("gebouw", "bag"),
        update_frequency="P1M",
        web_url="https://motomo.nl/data/pand",
        related_ids=("bag", "bgt"),
        bbox=(3.2, 50.75, 7.22, 53.7),
        related=(Verwant("bronnen", "bag", "bag"), Verwant("bronnen", "bgt", "bgt")),
    )
    assert tweede.keywords == () and tweede.update_frequency is None and tweede.related_ids == ()


def test_laatste_pagina_heeft_geen_next_offset():
    c, _ = client(antwoord([feature("a", "A")], matched=1))
    assert search(c, "bronnen").next_offset is None


def test_next_offset_komt_uit_de_link():
    c, _ = client(antwoord([feature("a", "A")], matched=500, volgende=120))
    assert search(c, "entiteiten", offset=100, limit=20).next_offset == 120


def test_feature_zonder_geometry_heeft_geen_bbox():
    c, _ = client(antwoord([feature("a", "A", geometry=None)], matched=1))
    assert search(c, "entiteiten").items[0].bbox is None


def test_bbox_van_een_multipolygon():
    meer = {
        "type": "MultiPolygon",
        "coordinates": [
            [[[4.0, 52.0], [4.5, 52.0], [4.0, 52.4], [4.0, 52.0]]],
            [[[5.0, 51.0], [5.1, 51.0], [5.0, 51.1], [5.0, 51.0]]],
        ],
    }
    c, _ = client(antwoord([feature("a", "A", geometry=meer)], matched=1))
    assert search(c, "entiteiten").items[0].bbox == (4.0, 51.0, 5.1, 52.4)


def test_titel_valt_terug_op_id():
    kaal = {"id": "x", "type": "Feature", "geometry": None, "properties": {}, "links": []}
    c, _ = client(antwoord([kaal], matched=1))
    record = search(c, "entiteiten").items[0]
    assert (record.title, record.description, record.web_url) == ("x", "", None)


def test_query_string_met_precies_deze_bbox_en_parameters():
    c, transport = client(antwoord([], matched=0))
    search(c, "entiteiten", q="pand", bbox=(4.1, 52.0, 4.2, 52.1), offset=50, limit=25)
    assert transport.calls[0].method == "GET"
    assert transport.calls[0].url == f"{BASIS}/entiteiten/items?limit=25&offset=50&q=pand&bbox=4.1,52.0,4.2,52.1"


def test_zoektekst_wordt_gecodeerd_en_een_komma_blijft_staan():
    c, transport = client(antwoord([], matched=0))
    search(c, "bronnen", q="luchtkwaliteit meetpunt,pand & co")
    assert "q=luchtkwaliteit%20meetpunt,pand%20%26%20co" in transport.calls[0].url
    assert "bbox" not in transport.calls[0].url


def test_lege_zoektekst_wordt_niet_meegestuurd():
    c, transport = client(antwoord([], matched=0))
    search(c, "bronnen", q="   ")
    assert "q=" not in transport.calls[0].url


def test_met_sessie_gaat_het_token_mee():
    c, transport = client(antwoord([], matched=0), token="geheim")
    search(c, "entiteiten")
    assert transport.calls[0].headers["Authorization"] == "Bearer geheim"


def test_zonder_sessie_geen_authorization_header():
    c, transport = client(antwoord([], matched=0), token=None)
    search(c, "entiteiten")
    assert len(transport.calls) == 1
    assert "Authorization" not in transport.calls[0].headers


def test_verlopen_sessie_valt_terug_op_het_openbare_deel():
    # Token wordt geweigerd, verversen mislukt: dan zonder token opnieuw, geen fout.
    c, transport = client(json_response(401, {"statusCode": 401, "message": "x"}), antwoord([], matched=0))
    c._tokens.na_verversen = None
    assert search(c, "entiteiten").matched == 0
    assert "Authorization" in transport.calls[0].headers
    assert "Authorization" not in transport.calls[1].headers


def test_api_fout_blijft_een_api_fout():
    c, _ = client(json_response(503, {"statusCode": 503, "message": "Even geduld."}))
    with pytest.raises(ApiError) as fout:
        search(c, "entiteiten")
    assert fout.value.status == 503


def test_antwoord_zonder_featurelijst_is_een_onverwacht_antwoord():
    c, _ = client(json_response(200, {"hallo": 1}))
    with pytest.raises(ApiError) as fout:
        search(c, "entiteiten")
    assert "onverwacht" in fout.value.message


@pytest.mark.parametrize(
    ("href", "verwacht"),
    [
        ("https://motomo.nl/data/x", "https://motomo.nl/data/x"),
        ("http://motomo.nl/data/x", None),
        ("javascript:alert(1)", None),
        ("file:///etc/passwd", None),
        ("http://localhost:3000/data/x", "http://localhost:3000/data/x"),
    ],
)
def test_alleen_een_https_link_naar_de_website_wordt_getoond(href, verwacht):
    kaal = {
        "id": "x",
        "type": "Feature",
        "geometry": None,
        "properties": {},
        "links": [{"rel": "alternate", "type": "text/html", "href": href}],
    }
    c, _ = client(antwoord([kaal], matched=1))
    assert search(c, "entiteiten").items[0].web_url == verwacht


# --- metadata uit het zoekantwoord (records-json.ts, recordProperties en recordLinks in motomoio/core) ---

VOLLEDIG = {
    "license": "CC-BY-4.0",
    "rights": "Bron: Kadaster",
    "contacts": [
        {"organization": "Kadaster", "roles": ["custodian", "owner"]},
        {"organization": "PDOK", "roles": ["distributor"]},
    ],
    "themes": [
        {
            "scheme": "https://motomo.example/data",
            "concepts": [{"id": "gebouwen", "title": "Gebouwen"}, {"id": "adressen"}],
        }
    ],
    "updateFrequency": "P1D",
    "actuality": "wekelijks",
    "history": "voorkomens",
    "historySince": "2020-03-01",
    "coverage": "zes provincies",
}


def een_record(eigenschappen=None, links=(), **kw):
    kaal = {
        "id": "pand",
        "type": "Feature",
        "geometry": None,
        "properties": {"title": "Pand", **(eigenschappen or {})},
        "links": list(links),
        **kw,
    }
    c, _ = client(antwoord([kaal], matched=1))
    return search(c, "entiteiten").items[0]


def test_metadata_wordt_gelezen():
    record = een_record(
        VOLLEDIG,
        links=[
            {"rel": "related", "href": "https://api.example/records/collections/bronnen/items/bag", "title": "BAG"},
            {"rel": "related", "href": "https://api.example/records/collections/bronnen/items/brk%20x", "title": ""},
        ],
    )
    assert record.license == "CC-BY-4.0"
    assert record.rights == "Bron: Kadaster"
    assert record.contacts == (
        Contact("Kadaster", ("custodian", "owner")),
        Contact("PDOK", ("distributor",)),
    )
    assert record.themes == ("Gebouwen", "adressen")  # zonder titel het id
    assert (record.actuality, record.history, record.history_since, record.coverage) == (
        "wekelijks",
        "voorkomens",
        "2020-03-01",
        "zes provincies",
    )
    assert record.related == (
        Verwant("bronnen", "bag", "BAG"),
        Verwant("bronnen", "brk x", "brk x"),  # gecodeerd id terug, zonder titel het id
    )
    assert record.related_ids == ("bag", "brk x")


def test_zonder_metadata_blijven_de_velden_leeg():
    record = een_record()
    assert record.license is None and record.rights is None
    assert record.contacts == () and record.themes == () and record.related == ()
    assert record.actuality is None and record.history is None
    assert record.history_since is None and record.coverage is None


@pytest.mark.parametrize(
    "eigenschappen",
    [
        {"license": 5, "rights": ["x"], "actuality": {}, "history": 1, "historySince": 2020, "coverage": None},
        {"license": "", "rights": "  ", "actuality": "", "history": "", "historySince": "", "coverage": ""},
        {"contacts": "Kadaster", "themes": {"concepts": []}},
        {"contacts": [None, 5, {"organization": 3}, {"organization": " "}, {"roles": ["owner"]}], "themes": [None, 4]},
        {"themes": [{"concepts": "x"}, {"concepts": [None, {"id": 5}, {"title": ""}]}]},
    ],
)
def test_metadata_van_verkeerde_vorm_wordt_weggelaten(eigenschappen):
    record = een_record(eigenschappen)
    assert record.title == "Pand"
    assert record.license is None and record.rights is None
    assert record.contacts == () and record.themes == ()
    assert record.actuality is None and record.history is None
    assert record.history_since is None and record.coverage is None


def test_contact_met_rollen_van_verkeerde_vorm_houdt_de_organisatie():
    record = een_record(
        {"contacts": [{"organization": "Kadaster", "roles": "owner"}, {"organization": "X", "roles": [1]}]}
    )
    assert record.contacts == (Contact("Kadaster", ()), Contact("X", ()))


def test_verwant_met_een_onbekende_verzameling_houdt_alleen_titel_en_id():
    record = een_record(
        links=[
            {"rel": "related", "href": "https://api.example/elders/bag", "title": "BAG"},
            {"rel": "related", "href": 5},
            {"rel": "related", "title": "zonder href"},
            "geen link",
        ]
    )
    assert record.related == (Verwant(None, "bag", "BAG"),)


def test_zoeken_op_ids():
    c, transport = client(antwoord([], matched=0))
    search(c, "bronnen", ids=("bag", "brk x"))
    assert transport.calls[0].url == f"{BASIS}/bronnen/items?limit=50&offset=0&ids=bag,brk%20x"


def test_een_kapotte_verwante_href_slaat_alleen_dat_item_over():
    record = een_record(
        links=[
            {"rel": "related", "href": "http://[", "title": "Kapot"},
            {"rel": "related", "href": "https://api.example/records/collections/bronnen/items/bag", "title": "BAG"},
        ]
    )
    assert record.related == (Verwant("bronnen", "bag", "BAG"),)
