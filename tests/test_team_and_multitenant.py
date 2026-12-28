from email.message import EmailMessage

from fastapi.testclient import TestClient
import pytest

from app.core.config import settings
from app.services import email_service


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_email_only_guest_invitations_smtp_delivery_resend_and_anti_idor(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent_messages: list[EmailMessage] = []

    monkeypatch.setattr(settings, "RESEND_API_KEY", None)
    monkeypatch.setattr(settings, "SMTP_HOST", "smtp.gmail.com")
    monkeypatch.setattr(settings, "SMTP_USER", "notificaciones@gmail.com")
    monkeypatch.setattr(settings, "SMTP_PASSWORD", "abcd efgh ijkl mnop")
    monkeypatch.setattr(
        email_service,
        "_deliver_smtp_message",
        lambda msg: sent_messages.append(msg),
    )

    owner_a = client.post(
        "/api/auth/register",
        json={
            "email": "maikol@example.com",
            "password": "Password123",
            "full_name": "Maikol",
            "store_name": "Espacio Maikol",
        },
    ).json()
    owner_b = client.post(
        "/api/auth/register",
        json={
            "email": "otro@example.com",
            "password": "Password123",
            "full_name": "Otro",
            "store_name": "Espacio Ajeno",
        },
    ).json()

    hdr_a = _auth_header(owner_a["tokens"]["access_token"])
    hdr_b = _auth_header(owner_b["tokens"]["access_token"])

    # 0. Ya NO se permiten invitaciones abiertas sin correo (422)
    missing_email = client.post(
        "/api/team/invitations",
        headers=hdr_a,
        json={"label": "Sin correo"},
    )
    assert missing_email.status_code == 422

    # 1. Enviar invitación por correo a Mamá -> envía email real con botón de asignar contraseña
    inv_res = client.post(
        "/api/team/invitations",
        headers=hdr_a,
        json={"label": "Mamá", "invited_email": "mama@example.com"},
    )
    assert inv_res.status_code == 201
    inv_body = inv_res.json()
    assert inv_body["email_sent"] is True
    assert inv_body["invitation"]["invited_email"] == "mama@example.com"
    assert inv_body["invitation"]["status"] == "active"
    assert len(sent_messages) == 1
    assert sent_messages[0]["To"] == "mama@example.com"
    assert "Espacio Maikol" in sent_messages[0]["Subject"]
    assert inv_body["invite_url"] in sent_messages[0].get_body(preferencelist=("plain",)).get_content()

    # 2. Al abrir la URL recibida en su correo, preview devuelve correo, nombre sugerido y espacio
    invite_token = inv_body["invite_token"]
    preview = client.get(f"/api/team/invitations/preview/{invite_token}")
    assert preview.status_code == 200
    assert preview.json()["store_name"] == "Espacio Maikol"
    assert preview.json()["invited_email"] == "mama@example.com"
    assert preview.json()["invited_label"] == "Mamá"
    assert preview.json()["has_existing_account"] is False

    # Un correo distinto no puede usar la invitación reservada a mama@example.com
    wrong_email = client.post(
        "/api/team/invitations/accept-register",
        json={
            "token": invite_token,
            "email": "intruso@example.com",
            "password": "Password123",
            "full_name": "Intruso",
        },
    )
    assert wrong_email.status_code == 403

    # 3. El propietario puede editar permisos de una invitación pendiente o reenviar el correo
    inv_id = inv_body["invitation"]["id"]
    assert (
        client.patch(
            f"/api/team/invitations/{inv_id}",
            headers=hdr_b,
            json={"can_edit": True},
        ).status_code
        == 404
    )

    resend_res = client.post(
        f"/api/team/invitations/{inv_id}/resend",
        headers=hdr_a,
    )
    assert resend_res.status_code == 200
    assert resend_res.json()["email_sent"] is True
    assert len(sent_messages) == 2
    # El token anterior queda invalidado al rotarse por el nuevo correo reenviado
    assert client.get(f"/api/team/invitations/preview/{invite_token}").status_code == 404
    rotated_token = resend_res.json()["invite_token"]
    assert client.get(f"/api/team/invitations/preview/{rotated_token}").status_code == 200

    # 4. Mamá asigna su contraseña desde la web del correo y entra directamente como Invitada
    mama_res = client.post(
        "/api/team/invitations/accept-register",
        json={
            "token": rotated_token,
            "email": "mama@example.com",
            "password": "Password123",
            "full_name": "Mamá",
        },
    )
    assert mama_res.status_code == 201
    mama = mama_res.json()
    assert mama["permissions"]["is_owner"] is False
    assert mama["permissions"]["can_view"] is True
    assert mama["permissions"]["can_take"] is True
    assert mama["permissions"]["can_delete"] is False
    assert mama["permissions"]["can_create"] is False
    assert mama["permissions"]["can_edit"] is False
    assert mama["permissions"]["can_manage_team"] is False

    hdr_mama_guest = _auth_header(mama["tokens"]["access_token"])

    # Con permisos por defecto de invitado: no puede ver papelera, ajustes, auditoría ni crear productos
    assert client.get("/api/photos?only_trashed=true", headers=hdr_mama_guest).status_code == 403
    assert client.get("/api/settings", headers=hdr_mama_guest).status_code == 403
    assert client.get("/api/audit", headers=hdr_mama_guest).status_code == 403
    assert client.post("/api/products", headers=hdr_mama_guest, json={}).status_code == 403

    # Pero SÍ puede marcar como vendido un producto del espacio sin editar su código
    prod_a = client.post("/api/products", headers=hdr_a, json={"code": "500"}).json()
    assert (
        client.patch(
            f"/api/products/{prod_a['id']}",
            headers=hdr_mama_guest,
            json={"code": "999"},
        ).status_code
        == 403
    )
    sold_ok = client.post(
        f"/api/products/{prod_a['id']}/status",
        headers=hdr_mama_guest,
        json={"status": "sold"},
    )
    assert sold_ok.status_code == 200
    assert sold_ok.json()["status"] == "sold"

    # Si intentamos volver a invitar un correo que YA es invitado activo en este espacio -> 409
    dup_active = client.post(
        "/api/team/invitations",
        headers=hdr_a,
        json={"label": "Mamá", "invited_email": "mama@example.com"},
    )
    assert dup_active.status_code == 409

    # 5. MULTI-ESPACIO CON EL MISMO CORREO PERSONAL:
    # Mamá (invitada en Espacio Maikol) crea su propio espacio independiente como Propietaria
    own_space_res = client.post(
        "/api/auth/create-store",
        headers=hdr_mama_guest,
        json={"store_name": "Espacio Propio de Mamá"},
    )
    assert own_space_res.status_code == 201
    own_space = own_space_res.json()
    assert own_space["permissions"]["is_owner"] is True
    hdr_mama_own = _auth_header(own_space["tokens"]["access_token"])
    assert client.get("/api/products", headers=hdr_mama_own).json()["total"] == 0
    assert client.get("/api/settings", headers=hdr_mama_own).status_code == 200

    # Al volver a Espacio Maikol, vuelve a tener estrictamente permisos de Invitada
    back_to_maikol = client.post(
        "/api/auth/switch-tenant",
        headers=hdr_mama_own,
        json={"tenant_id": owner_a["active_tenant"]["id"]},
    )
    assert back_to_maikol.status_code == 200
    assert back_to_maikol.json()["permissions"]["is_owner"] is False
    mama = back_to_maikol.json()

    # 6. Ciclo de cancelar, reactivar y borrar una invitación por correo pendiente
    inv_aux = client.post(
        "/api/team/invitations",
        headers=hdr_a,
        json={"label": "Ayudante", "invited_email": "ayudante@example.com"},
    ).json()
    aux_id = inv_aux["invitation"]["id"]
    aux_token = inv_aux["invite_token"]

    edit_inv = client.patch(
        f"/api/team/invitations/{aux_id}",
        headers=hdr_a,
        json={"can_delete": True, "can_edit": True},
    )
    assert edit_inv.status_code == 200
    assert edit_inv.json()["can_delete"] is True

    assert client.delete(f"/api/team/invitations/{aux_id}", headers=hdr_a).status_code == 204
    assert client.get(f"/api/team/invitations/preview/{aux_token}").status_code == 410

    react_res = client.post(f"/api/team/invitations/{aux_id}/reactivate", headers=hdr_a)
    assert react_res.status_code == 200
    assert react_res.json()["status"] == "active"

    assert client.delete(f"/api/team/invitations/{aux_id}/permanent", headers=hdr_a).status_code == 204

    # 7. Anti-escalada de privilegios y corte instantáneo de sesión al pausar a un invitado
    inv_novia = client.post(
        "/api/team/invitations",
        headers=hdr_a,
        json={"label": "Novia", "invited_email": "novia@example.com"},
    ).json()
    novia = client.post(
        "/api/team/invitations/accept-register",
        json={
            "token": inv_novia["invite_token"],
            "email": "novia@example.com",
            "password": "Password123",
            "full_name": "Novia",
        },
    ).json()

    members = client.get("/api/team/members", headers=hdr_a).json()["items"]
    mama_member = next(m for m in members if m["user"]["email"] == "mama@example.com")
    novia_member = next(m for m in members if m["user"]["email"] == "novia@example.com")

    assert (
        client.patch(
            f"/api/team/members/{mama_member['id']}",
            headers=hdr_b,
            json={"can_delete": False},
        ).status_code
        == 404
    )

    client.patch(
        f"/api/team/members/{novia_member['id']}",
        headers=hdr_a,
        json={"can_manage_team": True},
    )
    hdr_novia = _auth_header(novia["tokens"]["access_token"])
    escalate = client.patch(
        f"/api/team/members/{mama_member['id']}",
        headers=hdr_novia,
        json={"can_create": True},
    )
    assert escalate.status_code == 403

    client.patch(
        f"/api/team/members/{mama_member['id']}",
        headers=hdr_a,
        json={"is_active": False},
    )
    hdr_mama = _auth_header(mama["tokens"]["access_token"])
    assert client.get("/api/auth/me", headers=hdr_mama).status_code == 403


def test_direct_email_guest_activation_and_later_own_workspace_same_email(
    client: TestClient,
) -> None:
    owner = client.post(
        "/api/auth/register",
        json={
            "email": "boss@example.com",
            "password": "Password123",
            "full_name": "Maikol",
            "store_name": "Espacio Principal",
        },
    ).json()
    hdr_boss = _auth_header(owner["tokens"]["access_token"])

    look_new = client.post("/api/auth/lookup-email", json={"email": "nuevo_total@example.com"})
    assert look_new.status_code == 200
    assert look_new.json()["next_step"] == "register"

    add_res = client.post(
        "/api/team/invitations",
        headers=hdr_boss,
        json={
            "label": "Carlos Invitado",
            "invited_email": "carlos@example.com",
        },
    )
    assert add_res.status_code == 201

    look_inv = client.post("/api/auth/lookup-email", json={"email": "CARLOS@example.com"})
    assert look_inv.status_code == 200
    assert look_inv.json()["next_step"] == "invited"
    assert look_inv.json()["invited_store_names"] == ["Espacio Principal"]
    assert look_inv.json()["suggested_name"] == "Carlos Invitado"

    unauth = client.post(
        "/api/team/invitations/activate-email",
        json={"email": "desconocido@example.com", "password": "Password123"},
    )
    assert unauth.status_code == 404

    carlos_guest = client.post(
        "/api/team/invitations/activate-email",
        json={"email": "carlos@example.com", "password": "Password123"},
    )
    assert carlos_guest.status_code == 201
    c_data = carlos_guest.json()
    assert c_data["user"]["full_name"] == "Carlos Invitado"
    assert c_data["active_tenant"]["name"] == "Espacio Principal"
    assert c_data["permissions"]["is_owner"] is False
    assert c_data["permissions"]["can_take"] is True
    assert c_data["permissions"]["can_delete"] is False

    carlos_owner = client.post(
        "/api/auth/register",
        json={
            "email": "carlos@example.com",
            "password": "Password123",
            "full_name": "Carlos",
            "store_name": "Espacio Propio de Carlos",
        },
    )
    assert carlos_owner.status_code == 201
    co_data = carlos_owner.json()
    assert co_data["active_tenant"]["name"] == "Espacio Propio de Carlos"
    assert co_data["permissions"]["is_owner"] is True

    login_carlos = client.post(
        "/api/auth/login",
        json={"email": "carlos@example.com", "password": "Password123"},
    )
    assert login_carlos.status_code == 200
    assert len(login_carlos.json()["available_stores"]) == 2
    me_carlos = client.get(
        "/api/auth/me",
        headers=_auth_header(co_data["tokens"]["access_token"]),
    ).json()
    spaces_by_name = {s["tenant"]["name"]: s["permissions"] for s in me_carlos["available_stores"]}
    assert spaces_by_name["Espacio Propio de Carlos"]["is_owner"] is True
    assert spaces_by_name["Espacio Principal"]["is_owner"] is False
    assert spaces_by_name["Espacio Principal"]["can_create"] is False

    other_owner = client.post(
        "/api/auth/register",
        json={
            "email": "laura@example.com",
            "password": "Password123",
            "full_name": "Laura",
            "store_name": "Espacio Laura",
        },
    ).json()
    instant_add = client.post(
        "/api/team/invitations",
        headers=hdr_boss,
        json={"label": "Laura", "invited_email": "laura@example.com"},
    )
    assert instant_add.status_code == 201
    assert instant_add.json()["invitation"]["status"] == "used"

    laura_me = client.get(
        "/api/auth/me",
        headers=_auth_header(other_owner["tokens"]["access_token"]),
    ).json()
    laura_spaces = {s["tenant"]["name"]: s["permissions"] for s in laura_me["available_stores"]}
    assert laura_spaces["Espacio Laura"]["is_owner"] is True
    assert laura_spaces["Espacio Principal"]["is_owner"] is False
