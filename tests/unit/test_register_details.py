# SPDX-License-Identifier: GPL-2.0-or-later
import pytest

from motomo.api.links import aanklikbare_link
from motomo.api.records import Contact, Record, Verwant
from motomo.core.register_details import ZACHT, als_html, licentie_tekst, regels


def record(**kw):
    basis = dict(
        id="pand",
        title="Pand",
        description="",
        keywords=(),
        update_frequency=None,
        web_url=None,
        related_ids=(),
        bbox=None,
    )
    return Record(**{**basis, **kw})


@pytest.mark.parametrize(
    ("code", "rechten", "tekst"),
    [
        ("CC0-1.0", None, "Creative Commons Zero, publiek domein (CC0-1.0)"),
        ("CC-BY-4.0", None, "Creative Commons Naamsvermelding 4.0 (CC-BY-4.0)"),
        ("cc-by-4.0", None, "Creative Commons Naamsvermelding 4.0 (CC-BY-4.0)"),
        ("ODbL-1.0", None, "Open Database License 1.0 (ODbL-1.0)"),
        ("MIT", None, "MIT"),  # een onbekende code blijft staan zoals hij is
        ("other", "Eigen voorwaarden", "Eigen voorwaarden"),
        ("other", None, None),  # alleen "anders" zegt niets
        (None, "Eigen voorwaarden", "Eigen voorwaarden"),
        (None, None, None),
    ],
)
def test_licentie_leesbaar_met_de_code_erbij(code, rechten, tekst):
    assert licentie_tekst(code, rechten) == tekst


def test_alle_velden_in_vaste_volgorde():
    r = record(
        description="Over panden.",
        license="CC-BY-4.0",
        rights="Bron: Kadaster",
        contacts=(Contact("Kadaster", ("custodian", "owner")), Contact("PDOK", ("distributor",))),
        themes=("Gebouwen", "Adressen"),
        update_frequency="P1M",
        actuality="kwartaal",
        history="voorkomens",
        history_since="2020-03-01",
        coverage="zes provincies",
        related=(Verwant("bronnen", "bag", "BAG"),),
    )
    assert regels(r) == [
        ("", "Over panden."),
        ("Licentie", "Creative Commons Naamsvermelding 4.0 (CC-BY-4.0)"),
        ("Rechten", "Bron: Kadaster"),
        ("Bronhouder", "Kadaster"),
        ("Eigenaar", "Kadaster"),
        ("Verstrekker", "PDOK"),
        ("Thema's", "Gebouwen, Adressen"),
        ("Verversing bij de bron", "maandelijks"),
        ("Actualiteit bij motomo", "per kwartaal"),
        ("Historie", "voorkomens sinds 1 maart 2020"),
        ("Dekking", "zes provincies"),
    ]


def test_een_leeg_record_heeft_geen_regels():
    assert regels(record()) == []


def test_rechten_bij_other_staan_alleen_als_licentie():
    assert regels(record(license="other", rights="Eigen voorwaarden")) == [("Licentie", "Eigen voorwaarden")]


@pytest.mark.parametrize(
    ("historie", "sinds", "tekst"),
    [
        ("voorkomens", "2020", "voorkomens sinds 2020"),
        ("tijdreeks", "2021-13-01", "tijdreeks sinds 2021-13-01"),
        ("geen", "2020", "geen"),
        ("tijdreeks", None, "tijdreeks"),
        (None, "2020", "sinds 2020"),
    ],
)
def test_historie_in_woorden(historie, sinds, tekst):
    assert dict(regels(record(history=historie, history_since=sinds)))["Historie"] == tekst


def test_meerdere_organisaties_in_een_rol_en_onbekende_rollen():
    r = record(contacts=(Contact("A", ("custodian",)), Contact("B", ("custodian", "iets")), Contact("C", ())))
    assert regels(r) == [("Bronhouder", "A, B")]


def test_html_uit_de_dienst_wordt_geescaped():
    assert als_html('<b>vet</b> & "x"') == "&lt;b&gt;vet&lt;/b&gt; &amp; &quot;x&quot;"


def test_regeleinden_blijven_staan():
    assert als_html("een\ntwee") == "een<br>twee"


def test_https_en_e_mail_worden_aanklikbaar_andere_schema_s_niet():
    html = als_html("Zie https://voorbeeld.example/a?b=1&c=2. Of mail info@voorbeeld.example, niet http://los.example.")
    assert '<a href="https://voorbeeld.example/a?b=1&amp;c=2">https://voorbeeld.example/a?b=1&amp;c=2</a>.' in html
    assert '<a href="mailto:info@voorbeeld.example">info@voorbeeld.example</a>,' in html
    # Het http-adres blijft leesbaar als tekst, maar wordt geen link.
    assert html.endswith("niet http://los.example.")
    assert 'href="http:' not in html


@pytest.mark.parametrize(
    "tekst",
    [
        "javascript:alert(1)",
        "file:///etc/passwd",
        'https://x.example/"onmouseover="alert(1)',
        "data:text/html,<script>alert(1)</script>",
    ],
)
def test_geen_ander_schema_en_geen_ontsnapping_uit_het_attribuut(tekst):
    html = als_html(tekst)
    assert "<script" not in html and 'href="javascript' not in html and 'href="file' not in html
    assert '"onmouseover' not in html


def test_lange_woorden_krijgen_breekpunten():
    lang = "a" * 70
    assert als_html(lang).replace(ZACHT, "") == lang
    assert ZACHT in als_html(lang)
    assert ZACHT not in als_html("kort woord")


@pytest.mark.parametrize(
    ("url", "ja"),
    [
        ("https://motomo.example/data/x", True),
        ("mailto:info@motomo.example", True),
        ("https://", False),
        ("http://motomo.example", False),
        ("http://localhost:3000", False),  # in de tekst van de dienst ook lokaal niet
        ("mailto:", False),
        ("mailto:a@b.example?subject=x", False),
        ("mailto:a@b.example,c@d.example", False),
        ("javascript:alert(1)", False),
        ("ftp://motomo.example", False),
    ],
)
def test_aanklikbare_link_alleen_https_en_mailto(url, ja):
    assert aanklikbare_link(url) is ja


# --- herstelronde 1 ---


@pytest.mark.parametrize("tekst", ["a" * 200_000, "a." * 100_000, "a-" * 100_000 + "@", ("x" * 50 + " ") * 4_000])
def test_lange_tekst_zonder_adres_is_snel(tekst):
    import time

    begin = time.perf_counter()
    als_html(tekst)
    assert time.perf_counter() - begin < 0.5


def test_tekst_wordt_per_veld_afgekapt():
    uit = als_html("woord " * 5_000)
    assert uit.endswith("…")
    assert len(uit.replace(ZACHT, "")) <= 10_001


def test_duizenden_contacten_geven_snel_regels():
    import time

    r = record(contacts=tuple(Contact(f"Organisatie {i}", ("custodian",)) for i in range(5_000)))
    begin = time.perf_counter()
    for _label, waarde in regels(r):
        als_html(waarde)
    assert time.perf_counter() - begin < 0.5


def test_percent_in_het_lokale_deel_is_geen_adres():
    assert "mailto:" not in als_html("a%b@x.example")
    assert aanklikbare_link("mailto:a%b@x.example") is False


@pytest.mark.parametrize(
    "url",
    [
        "https://motomo.nl@evil.example",
        "https://gebruiker:wachtwoord@motomo.example/x",
        "https://motomo.example/‮exe.txt",
        "https://moto​mo.example",
        "mailto:a‍@b.example",
    ],
)
def test_geen_gebruiker_wachtwoord_of_onzichtbare_tekens(url):
    assert aanklikbare_link(url) is False


def test_haakje_in_een_link_blijft_heel():
    assert 'href="https://x.example/wiki/Foo_(bar)"' in als_html("Zie https://x.example/wiki/Foo_(bar).")
    assert 'href="https://x.example/a"' in als_html("(zie https://x.example/a)")


# --- herstelronde 2 ---


def test_een_doorgesneden_link_aan_het_eind_wordt_niet_gelinkt():
    from motomo.core.register_details import MAX_TEKST

    url = "https://x.example/" + "abc" * 10
    tekst = "x " * ((MAX_TEKST - 10) // 2) + url  # de afkapping valt midden in de url
    uit = als_html(tekst)
    assert "<a " not in uit
    assert uit.endswith("…")


def test_een_doorgesneden_e_mailadres_aan_het_eind_wordt_geen_mailto():
    from motomo.core.register_details import MAX_TEKST

    tekst = "x" * (MAX_TEKST - 6) + " a@b.com"  # afgekapt tot "a@b.co"
    uit = als_html(tekst)
    assert "mailto:" not in uit


def test_een_link_die_heel_binnen_de_grens_valt_blijft_een_link():
    from motomo.core.register_details import MAX_TEKST

    tekst = "Zie https://x.example/a " + "y" * MAX_TEKST
    assert '<a href="https://x.example/a">' in als_html(tekst)
