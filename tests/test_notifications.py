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
        "/api/garments",
        headers=hdr_owner,
        json={"code": "1234", "name": "Chaqueta Vintage"},
    ).json()
    g1 = client.post(f"/api/garments/{garment['id']}/groups", headers=hdr_owner, json={}).json()
    g2 = client.post(f"/api/garments/{garment['id']}/groups", headers=hdr_owner, json={}).json()

    up = client.post(
        f"/api/photo-groups/{g1['id']}/photos",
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
    assert client.post(f"/api/photo-groups/{g1['id']}/take", headers=hdr_novia).status_code == 200
    assert client.post(f"/api/photo-groups/{g2['id']}/take", headers=hdr_mama).status_code == 200

    # Verificar filtro taken_by_user_id=me y por usuario
    mine_novia = client.get("/api/garments?taken_by_user_id=me", headers=hdr_novia).json()
    assert mine_novia["total"] == 1
    assert mine_novia["items"][0]["id"] == garment["id"]

    # Dueño marca el producto como vendido -> Novia y Mamá reciben notificación GARMENT_SOLD
    sold_res = client.patch(
        f"/api/garments/{garment['id']}",
        headers=hdr_owner,
        json={"status": "sold"},
    )
    assert sold_res.status_code == 200

    # Dueño manda a papelera el producto vendido: todas las fotos van a papelera
    assert client.delete(f"/api/garments/{garment['id']}", headers=hdr_owner).status_code == 204
    trash_after_sold = client.get("/api/photos?only_trashed=true", headers=hdr_owner).json()
    assert trash_after_sold["total"] == 3
    # La foto de portada sigue accesible para notificaciones
    assert client.get(f"/api/photos/{cover_photo_id}/file", headers=hdr_novia).status_code == 200

    # Luego el dueño borra definitivamente el producto de la papelera
    assert client.delete(f"/api/garments/{garment['id']}/permanent", headers=hdr_owner).status_code == 204

    # Aunque el producto ya no existe en BD, Novia y Mamá conservan su notificación intacta
    unread_novia = client.get("/api/notifications/unread-count", headers=hdr_novia).json()
    assert unread_novia["unread_count"] == 1

    notif_novia = client.get("/api/notifications", headers=hdr_novia).json()
    assert notif_novia["total"] == 1
    item_n = notif_novia["items"][0]
    assert item_n["event_type"] == "GARMENT_SOLD"
    assert item_n["garment_id"] is None  # Producto ya eliminado
    assert item_n["garment_code"] == "1234"
    assert item_n["garment_name"] == "Chaqueta Vintage"
    assert item_n["group_number"] == 1
    assert item_n["thumbnail_data_url"].startswith("data:image/jpeg;base64,")
    assert "Maikol" in item_n["message"]
    assert "Vinted" in item_n["message"]

    notif_mama = client.get("/api/notifications", headers=hdr_mama).json()
    assert notif_mama["total"] == 1
    assert notif_mama["items"][0]["group_number"] == 2

    # Marcar como leída
    read_res = client.post(f"/api/notifications/{item_n['id']}/read", headers=hdr_novia)
    assert read_res.status_code == 200
    assert read_res.json()["is_read"] is True
    assert client.get("/api/notifications/unread-count", headers=hdr_novia).json()["unread_count"] == 0

    # Segundo caso: producto aún disponible eliminado directamente por el dueño -> GARMENT_DELETED
    garment_2 = client.post(
        "/api/garments",
        headers=hdr_owner,
        json={"code": "5678", "name": "Bolso Negro"},
    ).json()
    g2_1 = client.post(f"/api/garments/{garment_2['id']}/groups", headers=hdr_owner, json={}).json()
    assert client.post(f"/api/photo-groups/{g2_1['id']}/take", headers=hdr_mama).status_code == 200
    assert client.delete(f"/api/garments/{garment_2['id']}", headers=hdr_owner).status_code == 204

    mama_unread = client.get("/api/notifications?only_unread=true", headers=hdr_mama).json()
    assert mama_unread["total"] == 2
    assert mama_unread["items"][0]["event_type"] == "GARMENT_DELETED"
    assert mama_unread["items"][0]["garment_code"] == "5678"

    # Marcar todas como leídas
    all_read = client.post("/api/notifications/read-all", headers=hdr_mama).json()
    assert all_read["marked_count"] == 2
    assert client.get("/api/notifications/unread-count", headers=hdr_mama).json()["unread_count"] == 0
