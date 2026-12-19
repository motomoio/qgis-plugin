# SPDX-License-Identifier: GPL-2.0-or-later
import socket
import threading
import time
import urllib.error
import urllib.request

import pytest

from motomo.auth.loopback import LoginCancelled, LoginTimedOut, LoopbackServer


def get(url: str) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url, timeout=5) as antwoord:
            return antwoord.status, antwoord.read().decode("utf-8")
    except urllib.error.HTTPError as fout:
        return fout.code, fout.read().decode("utf-8")


def poort_is_vrij(poort: int) -> bool:
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", poort))
        except OSError:
            return False
        return True


def in_thread(functie):
    resultaat: dict = {}

    def run():
        try:
            resultaat["waarde"] = functie()
        except BaseException as fout:  # noqa: BLE001 - de test onderzoekt precies wat er opkwam
            resultaat["fout"] = fout

    draad = threading.Thread(target=run)
    draad.start()
    return draad, resultaat


def test_redirect_uri_wijst_naar_de_gekozen_poort():
    server = LoopbackServer()
    try:
        assert server.port > 0
        assert server.redirect_uri == f"http://127.0.0.1:{server.port}/callback"
    finally:
        server.close()


def test_code_komt_terug_en_de_pagina_zegt_dat_het_tabblad_dicht_mag():
    server = LoopbackServer()
    poort = server.port
    server.expect("s")
    draad, uitkomst = in_thread(lambda: server.wait("s", timeout_s=5))
    status, pagina = get(f"{server.redirect_uri}?code=abc&state=s")
    draad.join(5)
    assert uitkomst["waarde"] == "abc"
    assert status == 200
    assert "Je kunt dit tabblad sluiten." in pagina
    assert "abc" not in pagina
    assert poort_is_vrij(poort)


def test_verkeerde_state_wordt_genegeerd_en_wait_blijft_wachten():
    server = LoopbackServer()
    server.expect("s")
    draad, uitkomst = in_thread(lambda: server.wait("s", timeout_s=5))
    status, pagina = get(f"{server.redirect_uri}?code=gestolen&state=fout")
    assert status == 400
    assert "gestolen" not in pagina
    time.sleep(0.3)
    assert draad.is_alive()
    get(f"{server.redirect_uri}?code=goed&state=s")
    draad.join(5)
    assert uitkomst["waarde"] == "goed"


def test_ander_pad_is_404():
    server = LoopbackServer()
    server.expect("s")
    draad, uitkomst = in_thread(lambda: server.wait("s", timeout_s=5))
    try:
        assert get(f"http://127.0.0.1:{server.port}/elders?code=abc&state=s")[0] == 404
    finally:
        get(f"{server.redirect_uri}?code=abc&state=s")
        draad.join(5)


def test_error_geeft_logincancelled_en_geeft_de_poort_vrij():
    server = LoopbackServer()
    poort = server.port
    server.expect("s")
    draad, uitkomst = in_thread(lambda: server.wait("s", timeout_s=5))
    get(f"{server.redirect_uri}?error=access_denied&state=s")
    draad.join(5)
    assert isinstance(uitkomst["fout"], LoginCancelled)
    assert poort_is_vrij(poort)


def test_zonder_verzoek_volgt_een_time_out_en_is_de_poort_vrij():
    server = LoopbackServer()
    poort = server.port
    with pytest.raises(LoginTimedOut):
        server.wait("s", timeout_s=1)
    assert poort_is_vrij(poort)


def test_cancelled_stopt_binnen_een_seconde():
    server = LoopbackServer()
    poort = server.port
    begin = time.monotonic()
    with pytest.raises(LoginCancelled):
        server.wait("s", timeout_s=30, cancelled=lambda: time.monotonic() - begin > 0.2)
    assert time.monotonic() - begin < 1.0
    assert poort_is_vrij(poort)


def test_een_bezette_poort_geeft_oserror():
    eerste = LoopbackServer()
    try:
        with pytest.raises(OSError):
            LoopbackServer(eerste.port)
    finally:
        eerste.close()


def test_luistert_alleen_op_loopback():
    server = LoopbackServer()
    try:
        assert server.address == "127.0.0.1"
    finally:
        server.close()


def test_een_callback_voor_wait_met_expect_wordt_ook_gehonoreerd():
    server = LoopbackServer()
    server.expect("s")
    get(f"{server.redirect_uri}?code=vroeg&state=s")
    assert server.wait("s", timeout_s=2) == "vroeg"


def test_poort_waar_een_ander_proces_op_alle_adressen_luistert_is_bezet():
    vreemd = socket.socket()
    vreemd.bind(("0.0.0.0", 0))
    vreemd.listen()
    try:
        with pytest.raises(OSError):
            LoopbackServer(vreemd.getsockname()[1])
    finally:
        vreemd.close()


def test_een_net_vrijgegeven_eigen_poort_is_niet_bezet():
    eerste = LoopbackServer()
    poort = eerste.port
    server_draad, _ = in_thread(lambda: eerste.wait("s", timeout_s=5))
    eerste.expect("s")
    get(f"{eerste.redirect_uri}?code=x&state=s")
    server_draad.join(5)
    tweede = LoopbackServer(poort)
    tweede.close()


@pytest.mark.parametrize(
    ("waarde", "verwacht"),
    [("invalid_scope", "invalid_scope"), ("access_denied", "access_denied"), ("<script>", None), ("a" * 65, None)],
)
def test_error_geeft_alleen_een_gewone_foutcode_door(waarde, verwacht):
    from urllib.parse import quote

    server = LoopbackServer()
    server.expect("s")
    draad, uitkomst = in_thread(lambda: server.wait("s", timeout_s=5))
    get(f"{server.redirect_uri}?error={quote(waarde)}&state=s")
    draad.join(5)
    assert isinstance(uitkomst["fout"], LoginCancelled)
    assert uitkomst["fout"].fout == verwacht


def test_annuleren_in_qgis_heeft_geen_foutcode():
    server = LoopbackServer()
    with pytest.raises(LoginCancelled) as fout:
        server.wait("s", timeout_s=5, cancelled=lambda: True)
    assert fout.value.fout is None


@pytest.mark.parametrize("staart", ["?error=invalid_scope", "?error=invalid_scope&state=verkeerd"])
def test_error_zonder_kloppende_state_wordt_genegeerd(staart):
    # Elke webpagina kan de loopback laten laden; alleen de dienst kent de state.
    server = LoopbackServer()
    server.expect("s")
    draad, uitkomst = in_thread(lambda: server.wait("s", timeout_s=1))
    status, _ = get(f"{server.redirect_uri}{staart}")
    assert status == 400
    draad.join(5)
    assert isinstance(uitkomst["fout"], LoginTimedOut)
