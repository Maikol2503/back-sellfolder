from typing import Any, Optional

from fastapi.testclient import TestClient
import pytest

from app.core.config import settings
from app.services import auth_service, email_service, google_oauth_service
from app.services.email_service import EmailDeliveryResult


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


def test_three_step_registration_email_code_and_workspace_resume(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent_codes: list[tuple[str, str]] = []

    def fake_send_code(
        *,
        to_email: str,
        first_name: str,
        code: str,
        expires_minutes: int = 10,
    ) -> EmailDeliveryResult:
        assert first_name == "Maikol"
        assert expires_minutes == 10
        sent_codes.append((to_email, code))
        return EmailDeliveryResult(sent=True, provider="smtp")

    monkeypatch.setattr(
        auth_service,
        "send_registration_verification_email",
        fake_send_code,
    )

    # Paso 1: Nombre, apellido, correo y contraseña -> envía código con expiración
    start = client.post(
        "/api/auth/register/start",
        json={
            "first_name": "Maikol",
            "last_name": "Pérez",
            "email": "Nuevo.Vendedor@Example.com",
            "password": "Password123",
        },
    )
    assert start.status_code == 200
    start_data = start.json()
    assert start_data["status"] == "code_sent"
    assert start_data["email"] == "nuevo.vendedor@example.com"
    assert start_data["full_name"] == "Maikol Pérez"
    assert start_data["expires_in_seconds"] == 600
    assert len(sent_codes) == 1
    sent_email, sent_code = sent_codes[0]
    assert sent_email == "nuevo.vendedor@example.com"
    assert len(sent_code) == 6 and sent_code.isdigit()

    # Código incorrecto descuenta intento
    wrong_code = "000000" if sent_code != "000000" else "999999"
    bad_verify = client.post(
        "/api/auth/register/verify-code",
        json={"email": "nuevo.vendedor@example.com", "code": wrong_code},
    )
    assert bad_verify.status_code == 400
    assert "4 intento" in bad_verify.json()["detail"]

    # Paso 2: Código correcto -> verifica usuario y emite setup_token
    ok_verify = client.post(
        "/api/auth/register/verify-code",
        json={"email": "nuevo.vendedor@example.com", "code": sent_code},
    )
    assert ok_verify.status_code == 200
    verify_data = ok_verify.json()
    first_setup_token = verify_data["setup_token"]
    assert verify_data["full_name"] == "Maikol Pérez"
    assert verify_data["suggested_store_name"] == "Maikol"

    # Si el usuario cierra o recarga sin poner nombre a su espacio:
    # A) Mismo navegador consulta resume-status -> abre directo en poner nombre de espacio
    resume = client.post(
        "/api/auth/register/resume-status",
        json={"setup_token": first_setup_token},
    )
    assert resume.status_code == 200
    assert resume.json()["valid"] is True
    assert resume.json()["email"] == "nuevo.vendedor@example.com"

    # B) Si vuelve a entrar por login con su correo y contraseña -> 428 NEEDS_WORKSPACE_SETUP
    login_resume = client.post(
        "/api/auth/login",
        json={"email": "nuevo.vendedor@example.com", "password": "Password123"},
    )
    assert login_resume.status_code == 428
    login_detail = login_resume.json()["detail"]
    assert login_detail["code"] == "NEEDS_WORKSPACE_SETUP"
    second_setup_token = login_detail["setup_token"]

    # C) Si vuelve a intentar registrarse con su correo y contraseña -> salta directo a needs_workspace
    reg_resume = client.post(
        "/api/auth/register/start",
        json={
            "first_name": "Maikol",
            "last_name": "Pérez",
            "email": "nuevo.vendedor@example.com",
            "password": "Password123",
        },
    )
    assert reg_resume.status_code == 200
    assert reg_resume.json()["status"] == "needs_workspace"
    assert len(sent_codes) == 1  # No reenvía código innecesario

    # Paso 3: Pone nombre a su espacio de trabajo -> entra autenticado como propietario
    complete = client.post(
        "/api/auth/register/complete-workspace",
        json={
            "setup_token": second_setup_token,
            "store_name": "Espacio SellFolder Maikol",
        },
    )
    assert complete.status_code == 201
    comp_data = complete.json()
    assert comp_data["active_tenant"]["name"] == "Espacio SellFolder Maikol"
    assert comp_data["permissions"]["is_owner"] is True

    # Todos los setup_tokens pendientes quedan invalidados tras crear el espacio
    for tok in (first_setup_token, second_setup_token):
        after = client.post(
            "/api/auth/register/resume-status",
            json={"setup_token": tok},
        )
        assert after.status_code == 200
        assert after.json()["valid"] is False


def test_email_delivery_uses_resend_when_configured_and_smtp_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured_resend: list[dict[str, Any]] = []

    class DummyResponse:
        status_code = 200
        text = '{"id":"re_123"}'

    def fake_httpx_post(url: str, *, headers: dict[str, str], json: dict[str, Any], timeout: int) -> DummyResponse:
        captured_resend.append({"url": url, "headers": headers, "json": json, "timeout": timeout})
        return DummyResponse()

    monkeypatch.setattr(email_service.httpx, "post", fake_httpx_post)
    monkeypatch.setattr(settings, "RESEND_API_KEY", "re_test_key_123")
    monkeypatch.setattr(settings, "SMTP_FROM_EMAIL", "noreply@sellfolder.com")
    monkeypatch.setattr(settings, "SMTP_FROM_NAME", "SellFolder")

    res = email_service.send_guest_invitation_email(
        to_email="invitado@example.com",
        guest_name="Laura",
        inviter_name="Maikol",
        workspace_name="Tienda",
        action_url="https://sellfolder.com/invite/abc",
    )
    assert res.sent is True
    assert res.provider == "resend"
    assert len(captured_resend) == 1
    assert captured_resend[0]["url"] == "https://api.resend.com/emails"
    assert captured_resend[0]["headers"]["Authorization"] == "Bearer re_test_key_123"
    assert captured_resend[0]["json"]["from"] == "SellFolder <noreply@sellfolder.com>"
    assert "https://sellfolder.com/invite/abc" in captured_resend[0]["json"]["html"]

    # Sin RESEND_API_KEY -> usa SMTP como fallback
    smtp_called: list[str] = []
    monkeypatch.setattr(settings, "RESEND_API_KEY", None)
    monkeypatch.setattr(settings, "SMTP_USER", "noreply@sellfolder.com")
    monkeypatch.setattr(settings, "SMTP_PASSWORD", "app-password")
    monkeypatch.setattr(
        email_service,
        "_deliver_smtp_message",
        lambda msg: smtp_called.append(msg["To"]),
    )

    fallback = email_service.send_registration_verification_email(
        to_email="local@example.com",
        first_name="Maikol",
        code="654321",
    )
    assert fallback.sent is True
    assert fallback.provider == "smtp"
    assert smtp_called == ["local@example.com"]
