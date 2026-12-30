from datetime import datetime, timedelta, timezone
import io

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from sqlalchemy import update

from app.db.session import get_db
from app.main import app
from app.models.folder import Folder
from app.models.photo import Photo
from app.models.product import Product
from app.modules.sales.models import Sale
from app.services import storage_service
from app.services.retention_service import RetentionService


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _make_textured_jpeg(width: int = 1200, height: int = 1500) -> bytes:
    img = Image.new("RGB", (width, height), (45, 90, 160))
    draw = ImageDraw.Draw(img)
    for y in range(0, height, 30):
        draw.line([(0, y), (width, y)], fill=(90 + (y % 120), 110, 180), width=4)
    draw.rectangle([250, 300, 950, 1100], fill=(220, 80, 60))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _register_owner(client: TestClient, email: str) -> tuple[dict[str, str], str]:
    res = client.post(
        "/api/auth/register",
        json={
            "email": email,
            "password": "Password123",
            "full_name": "Maikol",
            "store_name": "Tienda Retencion",
        },
    ).json()
    return _auth_header(res["tokens"]["access_token"]), res["active_tenant"]["id"]


def _get_test_db():
    gen = app.dependency_overrides[get_db]()
    return gen, next(gen)


def test_permanent_delete_archives_ultra_light_cover_for_live_sale_and_delete_sale_purges_it(
    client: TestClient,
) -> None:
    hdr, tenant_id = _register_owner(client, "ret_live@example.com")

    prod = client.post("/api/products", headers=hdr, json={"code": "RET-1", "name": "Chaqueta"}).json()
    fld = client.post(f"/api/products/{prod['id']}/folders", headers=hdr, json={}).json()
    up = client.post(
        f"/api/folders/{fld['id']}/photos",
        headers=hdr,
        files=[
            ("files", ("portada.jpg", _make_textured_jpeg(), "image/jpeg")),
            ("files", ("detalle.jpg", _make_textured_jpeg(900, 1100), "image/jpeg")),
        ],
    )
    assert up.status_code == 201
    original_cover = up.json()[0]

    # Registrar una venta viva ligada al producto
    sale_res = client.post(
        "/api/sales",
        headers=hdr,
        json={"product_id": prod["id"], "sale_price": "45.00"},
    )
    assert sale_res.status_code == 201
    sale = sale_res.json()
    assert sale["product_cover_photo_id"] == original_cover["id"]

    # Enviar producto a papelera: la venta viva sigue viendo la portada mientras está en papelera
    assert client.delete(f"/api/products/{prod['id']}", headers=hdr).status_code == 204
    sale_while_trashed = client.get(f"/api/sales/{sale['id']}", headers=hdr).json()
    assert sale_while_trashed["product_cover_photo_id"] == original_cover["id"]

    # Borrado definitivo del producto: las 4 fotos del catálogo (2 full + 2 thumb) se eliminan,
    # pero la venta viva conserva 1 portada archivada ultraligera (<= 240px WebP)
    assert client.delete(f"/api/products/{prod['id']}/permanent", headers=hdr).status_code == 204

    sale_after = client.get(f"/api/sales/{sale['id']}", headers=hdr).json()
    assert sale_after["product_id"] is None
    assert sale_after["product_cover_photo_id"] is None
    item_refs = [a for a in sale_after["attachments"] if a["kind"] == "item_reference"]
    assert len(item_refs) == 1
    archived_att = item_refs[0]
    assert archived_att["mime_type"] == "image/webp"
    assert archived_att["size_bytes"] < original_cover["file_size_bytes"]

    # Verificar que en storage solo queda ese 1 archivo ultraligero bajo sales/ y ninguno bajo products/
    tenant_dir = storage_service.storage_backend.base_dir / "tenants" / tenant_id
    all_files = [str(p.relative_to(tenant_dir)) for p in tenant_dir.rglob("*") if p.is_file()]
    assert len(all_files) == 1
    assert all_files[0].startswith(f"sales/{sale['id']}/")

    # Descargar y validar dimensiones reales <= 240px WebP
    dl = client.get(
        f"/api/sales/{sale['id']}/attachments/{archived_att['id']}/file",
        headers=hdr,
    )
    assert dl.status_code == 200
    with Image.open(io.BytesIO(dl.content)) as im:
        assert im.format == "WEBP"
        assert max(im.size) <= 240

    # Al darle a borrar venta -> se elimina esa foto archivada definitivamente de BD y storage
    assert client.delete(f"/api/sales/{sale['id']}", headers=hdr).status_code == 204
    remaining = [p for p in tenant_dir.rglob("*") if p.is_file()] if tenant_dir.exists() else []
    assert remaining == []


def test_auto_retention_30d_trash_purge_and_90d_sale_photo_expiry(
    client: TestClient,
) -> None:
    hdr, tenant_id = _register_owner(client, "ret_auto@example.com")

    # Producto A: en papelera hace 31 días CON venta viva hace 15 días -> purga catálogo, conserva portada ultraligera
    prod_a = client.post("/api/products", headers=hdr, json={"code": "OLD-A"}).json()
    fld_a = client.post(f"/api/products/{prod_a['id']}/folders", headers=hdr, json={}).json()
    client.post(
        f"/api/folders/{fld_a['id']}/photos",
        headers=hdr,
        files=[("files", ("a.jpg", _make_textured_jpeg(), "image/jpeg"))],
    )
    sale_a = client.post(
        "/api/sales",
        headers=hdr,
        json={"product_id": prod_a["id"], "sale_price": "30.00"},
    ).json()
    assert client.delete(f"/api/products/{prod_a['id']}", headers=hdr).status_code == 204

    # Producto B: en papelera hace 20 días (NO debe purgarse todavía)
    prod_b = client.post("/api/products", headers=hdr, json={"code": "FRESH-B"}).json()
    fld_b = client.post(f"/api/products/{prod_b['id']}/folders", headers=hdr, json={}).json()
    client.post(
        f"/api/folders/{fld_b['id']}/photos",
        headers=hdr,
        files=[("files", ("b.jpg", _make_textured_jpeg(), "image/jpeg"))],
    )
    assert client.delete(f"/api/products/{prod_b['id']}", headers=hdr).status_code == 204

    now = datetime.now(timezone.utc)
    thirty_one_days_ago = now - timedelta(days=31)
    twenty_days_ago = now - timedelta(days=20)

    gen, db = _get_test_db()
    try:
        db.execute(update(Product).where(Product.id == prod_a["id"]).values(deleted_at=thirty_one_days_ago))
        db.execute(update(Folder).where(Folder.id == fld_a["id"]).values(deleted_at=thirty_one_days_ago))
        db.execute(update(Photo).where(Photo.product_id == prod_a["id"]).values(deleted_at=thirty_one_days_ago))

        db.execute(update(Product).where(Product.id == prod_b["id"]).values(deleted_at=twenty_days_ago))
        db.execute(update(Folder).where(Folder.id == fld_b["id"]).values(deleted_at=twenty_days_ago))
        db.execute(update(Photo).where(Photo.product_id == prod_b["id"]).values(deleted_at=twenty_days_ago))
        db.commit()

        # 1. Barrido a día actual: purga Producto A (>30 días) archivando portada en Sale A, mantiene Producto B (<30 días)
        summary = RetentionService(db).run_full_sweep(now=now)
        assert summary.purged_photos == 1
        assert summary.purged_products == 1
        assert summary.archived_sale_covers == 1
        assert summary.purged_sale_attachments == 0
    finally:
        try:
            next(gen)
        except StopIteration:
            pass

    # Verificar que Producto B sigue en papelera y Sale A tiene su foto archivada ultraligera
    trash_list = client.get("/api/photos?only_trashed=true", headers=hdr).json()
    assert trash_list["total"] == 1

    sale_a_mid = client.get(f"/api/sales/{sale_a['id']}", headers=hdr).json()
    assert len(sale_a_mid["attachments"]) == 1
    assert sale_a_mid["attachments"][0]["kind"] == "item_reference"

    # 2. Avanzar el reloj 91 días (más de 3 meses desde Sale A) -> Sale A queda sin foto para siempre
    future_91d = now + timedelta(days=91)
    gen2, db2 = _get_test_db()
    try:
        summary2 = RetentionService(db2).run_full_sweep(now=future_91d)
        assert summary2.purged_sale_attachments == 1
        assert summary2.purged_products == 1  # Producto B también ya superó los 30 días
    finally:
        try:
            next(gen2)
        except StopIteration:
            pass

    sale_a_expired = client.get(f"/api/sales/{sale_a['id']}", headers=hdr).json()
    assert sale_a_expired["sale_price"] == "30.00"
    assert sale_a_expired["attachments"] == []
    assert sale_a_expired["product_cover_photo_id"] is None

    tenant_dir = storage_service.storage_backend.base_dir / "tenants" / tenant_id
    leftover = [p for p in tenant_dir.rglob("*") if p.is_file()] if tenant_dir.exists() else []
    assert leftover == []


def test_cancel_sale_can_keep_product_sold_and_rephotograph_with_same_sku(
    client: TestClient,
) -> None:
    hdr, _tenant_id = _register_owner(client, "cancel_sku@example.com")

    prod1 = client.post("/api/products", headers=hdr, json={"code": "5555", "name": "Abrigo"}).json()
    fld1 = client.post(f"/api/products/{prod1['id']}/folders", headers=hdr, json={}).json()
    client.post(
        f"/api/folders/{fld1['id']}/photos",
        headers=hdr,
        files=[("files", ("abrigo.jpg", _make_textured_jpeg(), "image/jpeg"))],
    )

    sale = client.post(
        "/api/sales",
        headers=hdr,
        json={"product_id": prod1["id"], "sale_price": "60.00"},
    ).json()

    # 1. Cancelar la venta eligiendo "No, dejar vendido" (restore_product_available=False)
    cancelled = client.patch(
        f"/api/sales/{sale['id']}",
        headers=hdr,
        json={"status": "cancelled", "restore_product_available": False},
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"

    prod1_after = client.get(f"/api/products/{prod1['id']}", headers=hdr).json()
    assert prod1_after["status"] == "sold"

    # 2. Volver a fotografiar el producto y crear uno nuevo con el MISMO SKU '5555' sin error 409
    prod2_res = client.post("/api/products", headers=hdr, json={"code": "5555", "name": "Abrigo nuevo"})
    assert prod2_res.status_code == 201
    prod2 = prod2_res.json()
    assert prod2["code"] == "5555"

    # La venta cancelada conserva su snapshot #5555 intacto
    sale_check = client.get(f"/api/sales/{sale['id']}", headers=hdr).json()
    assert sale_check["product_code_snapshot"] == "5555"

    # 3. Eliminar la venta ya cancelada NO cambia prod1 de vendido a disponible y NO borra fotos del catálogo
    assert client.delete(f"/api/sales/{sale['id']}", headers=hdr).status_code == 204
    prod1_still_sold = client.get(f"/api/products/{prod1['id']}", headers=hdr).json()
    assert prod1_still_sold["status"] == "sold"
    assert prod1_still_sold["folders"][0]["photos_count"] == 1

