import io
import zipfile

from fastapi.testclient import TestClient
from PIL import Image


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _make_jpeg_with_exif_and_rotation() -> bytes:
    img = Image.new("RGB", (80, 160), color=(30, 110, 220))
    exif = img.getexif()
    exif[0x0112] = 6  # Rotación vertical móvil -> debe quedar 160x80
    exif[0x010F] = "Apple iPhone Private Camera"
    exif[0x013B] = "PRIVATE_GPS_TAG_DATA"
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif.tobytes())
    return buf.getvalue()


def test_full_vinted_workflow_exif_zip_permissions_and_audit(client: TestClient) -> None:
    owner_a = client.post(
        "/api/auth/register",
        json={
            "email": "maikol@example.com",
            "password": "Password123",
            "full_name": "Maikol",
            "store_name": "Tienda Maikol",
        },
    ).json()
    owner_b = client.post(
        "/api/auth/register",
        json={
            "email": "ajeno@example.com",
            "password": "Password123",
            "full_name": "Ajeno",
            "store_name": "Tienda Ajena",
        },
    ).json()

    hdr_a = _auth_header(owner_a["tokens"]["access_token"])
    hdr_b = _auth_header(owner_b["tokens"]["access_token"])

    inv = client.post(
        "/api/team/invitations",
        headers=hdr_a,
        json={"label": "Mamá", "invited_email": "mama@example.com", "can_delete": True},
    ).json()
    mama = client.post(
        "/api/team/invitations/accept-register",
        json={
            "token": inv["invite_token"],
            "email": "mama@example.com",
            "password": "Password123",
            "full_name": "Mamá",
        },
    ).json()
    hdr_mama = _auth_header(mama["tokens"]["access_token"])

    # Mamá no tiene can_create por defecto -> 403 al intentar crear prenda
    no_create = client.post(
        "/api/garments",
        headers=hdr_mama,
        json={"code": "1234", "name": "Camiseta azul"},
    )
    assert no_create.status_code == 403

    # 1. Dueño crea prenda 1234 y 2 grupos para resubida en Vinted
    garment = client.post(
        "/api/garments",
        headers=hdr_a,
        json={"code": "1234", "name": "Camiseta azul Nike", "size": "M", "brand": "Nike"},
    ).json()

    g1 = client.post(
        f"/api/garments/{garment['id']}/groups",
        headers=hdr_a,
        json={
            "label": "Sesión 1",
            "title": "Camiseta Nike Azul M impecable",
            "description": "Variante 1 lista para Vinted",
            "price": "19.90",
        },
    ).json()
    g2 = client.post(
        f"/api/garments/{garment['id']}/groups",
        headers=hdr_a,
        json={
            "label": "Sesión 2",
            "title": "Top deportivo Nike talla M azul",
            "description": "Variante 2 ángulo distinto",
            "price": "18.50",
        },
    ).json()

    # 2. Rechaza archivo falso .php renombrado a .jpg (415)
    fake_upload = client.post(
        f"/api/photo-groups/{g1['id']}/photos",
        headers=hdr_a,
        files=[("files", ("hack.jpg", b"<?php system('id'); ?>", "image/jpeg"))],
    )
    assert fake_upload.status_code == 415

    # 3. Sube foto real con EXIF privado y rotación vertical -> limpia 100% EXIF y corrige orientación
    raw_jpeg = _make_jpeg_with_exif_and_rotation()
    assert b"PRIVATE_GPS_TAG_DATA" in raw_jpeg

    up_res = client.post(
        f"/api/photo-groups/{g1['id']}/photos",
        headers=hdr_a,
        files=[("files", ("iphone.jpg", raw_jpeg, "image/jpeg"))],
    )
    assert up_res.status_code == 201
    photo = up_res.json()[0]
    assert photo["width"] == 160 and photo["height"] == 80

    # Mamá descarga la foto y el ZIP del grupo
    file_res = client.get(f"/api/photos/{photo['id']}/file", headers=hdr_mama)
    assert file_res.status_code == 200
    assert b"PRIVATE_GPS_TAG_DATA" not in file_res.content
    with Image.open(io.BytesIO(file_res.content)) as saved_img:
        assert len(saved_img.getexif()) == 0

    # Verifica paginación de prendas (con cover_photo_id calculado en SQL), grupos y fotos
    garments_page = client.get("/api/garments?limit=10&offset=0", headers=hdr_mama).json()
    assert garments_page["total"] == 1
    assert garments_page["has_more"] is False
    assert garments_page["items"][0]["cover_photo_id"] == photo["id"]
    assert garments_page["items"][0]["total_groups_count"] == 2

    groups_page_1 = client.get(
        f"/api/garments/{garment['id']}/groups?limit=1&offset=0",
        headers=hdr_mama,
    ).json()
    assert groups_page_1["total"] == 2
    assert len(groups_page_1["items"]) == 1
    assert groups_page_1["has_more"] is True

    groups_page_2 = client.get(
        f"/api/garments/{garment['id']}/groups?limit=1&offset=1",
        headers=hdr_mama,
    ).json()
    assert len(groups_page_2["items"]) == 1
    assert groups_page_2["has_more"] is False

    photos_page = client.get("/api/photos?limit=10&offset=0", headers=hdr_mama).json()
    assert photos_page["total"] == 1
    assert photos_page["items"][0]["id"] == photo["id"]

    zip_res = client.get(f"/api/photo-groups/{g1['id']}/download-zip", headers=hdr_mama)
    assert zip_res.status_code == 200
    with zipfile.ZipFile(io.BytesIO(zip_res.content), "r") as zf:
        assert sorted(zf.namelist()) == ["01_1234_g1.jpg", "info_vinted.txt"]

    # Anti-IDOR: Dueño B no puede ver la foto ni descargar el ZIP ni ver auditoría ajena
    assert client.get(f"/api/photos/{photo['id']}/file", headers=hdr_b).status_code == 404
    assert client.get(f"/api/photo-groups/{g1['id']}/download-zip", headers=hdr_b).status_code == 404

    # 4. Mamá marca Grupo 1 como 'cogido' -> intento repetido devuelve 409 con el nombre de Mamá
    take_ok = client.post(
        f"/api/photo-groups/{g1['id']}/take",
        headers=hdr_mama,
        json={"note": "Subido en Vinted"},
    )
    assert take_ok.status_code == 200
    assert take_ok.json()["is_taken"] is True

    double_take = client.post(f"/api/photo-groups/{g1['id']}/take", headers=hdr_a)
    assert double_take.status_code == 409
    assert "Mamá" in double_take.json()["detail"]

    # Si la prenda pasa a 'sold', tampoco se puede coger el Grupo 2 libre
    client.patch(f"/api/garments/{garment['id']}", headers=hdr_a, json={"status": "sold"})
    sold_take = client.post(f"/api/photo-groups/{g2['id']}/take", headers=hdr_mama)
    assert sold_take.status_code == 409

    # 5. Mamá (can_delete=True) puede enviar foto a papelera, pero NO borrarla definitivamente (403)
    assert client.delete(f"/api/photos/{photo['id']}", headers=hdr_mama).status_code == 204
    assert client.delete(f"/api/photos/{photo['id']}/permanent", headers=hdr_mama).status_code == 403
    assert client.delete(f"/api/photos/{photo['id']}/permanent", headers=hdr_a).status_code == 204

    # 6. Historial de auditoría exclusivo del dueño
    assert client.get("/api/audit", headers=hdr_mama).status_code == 403
    audit_res = client.get("/api/audit", headers=hdr_a)
    assert audit_res.status_code == 200
    actions = [item["action"] for item in audit_res.json()["items"]]
    assert "PHOTO_GROUP_TAKEN" in actions
    assert "PHOTO_GROUP_ZIP_DOWNLOADED" in actions
    assert "PHOTO_PERMANENTLY_DELETED" in actions

    # 7. Subida rápida solo fotos sin SKU -> code queda None (no se autogenera nada) y permite varias prendas sin SKU
    no_sku_1 = client.post("/api/garments", headers=hdr_a, json={})
    no_sku_2 = client.post("/api/garments", headers=hdr_a, json={})
    assert no_sku_1.status_code == 201 and no_sku_2.status_code == 201
    assert no_sku_1.json()["code"] is None
    assert no_sku_2.json()["code"] is None
    assert no_sku_1.json()["name"] is None

    auto_group = client.post(
        f"/api/garments/{no_sku_1.json()['id']}/groups",
        headers=hdr_a,
        json={},
    )
    assert auto_group.status_code == 201
    assert auto_group.json()["title"] == ""
    assert auto_group.json()["description"] == ""

    # 8. Fotos sueltas en la carpeta de la prenda y moverlas a subcarpeta (estilo Windows carpetas)
    loose_up = client.post(
        f"/api/garments/{no_sku_1.json()['id']}/photos",
        headers=hdr_a,
        files=[("files", ("suelta.jpg", raw_jpeg, "image/jpeg"))],
    )
    assert loose_up.status_code == 201
    loose_photo = loose_up.json()[0]
    assert loose_photo["group_id"] is None

    # Mover foto suelta hacia la subcarpeta auto_group
    moved_in = client.post(
        "/api/photos/move",
        headers=hdr_a,
        json={
            "garment_id": no_sku_1.json()["id"],
            "photo_ids": [loose_photo["id"]],
            "target_group_id": auto_group.json()["id"],
        },
    )
    assert moved_in.status_code == 200
    assert moved_in.json()[0]["group_id"] == auto_group.json()["id"]

    # Mover foto de vuelta a fotos sueltas (target_group_id = null)
    moved_out = client.post(
        "/api/photos/move",
        headers=hdr_a,
        json={
            "garment_id": no_sku_1.json()["id"],
            "photo_ids": [loose_photo["id"]],
            "target_group_id": None,
        },
    )
    assert moved_out.status_code == 200
    assert moved_out.json()[0]["group_id"] is None

