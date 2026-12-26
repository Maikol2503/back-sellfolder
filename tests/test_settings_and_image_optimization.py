import io

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _make_high_res_png_garment(width: int = 3200, height: int = 2400) -> bytes:
    """Simula una foto real de móvil (iluminación continua + textura de tela + esquina transparente)."""
    # Genera textura realista a 800x600 y la escala suavemente a 3200x2400 como sensor fotográfico
    base_w, base_h = 800, 600
    raw_rgb = bytearray(base_w * base_h * 3)
    idx = 0
    for y in range(base_h):
        for x in range(base_w):
            # Gradiente de iluminación de estudio + micro-trama textil determinista
            weave = ((x * 17 + y * 31) ^ (x * y)) & 31
            r = min(255, 35 + (x * 140) // base_w + weave)
            g = min(255, 75 + (y * 120) // base_h + weave)
            b = min(255, 145 + ((x + y) * 60) // (base_w + base_h) + weave)
            raw_rgb[idx] = r
            raw_rgb[idx + 1] = g
            raw_rgb[idx + 2] = b
            idx += 3

    photo_rgb = Image.frombytes("RGB", (base_w, base_h), bytes(raw_rgb)).resize(
        (width, height), Image.Resampling.BILINEAR
    )
    img = photo_rgb.convert("RGBA")
    draw = ImageDraw.Draw(img)
    # Etiqueta central nítida + esquina transparente para verificar fondo blanco en JPEG
    draw.rectangle([1200, 1000, 2000, 1400], fill=(15, 23, 42, 255))
    draw.rectangle([0, 0, 120, 120], fill=(0, 0, 0, 0))
    buf = io.BytesIO()
    img.save(buf, format="PNG", compress_level=3)
    return buf.getvalue()


def test_tenant_settings_extensibility_and_visually_lossless_optimization(
    client: TestClient,
) -> None:
    owner_a = client.post(
        "/api/auth/register",
        json={
            "email": "owner_cfg_a@example.com",
            "password": "Password123",
            "full_name": "Maikol",
            "store_name": "Tienda A",
        },
    ).json()
    owner_b = client.post(
        "/api/auth/register",
        json={
            "email": "owner_cfg_b@example.com",
            "password": "Password123",
            "full_name": "Otro Dueño",
            "store_name": "Tienda B",
        },
    ).json()

    hdr_a = _auth_header(owner_a["tokens"]["access_token"])
    hdr_b = _auth_header(owner_b["tokens"]["access_token"])

    # Invitar a un miembro sin rol de dueño -> no debe poder tocar /api/settings (403)
    inv = client.post(
        "/api/team/invitations",
        headers=hdr_a,
        json={"label": "Invitado", "invited_email": "emp_cfg@example.com"},
    ).json()
    emp = client.post(
        "/api/team/invitations/accept-register",
        json={
            "token": inv["invite_token"],
            "email": "emp_cfg@example.com",
            "password": "Password123",
            "full_name": "Empleado",
        },
    ).json()
    hdr_emp = _auth_header(emp["tokens"]["access_token"])
    assert client.get("/api/settings", headers=hdr_emp).status_code == 403
    assert client.patch("/api/settings", headers=hdr_emp, json={"image_quality": 80}).status_code == 403

    # 1. Lectura inicial devuelve defaults estilo Vinted (1080px, 76%, jpeg)
    default_cfg = client.get("/api/settings", headers=hdr_a)
    assert default_cfg.status_code == 200
    cfg_data = default_cfg.json()
    assert cfg_data["image_optimization_enabled"] is True
    assert cfg_data["image_max_dimension_px"] == 1080
    assert cfg_data["image_quality"] == 76
    assert cfg_data["image_output_format"] == "jpeg"
    assert cfg_data["extra_settings"] == {}

    # 2. Simulador en memoria (/api/settings/test-image): reduce drásticamente peso y compone transparencia en blanco
    heavy_png = _make_high_res_png_garment(3200, 2400)
    sim_res = client.post(
        "/api/settings/test-image",
        headers=hdr_a,
        files={"file": ("camiseta_raw.png", heavy_png, "image/png")},
        data={
            "enabled": "true",
            "max_dimension_px": "2048",
            "quality": "88",
            "output_format": "jpeg",
        },
    )
    assert sim_res.status_code == 200
    sim = sim_res.json()
    assert sim["original_width"] == 3200 and sim["original_height"] == 2400
    assert sim["optimized_width"] == 2048 and sim["optimized_height"] == 1536
    assert sim["optimized_size_bytes"] < sim["original_size_bytes"] * 0.5
    assert sim["savings_percent"] > 50.0
    assert sim["preview_data_url"].startswith("data:image/jpeg;base64,")

    # 3. Guardar ajustes personalizados + extra_settings extensibles (sin pisar claves previas)
    upd_1 = client.patch(
        "/api/settings",
        headers=hdr_a,
        json={
            "store_name": "Tienda Maikol Pro",
            "image_max_dimension_px": 1600,
            "image_quality": 85,
            "image_output_format": "webp",
            "extra_settings": {"ai_language": "es", "vinted_footer": "Envío 24h"},
        },
    )
    assert upd_1.status_code == 200
    assert upd_1.json()["store_name"] == "Tienda Maikol Pro"
    assert upd_1.json()["image_max_dimension_px"] == 1600
    assert upd_1.json()["image_output_format"] == "webp"
    assert upd_1.json()["extra_settings"]["ai_language"] == "es"

    # Añadir nueva clave futura conserva las anteriores
    upd_2 = client.patch(
        "/api/settings",
        headers=hdr_a,
        json={"extra_settings": {"price_rounding": ".90"}},
    )
    assert upd_2.status_code == 200
    assert upd_2.json()["extra_settings"] == {
        "ai_language": "es",
        "vinted_footer": "Envío 24h",
        "price_rounding": ".90",
    }

    # Aislamiento multitenant: Tienda B sigue intacta con 1080px y jpeg
    cfg_b = client.get("/api/settings", headers=hdr_b).json()
    assert cfg_b["image_max_dimension_px"] == 1080
    assert cfg_b["image_output_format"] == "jpeg"
    assert cfg_b["extra_settings"] == {}

    # 4. Subida real a Grupo 1 en Tienda A aplica automáticamente 1600px + WebP configurado en BD
    garment = client.post("/api/garments", headers=hdr_a, json={"name": "Sudadera"}).json()
    group1 = client.post(f"/api/garments/{garment['id']}/groups", headers=hdr_a, json={}).json()
    up_real = client.post(
        f"/api/photo-groups/{group1['id']}/photos",
        headers=hdr_a,
        files=[("files", ("sudadera_4k.png", heavy_png, "image/png"))],
    )
    assert up_real.status_code == 201
    saved_photo = up_real.json()[0]
    assert saved_photo["mime_type"] == "image/webp"
    assert saved_photo["width"] == 1600 and saved_photo["height"] == 1200
    assert saved_photo["file_size_bytes"] < len(heavy_png) * 0.35


def test_delete_workspace_purges_all_data_and_photos(client: TestClient) -> None:
    from app.services import storage_service

    owner = client.post(
        "/api/auth/register",
        json={
            "email": "del_owner@example.com",
            "password": "Password123",
            "full_name": "Maikol",
            "store_name": "Espacio Uno",
        },
    ).json()
    hdr_1 = _auth_header(owner["tokens"]["access_token"])
    tenant_1_id = owner["active_tenant"]["id"]

    # Invitar a un miembro al Espacio Uno
    inv = client.post(
        "/api/team/invitations",
        headers=hdr_1,
        json={"label": "Invitado", "invited_email": "del_guest@example.com"},
    ).json()
    guest = client.post(
        "/api/team/invitations/accept-register",
        json={
            "token": inv["invite_token"],
            "email": "del_guest@example.com",
            "password": "Password123",
            "full_name": "Invitado",
        },
    ).json()
    hdr_guest = _auth_header(guest["tokens"]["access_token"])

    # Invitado NO puede eliminar el espacio (403)
    assert client.delete("/api/settings/workspace", headers=hdr_guest).status_code == 403

    # Subir un producto con grupo y foto real en Espacio Uno
    garment = client.post(
        "/api/garments",
        headers=hdr_1,
        json={"code": "901", "name": "Camisa"},
    ).json()
    grp = client.post(f"/api/garments/{garment['id']}/groups", headers=hdr_1, json={}).json()
    up = client.post(
        f"/api/photo-groups/{grp['id']}/photos",
        headers=hdr_1,
        files=[("files", ("camisa.png", _make_high_res_png_garment(400, 300), "image/png"))],
    ).json()
    photo_id = up[0]["id"]
    tenant_dir = storage_service.storage_backend.base_dir / "tenants" / tenant_1_id
    files_before = [p for p in tenant_dir.rglob("*") if p.is_file()]
    assert len(files_before) == 1
    assert client.get(f"/api/photos/{photo_id}/file", headers=hdr_1).status_code == 200

    # El propietario crea también Espacio Dos
    ws2 = client.post(
        "/api/auth/create-store",
        headers=hdr_1,
        json={"store_name": "Espacio Dos"},
    ).json()
    tenant_2_id = ws2["active_tenant"]["id"]

    # Vuelve a Espacio Uno y lo elimina definitivamente
    back_1 = client.post(
        "/api/auth/switch-tenant",
        headers=_auth_header(ws2["tokens"]["access_token"]),
        json={"tenant_id": tenant_1_id},
    ).json()
    hdr_back_1 = _auth_header(back_1["tokens"]["access_token"])

    del_res = client.delete("/api/settings/workspace", headers=hdr_back_1)
    assert del_res.status_code == 200
    body = del_res.json()
    assert body["deleted_tenant_id"] == tenant_1_id
    # Cambia automáticamente a Espacio Dos
    assert body["switched_auth"]["active_tenant"]["id"] == tenant_2_id

    # Todos los archivos físicos del espacio fueron purgados y el invitado ya no tiene acceso
    files_after = [p for p in tenant_dir.rglob("*") if p.is_file()] if tenant_dir.exists() else []
    assert files_after == []
    assert client.get("/api/garments", headers=hdr_guest).status_code == 403

    # Si elimina también Espacio Dos (su último espacio), switched_auth es None
    hdr_ws2 = _auth_header(body["switched_auth"]["tokens"]["access_token"])
    del_last = client.delete("/api/settings/workspace", headers=hdr_ws2)
    assert del_last.status_code == 200
    assert del_last.json()["deleted_tenant_id"] == tenant_2_id
    assert del_last.json()["switched_auth"] is None
