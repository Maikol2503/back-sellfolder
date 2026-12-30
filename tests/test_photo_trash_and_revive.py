import io

from fastapi.testclient import TestClient
from PIL import Image


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _tiny_jpeg(color: tuple[int, int, int] = (40, 120, 200)) -> bytes:
    img = Image.new("RGB", (64, 64), color=color)
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


def test_individual_photo_trash_selective_revive_and_orphan_cleanup(
    client: TestClient,
) -> None:
    owner_a = client.post(
        "/api/auth/register",
        json={
            "email": "trash_owner_a@example.com",
            "password": "Password123",
            "full_name": "Maikol",
            "store_name": "Tienda A",
        },
    ).json()
    owner_b = client.post(
        "/api/auth/register",
        json={
            "email": "trash_owner_b@example.com",
            "password": "Password123",
            "full_name": "Ajeno",
            "store_name": "Tienda B",
        },
    ).json()

    hdr_a = _auth_header(owner_a["tokens"]["access_token"])
    hdr_b = _auth_header(owner_b["tokens"]["access_token"])

    inv = client.post(
        "/api/team/invitations",
        headers=hdr_a,
        json={"label": "Mamá", "invited_email": "trash_mama@example.com", "can_delete": True},
    ).json()
    mama = client.post(
        "/api/team/invitations/accept-register",
        json={
            "token": inv["invite_token"],
            "email": "trash_mama@example.com",
            "password": "Password123",
            "full_name": "Mamá",
        },
    ).json()
    hdr_mama = _auth_header(mama["tokens"]["access_token"])

    # 1. Crear producto #7777 con Grupo 1 (2 fotos) y Grupo 2 (1 foto)
    garment = client.post(
        "/api/products",
        headers=hdr_a,
        json={"code": "7777", "name": "Zapatillas Retro"},
    ).json()
    g1 = client.post(f"/api/products/{garment['id']}/folders", headers=hdr_a, json={}).json()
    g2 = client.post(f"/api/products/{garment['id']}/folders", headers=hdr_a, json={}).json()

    up_g1 = client.post(
        f"/api/folders/{g1['id']}/photos",
        headers=hdr_a,
        files=[
            ("files", ("f1.jpg", _tiny_jpeg((200, 30, 30)), "image/jpeg")),
            ("files", ("f2.jpg", _tiny_jpeg((30, 200, 30)), "image/jpeg")),
        ],
    ).json()
    up_g2 = client.post(
        f"/api/folders/{g2['id']}/photos",
        headers=hdr_a,
        files=[("files", ("f3.jpg", _tiny_jpeg((30, 30, 200)), "image/jpeg"))],
    ).json()

    p1_id, p2_id = up_g1[0]["id"], up_g1[1]["id"]
    p3_id = up_g2[0]["id"]

    # 2. Eliminar el producto entero -> las 3 fotos salen individuales en la papelera con su miniatura
    assert client.delete(f"/api/products/{garment['id']}", headers=hdr_a).status_code == 204

    trash_list = client.get("/api/photos?only_trashed=true", headers=hdr_mama).json()
    assert trash_list["total"] == 3
    assert all(item["product_code"] == "7777" for item in trash_list["items"])

    # Miniatura visible en papelera para miembros de la tienda, pero bloqueada (404) para otra tienda
    assert client.get(f"/api/photos/{p1_id}/file", headers=hdr_mama).status_code == 200
    assert client.get(f"/api/photos/{p1_id}/file", headers=hdr_b).status_code == 404

    # 3. Restauración selectiva: Mamá selecciona SOLO p1_id y la restaura -> revive el producto SOLO con esa foto
    revive_res = client.post(
        "/api/photos/bulk-restore",
        headers=hdr_mama,
        json={"photo_ids": [p1_id]},
    )
    assert revive_res.status_code == 200
    assert revive_res.json()["processed_count"] == 1

    # En la papelera siguen quedando exactamente las otras 2 fotos (p2 y p3)
    trash_after_revive = client.get("/api/photos?only_trashed=true", headers=hdr_a).json()
    assert trash_after_revive["total"] == 2

    # Y el producto #7777 revivió en el catálogo activo con 1 sola foto en Grupo 1
    revived_detail = client.get(f"/api/products/{garment['id']}", headers=hdr_a)
    assert revived_detail.status_code == 200
    assert len(revived_detail.json()["folders"]) == 1
    assert len(revived_detail.json()["folders"][0]["photos"]) == 1
    assert revived_detail.json()["folders"][0]["photos"][0]["id"] == p1_id

    # 4. Empleado SIN can_delete NO puede borrar definitivo ni vaciar papelera (403);
    #    empleado CON can_delete (Mamá) sí puede borrar definitivo desde papelera
    inv_ro = client.post(
        "/api/team/invitations",
        headers=hdr_a,
        json={"label": "Lector", "invited_email": "trash_ro@example.com", "can_delete": False},
    ).json()
    ro = client.post(
        "/api/team/invitations/accept-register",
        json={
            "token": inv_ro["invite_token"],
            "email": "trash_ro@example.com",
            "password": "Password123",
            "full_name": "Lector",
        },
    ).json()
    hdr_ro = _auth_header(ro["tokens"]["access_token"])

    assert (
        client.post(
            "/api/photos/bulk-permanent-delete",
            headers=hdr_ro,
            json={"photo_ids": [p2_id]},
        ).status_code
        == 403
    )
    assert client.delete("/api/photos/trash/empty", headers=hdr_ro).status_code == 403

    # 5. Al enviar todo el producto a papelera y eliminar definitivamente todas sus fotos (con can_delete=True),
    #    el contenedor vacío #7777 se limpia automáticamente permitiendo reutilizar el código 7777
    assert client.delete(f"/api/products/{garment['id']}", headers=hdr_a).status_code == 204
    perm_del = client.post(
        "/api/photos/bulk-permanent-delete",
        headers=hdr_mama,
        json={"photo_ids": [p1_id, p2_id, p3_id]},
    )
    assert perm_del.status_code == 200
    assert perm_del.json()["processed_count"] == 3

    assert client.get("/api/photos?only_trashed=true", headers=hdr_a).json()["total"] == 0

    reused = client.post(
        "/api/products",
        headers=hdr_a,
        json={"code": "7777", "name": "Nuevo producto con código liberado"},
    )
    assert reused.status_code == 201
