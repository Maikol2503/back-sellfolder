import io

from fastapi.testclient import TestClient
from PIL import Image


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _make_sample_jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (60, 60), color=(20, 140, 130)).save(buf, format="JPEG")
    return buf.getvalue()


def test_notifications_persist_when_product_is_sold_and_permanently_deleted(
    client: TestClient,
) -> None:
    owner = client.post(
        "/api/auth/register",
        json={
            "email": "owner_notif@example.com",
            "password": "Password123",
            "full_name": "Maikol",
            "store_name": "Tienda Notif",
        },
    ).json()
    hdr_owner = _auth_header(owner["tokens"]["access_token"])

    # Invitar a dos empleadas (Novia y Mamá)
    inv_1 = client.post(
        "/api/team/invitations",
        headers=hdr_owner,
        json={"label": "Novia", "invited_email": "novia_notif@example.com"},
    ).json()
    novia = client.post(
        "/api/team/invitations/accept-register",
        json={
            "token": inv_1["invite_token"],
            "email": "novia_notif@example.com",
            "password": "Password123",
            "full_name": "Novia",
        },
    ).json()
    hdr_novia = _auth_header(novia["tokens"]["access_token"])

    inv_2 = client.post(
        "/api/team/invitations",
        headers=hdr_owner,
        json={"label": "Mamá", "invited_email": "mama_notif@example.com"},
    ).json()
    mama = client.post(
        "/api/team/invitations/accept-register",
        json={
            "token": inv_2["invite_token"],
            "email": "mama_notif@example.com",
            "password": "Password123",
            "full_name": "Mamá",
        },
    ).json()
    hdr_mama = _auth_header(mama["tokens"]["access_token"])

    # Dueño crea producto #1234 con 2 grupos distintos
    garment = client.post(
        "/api/products",
        headers=hdr_owner,
        json={"code": "1234", "name": "Chaqueta Vintage"},
    ).json()
    g1 = client.post(f"/api/products/{garment['id']}/folders", headers=hdr_owner, json={}).json()
    g2 = client.post(f"/api/products/{garment['id']}/folders", headers=hdr_owner, json={}).json()

    up = client.post(
        f"/api/folders/{g1['id']}/photos",
        headers=hdr_owner,
        files=[
            ("files", ("chaqueta_portada.jpg", _make_sample_jpeg(), "image/jpeg")),
            ("files", ("chaqueta_2.jpg", _make_sample_jpeg(), "image/jpeg")),
            ("files", ("chaqueta_3.jpg", _make_sample_jpeg(), "image/jpeg")),
        ],
    )
    assert up.status_code == 201
    cover_photo_id = up.json()[0]["id"]

    # Novia aparta Grupo 1 y Mamá aparta Grupo 2
    assert client.post(f"/api/folders/{g1['id']}/take", headers=hdr_novia).status_code == 200
    assert client.post(f"/api/folders/{g2['id']}/take", headers=hdr_mama).status_code == 200

    # Verificar filtro taken_by_user_id=me y por usuario
    mine_novia = client.get("/api/products?taken_by_user_id=me", headers=hdr_novia).json()
    assert mine_novia["total"] == 1
    assert mine_novia["items"][0]["id"] == garment["id"]

    # Dueño marca el producto como vendido -> Novia y Mamá reciben notificación PRODUCT_SOLD
    sold_res = client.patch(
        f"/api/products/{garment['id']}",
        headers=hdr_owner,
        json={"status": "sold"},
    )
    assert sold_res.status_code == 200

    # Dueño manda a papelera el producto vendido: todas las fotos van a papelera
    assert client.delete(f"/api/products/{garment['id']}", headers=hdr_owner).status_code == 204
    trash_after_sold = client.get("/api/photos?only_trashed=true", headers=hdr_owner).json()
    assert trash_after_sold["total"] == 3
    # La foto de portada sigue accesible para notificaciones
    assert client.get(f"/api/photos/{cover_photo_id}/file", headers=hdr_novia).status_code == 200

    # Luego el dueño borra definitivamente el producto de la papelera
    assert client.delete(f"/api/products/{garment['id']}/permanent", headers=hdr_owner).status_code == 204

    # Aunque el producto ya no existe en BD, Novia y Mamá conservan su notificación intacta
    unread_novia = client.get("/api/notifications/unread-count", headers=hdr_novia).json()
    assert unread_novia["unread_count"] == 1

    notif_novia = client.get("/api/notifications", headers=hdr_novia).json()
    assert notif_novia["total"] == 1
    item_n = notif_novia["items"][0]
    assert item_n["event_type"] == "PRODUCT_SOLD"
    assert item_n["product_id"] is None  # Producto ya eliminado
    assert item_n["product_code"] == "1234"
    assert item_n["product_name"] == "Chaqueta Vintage"
    assert item_n["folder_number"] == 1
    assert item_n["thumbnail_data_url"].startswith("data:image/jpeg;base64,")
    assert "Maikol" in item_n["message"]
    assert "Carpeta 1" in item_n["message"]

    notif_mama = client.get("/api/notifications", headers=hdr_mama).json()
    assert notif_mama["total"] == 1
    assert notif_mama["items"][0]["folder_number"] == 2

    # Marcar como leída
    read_res = client.post(f"/api/notifications/{item_n['id']}/read", headers=hdr_novia)
    assert read_res.status_code == 200
    assert read_res.json()["is_read"] is True
    assert client.get("/api/notifications/unread-count", headers=hdr_novia).json()["unread_count"] == 0

    # Segundo caso: producto aún disponible eliminado directamente por el dueño -> PRODUCT_DELETED
    garment_2 = client.post(
        "/api/products",
        headers=hdr_owner,
        json={"code": "5678", "name": "Bolso Negro"},
    ).json()
    g2_1 = client.post(f"/api/products/{garment_2['id']}/folders", headers=hdr_owner, json={}).json()
    assert client.post(f"/api/folders/{g2_1['id']}/take", headers=hdr_mama).status_code == 200
    assert client.delete(f"/api/products/{garment_2['id']}", headers=hdr_owner).status_code == 204

    mama_unread = client.get("/api/notifications?only_unread=true", headers=hdr_mama).json()
    assert mama_unread["total"] == 2
    assert mama_unread["items"][0]["event_type"] == "PRODUCT_DELETED"
    assert mama_unread["items"][0]["product_code"] == "5678"

    # Marcar todas como leídas
    all_read = client.post("/api/notifications/read-all", headers=hdr_mama).json()
    assert all_read["marked_count"] == 2
    assert client.get("/api/notifications/unread-count", headers=hdr_mama).json()["unread_count"] == 0


def test_web_push_delivers_with_high_urgency_across_workspaces_and_supports_test_endpoint(
    client: TestClient,
    monkeypatch,
) -> None:
    from app.core.config import settings
    from app.services import notification_service

    monkeypatch.setattr(settings, "VAPID_PUBLIC_KEY", "test_pub_key")
    monkeypatch.setattr(settings, "VAPID_PRIVATE_KEY", "test_priv_key")
    monkeypatch.setattr(settings, "VAPID_CLAIM_EMAIL", "mailto:soporte@sellfolder.com")

    sent_pushes: list[dict] = []

    def fake_webpush(**kwargs):
        sent_pushes.append(kwargs)

    monkeypatch.setattr(notification_service, "webpush", fake_webpush)

    owner = client.post(
        "/api/auth/register",
        json={
            "email": "owner_push@example.com",
            "password": "Password123",
            "full_name": "Maikol",
            "store_name": "Tienda Push 1",
        },
    ).json()
    hdr_owner = _auth_header(owner["tokens"]["access_token"])

    inv = client.post(
        "/api/team/invitations",
        headers=hdr_owner,
        json={"label": "Laura", "invited_email": "laura_push@example.com"},
    ).json()
    laura = client.post(
        "/api/team/invitations/accept-register",
        json={
            "token": inv["invite_token"],
            "email": "laura_push@example.com",
            "password": "Password123",
            "full_name": "Laura",
        },
    ).json()
    hdr_laura = _auth_header(laura["tokens"]["access_token"])

    # Laura crea un segundo espacio y registra la suscripción push mientras está en ese otro espacio
    laura_own = client.post(
        "/api/auth/create-store",
        headers=hdr_laura,
        json={"store_name": "Espacio Laura"},
    ).json()
    hdr_laura_own = _auth_header(laura_own["tokens"]["access_token"])

    sub_res = client.post(
        "/api/notifications/push/subscribe",
        headers=hdr_laura_own,
        json={
            "endpoint": "https://fcm.googleapis.com/fcm/send/device-1",
            "keys": {"p256dh": "pub_key_1", "auth": "auth_1"},
        },
    )
    assert sub_res.status_code == 204

    # Probar endpoint /push/test
    test_res = client.post("/api/notifications/push/test", headers=hdr_laura_own)
    assert test_res.status_code == 200
    assert test_res.json() == {"sent_count": 1}
    assert len(sent_pushes) == 1
    assert sent_pushes[0]["headers"] == {"Urgency": "high"}

    # En Tienda Push 1, Laura aparta una carpeta y el dueño la marca vendida -> Laura recibe push aunque su suscripción se guardó en Espacio Laura
    prod = client.post(
        "/api/products",
        headers=hdr_owner,
        json={"code": "9090", "name": "Abrigo Lana"},
    ).json()
    fld = client.post(f"/api/products/{prod['id']}/folders", headers=hdr_owner, json={}).json()
    assert client.post(f"/api/folders/{fld['id']}/take", headers=hdr_laura).status_code == 200

    assert (
        client.patch(
            f"/api/products/{prod['id']}",
            headers=hdr_owner,
            json={"status": "sold"},
        ).status_code
        == 200
    )

    assert len(sent_pushes) == 2
    assert sent_pushes[1]["headers"] == {"Urgency": "high"}
    assert "9090" in sent_pushes[1]["data"]
