from typing import Any, Optional

from fastapi.testclient import TestClient
import pytest

from app.core.config import settings
from app.services import google_oauth_service


def test_security_headers_and_health(client: TestClient) -> None:
    res = client.get("/api/health")
    assert res.status_code == 200
    assert res.json() == {"status": "ok"}
    assert res.headers["X-Content-Type-Options"] == "nosniff"
    assert res.headers["X-Frame-Options"] == "DENY"


def test_register_login_refresh_and_theft_detection(client: TestClient) -> None:
    reg = client.post(
        "/api/auth/register",
        json={
            "email": "Maikol@Example.com",
            "password": "Password123",
            "full_name": "Maikol",
            "store_name": "Tienda Vinted Maikol",
        },
    )
    assert reg.status_code == 201
    data = reg.json()
    assert data["user"]["email"] == "maikol@example.com"
    assert data["permissions"]["is_owner"] is True

    access = data["tokens"]["access_token"]
    old_refresh = data["tokens"]["refresh_token"]

    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {access}"})
    assert me.status_code == 200
    assert me.json()["active_tenant"]["slug"] == "tienda-vinted-maikol"

    # Rotación normal de refresh token
    ref = client.post("/api/auth/refresh", json={"refresh_token": old_refresh})
    assert ref.status_code == 200
    new_refresh = ref.json()["tokens"]["refresh_token"]
    assert new_refresh != old_refresh

    # Intento de reuso del refresh token viejo (detección de robo) -> revoca TODAS las sesiones
    stolen = client.post("/api/auth/refresh", json={"refresh_token": old_refresh})
    assert stolen.status_code == 401

    after_theft = client.post("/api/auth/refresh", json={"refresh_token": new_refresh})
    assert after_theft.status_code == 401


def test_brute_force_account_lockout(client: TestClient) -> None:
    client.post(
        "/api/auth/register",
        json={
            "email": "lock@example.com",
            "password": "Password123",
            "full_name": "Usuario",
            "store_name": "Tienda Lock",
        },
    )

    for _ in range(5):
        bad = client.post(
            "/api/auth/login",
            json={"email": "lock@example.com", "password": "WrongPassword9"},
        )
        assert bad.status_code == 401

    # Incluso con la clave correcta, la cuenta queda bloqueada temporalmente (423)
    locked = client.post(
        "/api/auth/login",
        json={"email": "lock@example.com", "password": "Password123"},
    )
    assert locked.status_code == 423


def test_register_rate_limiting(client: TestClient) -> None:
    statuses = []
    for idx in range(6):
        res = client.post(
            "/api/auth/register",
            json={
                "email": f"u{idx}@example.com",
                "password": "Password123",
                "full_name": "Test",
                "store_name": f"Tienda {idx}",
            },
        )
        statuses.append(res.status_code)

    assert statuses[:5] == [201, 201, 201, 201, 201]
    assert statuses[5] == 429


def test_google_oauth_login_register_and_guest_onboarding(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected_cid = "123456789-sellfolder.apps.googleusercontent.com"
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", expected_cid)

    cfg = client.get("/api/auth/google/config")
    assert cfg.status_code == 200
    assert cfg.json() == {"enabled": True, "client_id": expected_cid}

    profiles_by_token = {
        "tok_ana_owner": {
            "aud": expected_cid,
            "email": "ana.google@gmail.com",
            "email_verified": True,
            "name": "Ana García",
            "sub": "google-sub-ana-001",
        },
        "tok_guest_luis": {
            "aud": expected_cid,
            "email": "luis.invitado@gmail.com",
            "email_verified": True,
            "name": "Luis Pérez",
            "sub": "google-sub-luis-002",
        },
        "tok_wrong_app": {
            "aud": "999999-other-app.apps.googleusercontent.com",
            "email": "ana.google@gmail.com",
            "email_verified": True,
            "name": "Ana García",
            "sub": "google-sub-ana-001",
        },
    }

    def fake_fetch_google_json(
        url: str,
        *,
        params: Optional[dict[str, str]] = None,
        headers: Optional[dict[str, str]] = None,
    ) -> tuple[int, dict[str, Any]]:
        if "tokeninfo" in url and params and "access_token" in params:
            tok = params["access_token"]
            entry = profiles_by_token.get(tok)
            if not entry:
                return 400, {"error": "invalid_token"}
            return 200, {"aud": entry["aud"], "azp": entry["aud"], "sub": entry["sub"]}
        if "userinfo" in url and headers:
            tok = headers.get("Authorization", "").replace("Bearer ", "")
            entry = profiles_by_token.get(tok)
            if not entry:
                return 401, {"error": "unauthorized"}
            return 200, entry
        return 400, {}

    monkeypatch.setattr(google_oauth_service, "_fetch_google_json", fake_fetch_google_json)

    # 1. Token de otra app es rechazado (anti-spoofing de audience)
    bad_aud = client.post("/api/auth/google", json={"access_token": "tok_wrong_app"})
    assert bad_aud.status_code == 401

    # 2. Usuario nuevo sin invitación -> pide primero el nombre de su espacio ('needs_workspace')
    step1 = client.post("/api/auth/google", json={"access_token": "tok_ana_owner"})
    assert step1.status_code == 200
    assert step1.json()["status"] == "needs_workspace"
    assert step1.json()["google_email"] == "ana.google@gmail.com"
    assert step1.json()["suggested_store_name"] == "Ana García"

    # 3. Confirma nombre de su espacio -> crea cuenta + espacio como Propietaria
    step2 = client.post(
        "/api/auth/google",
        json={"access_token": "tok_ana_owner", "store_name": "Espacio Fotos Ana"},
    )
    assert step2.status_code == 200
    assert step2.json()["status"] == "authenticated"
    ana_auth = step2.json()["auth"]
    assert ana_auth["active_tenant"]["name"] == "Espacio Fotos Ana"
    assert ana_auth["permissions"]["is_owner"] is True

    # 4. La próxima vez que Ana pulsa "Continuar con Google" -> entra directo en 1 clic
    relogin = client.post("/api/auth/google", json={"access_token": "tok_ana_owner"})
    assert relogin.status_code == 200
    assert relogin.json()["status"] == "authenticated"
    assert relogin.json()["auth"]["active_tenant"]["name"] == "Espacio Fotos Ana"

    # 5. Ana invita por correo a luis.invitado@gmail.com
    hdr_ana = {"Authorization": f"Bearer {ana_auth['tokens']['access_token']}"}
    inv = client.post(
        "/api/team/invitations",
        headers=hdr_ana,
        json={"label": "Luis", "invited_email": "luis.invitado@gmail.com"},
    ).json()

    # Si Ana intenta aceptar la invitación reservada a Luis con su Google -> 403
    wrong_guest = client.post(
        "/api/auth/google",
        json={"access_token": "tok_ana_owner", "invite_token": inv["invite_token"]},
    )
    assert wrong_guest.status_code == 403

    # Luis pulsa "Continuar con Google" en el login -> entra directo en 1 clic como Invitado sin crear contraseña
    luis_login = client.post("/api/auth/google", json={"access_token": "tok_guest_luis"})
    assert luis_login.status_code == 200
    assert luis_login.json()["status"] == "authenticated"
    luis_auth = luis_login.json()["auth"]
    assert luis_auth["active_tenant"]["name"] == "Espacio Fotos Ana"
    assert luis_auth["permissions"]["is_owner"] is False
    assert luis_auth["permissions"]["can_view"] is True
    assert luis_auth["permissions"]["can_take"] is True
    assert luis_auth["permissions"]["can_delete"] is False
