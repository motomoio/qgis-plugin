# SPDX-License-Identifier: GPL-2.0-or-later
"""PKCE (RFC 7636), methode S256. Importeert bewust niets uit qgis."""

from __future__ import annotations

import base64
import hashlib
import secrets


def new_pkce() -> tuple[str, str]:
    """Geeft (verifier, challenge). De verifier is 86 tekens uit het alfabet van RFC 7636."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge
