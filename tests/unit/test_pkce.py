# SPDX-License-Identifier: GPL-2.0-or-later
import base64
import hashlib
import re

from motomo.auth.pkce import new_pkce


def test_challenge_is_base64url_van_sha256_zonder_padding():
    verifier, challenge = new_pkce()
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    assert challenge == base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    assert "=" not in challenge


def test_verifier_heeft_toegestane_lengte_en_alfabet():
    for _ in range(20):
        verifier, _ = new_pkce()
        assert 43 <= len(verifier) <= 128
        assert re.fullmatch(r"[A-Za-z0-9\-._~]+", verifier)


def test_elke_aanroep_geeft_een_nieuwe_verifier():
    assert new_pkce()[0] != new_pkce()[0]
