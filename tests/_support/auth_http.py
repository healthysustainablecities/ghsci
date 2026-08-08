"""HTTP-level auth helpers, mirroring ``workflow_http.py``'s shape.

Each helper drives the real routes over a ``TestClient`` (cookies ride the
client's jar automatically), so tests compose flows without repeating the
§9.4 request shapes.
"""

from __future__ import annotations

import time
from typing import Any

import pyotp
from fastapi.testclient import TestClient

DEFAULT_PASSWORD = "a-long-enough-passphrase-42"


def accept_invite(
    client: TestClient, raw_token: str, *, password: str = DEFAULT_PASSWORD
) -> dict[str, Any]:
    response = client.post(
        "/api/v1/auth/invites/accept",
        json={"token": raw_token, "password": password},
    )
    assert response.status_code == 200, response.text
    payload: dict[str, Any] = response.json()
    return payload


def enroll_and_verify_totp(client: TestClient) -> tuple[str, list[str]]:
    """Complete the §4.9 challenge on a pending_mfa session. Returns the
    otpauth secret (for later logins) and the recovery codes."""

    response = client.post("/api/v1/auth/totp/enroll", json={})
    assert response.status_code == 200, response.text
    body = response.json()
    secret = pyotp.parse_uri(body["provisioning_uri"]).secret
    assert secret is not None
    verify = client.post(
        "/api/v1/auth/totp/verify", json={"code": pyotp.TOTP(secret).now()}
    )
    assert verify.status_code == 200, verify.text
    return secret, list(body["recovery_codes"])


def login(
    client: TestClient,
    email: str,
    password: str = DEFAULT_PASSWORD,
    *,
    totp_secret: str | None = None,
    recovery_code: str | None = None,
) -> dict[str, Any]:
    """Password step + the §4.9 challenge for admins.

    Tests run inside one 30 s TOTP window, and the transactional time-step
    claim (anti-replay) means a code can be used ONCE — so the TOTP path
    verifies with the **next** step's code (+1 is inside the ±1 skew window
    and is always unclaimed after an enrollment at the current step). A test
    that logs in twice in one window passes ``recovery_code`` for one of
    them instead.
    """

    response = client.post(
        "/api/v1/auth/login", json={"email": email, "password": password}
    )
    assert response.status_code == 200, response.text
    payload: dict[str, Any] = response.json()
    if payload["mfa_required"]:
        if recovery_code is not None:
            verify = client.post(
                "/api/v1/auth/totp/verify", json={"recovery_code": recovery_code}
            )
        else:
            assert totp_secret is not None, "admin login needs totp_secret"
            next_step_code = pyotp.TOTP(totp_secret).at(time.time() + 30)
            verify = client.post(
                "/api/v1/auth/totp/verify", json={"code": next_step_code}
            )
        assert verify.status_code == 200, verify.text
        payload = verify.json()
    return payload


def logout(client: TestClient) -> None:
    response = client.post("/api/v1/auth/logout")
    assert response.status_code == 204, response.text
