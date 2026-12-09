"""Obviously fake package-fixed values for the launch tests of a test build.

A test build proves how package-fixed values travel through every launch without the
publisher's configuration, which only a release build holds. The generator binds these
values into a contract written beneath the build tree for those tests alone; no package
embeds that contract, and the client named here opens no Google account.
"""

from __future__ import annotations

import json

from cadrumo.core.config_google_client import decode_desktop_client

from ..google_oauth import GOOGLE_OAUTH_ENV
from .environment_declaration_primitives import fail

SYNTHETIC_CLIENT_ID = "cadrumo-synthetic-test-build-not-a-google-client"
"""The client id every synthetic contract carries, so a stray copy is recognisable at a glance."""


def synthetic_build_setting(setting: str) -> str:
    """Return the fake value a test contract binds for the declared build ``setting``."""
    if setting != GOOGLE_OAUTH_ENV:
        raise fail("package_fixed names an unknown build setting")
    document = json.dumps(
        {
            "installed": {
                "client_id": SYNTHETIC_CLIENT_ID,
                "client_secret": "synthetic-test-build-secret",
                "project_id": "cadrumo-synthetic-test-build",
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
                "auth_provider_x509_cert_url": "https://www.googleapis.com/oauth2/v1/certs",
                "redirect_uris": ["http://localhost"],
            }
        },
        sort_keys=True,
    )
    # The launch tests carry the value the way a package carries the real one, so it must
    # have the shape a publisher's Desktop client download has.
    if decode_desktop_client(document) is None:
        raise fail("the synthetic Google Desktop client no longer has a Desktop client's shape")
    return document
