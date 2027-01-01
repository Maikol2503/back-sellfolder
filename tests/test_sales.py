import importlib.util
import io
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient
from PIL import Image
import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine, event, text

from app.core.events import ProductMarkedSold, SaleRegistered, event_bus
from app.db.session import get_db
from app.main import app
from app.models.sale import SaleAttachment
from app.services import storage_service


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _make_jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (240, 300), (40, 120, 200)).save(buf, format="JPEG")
    return buf.getvalue()


def _make_pdf() -> bytes:
    return b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\ntrailer\n<< /Root 1 0 R >>\n%%EOF\n"


def _register_owner(client: TestClient, email: str, store_name: str) -> dict:
    res = client.post(
        "/api/auth/register",
        json={
            "email": email,
            "password": "Password123",
            "full_name": "Propietario",
            "store_name": store_name,
        },
    )
    assert res.status_code == 201, res.text
    return res.json()


def _invite_and_accept(
    client: TestClient,
    owner_hdr: dict[str, str],
    email: str,
    full_name: str,
    scopes: list[str],
) -> tuple[dict, dict[str, str]]:
    inv = client.post(
        "/api/team/invitations",
        headers=owner_hdr,
        json={
            "label": full_name,
            "invited_email": email,
            "scopes": scopes,
            "max_uses": 1,
        },
    )
    assert inv.status_code == 201, inv.text
    acc = client.post(
        "/api/team/invitations/accept-register",
        json={
            "token": inv.json()["invite_token"],
            "email": email,
            "password": "Password123",
            "full_name": full_name,
        },
    )
    assert acc.status_code in (200, 201), acc.text
    body = acc.json()
    return body, _auth_header(body["tokens"]["access_token"])


def _load_migration_module():
    mig_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "a2c7e5b91f04_create_sales_and_sale_attachments.py"
    )
    spec = importlib.util.spec_from_file_location("mig_a2c7e5b91f04", mig_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_internal_sale_marks_product_sold_notifies_holders_prevents_double_sale_and_emits_event(
    client: TestClient,
) -> None:
    owner_a = _register_owner(client, "sales_owner_a@example.com", "Tienda Ventas A")
    owner_b = _register_owner(client, "sales_owner_b@example.com", "Tienda Ventas B")
    hdr_a = _auth_header(owner_a["tokens"]["access_token"])
    hdr_b = _auth_header(owner_b["tokens"]["access_token"])

    # Invitar vendedora que aparta Carpeta 2 del producto
    _, hdr_holder = _invite_and_accept(
        client,
        hdr_a,
        "sales_holder@example.com",
        "Ana Vendedora",
        ["catalog:view", "catalog:take", "sales:view", "sales:create"],
    )

    # Crear marketplaces Vinted y Wallapop
    mp_vinted = client.post(
        "/api/marketplaces",
        headers=hdr_a,
        json={"name": "Vinted", "code": "vinted", "color_hex": "#09B1BA"},
    ).json()
    mp_wallapop = client.post(
        "/api/marketplaces",
        headers=hdr_a,
        json={"name": "Wallapop", "code": "wallapop"},
    ).json()

    # Crear producto y 2 carpetas (Ana aparta Carpeta 2)
    prod = client.post(
        "/api/products",
        headers=hdr_a,
        json={"code": "V-101", "name": "Cazadora Denim Vintage"},
    ).json()
    fld1 = client.post(f"/api/products/{prod['id']}/folders", headers=hdr_a, json={}).json()
    fld2 = client.post(f"/api/products/{prod['id']}/folders", headers=hdr_a, json={}).json()
    assert client.post(f"/api/folders/{fld2['id']}/take", headers=hdr_holder).status_code == 200

    # Suscribirse a SaleRegistered y ProductMarkedSold
    emitted_sales: list[SaleRegistered] = []
    emitted_sold: list[ProductMarkedSold] = []
    event_bus.subscribe(SaleRegistered, emitted_sales.append)
    event_bus.subscribe(ProductMarkedSold, emitted_sold.append)
    try:
        sale_res = client.post(
            "/api/sales",
            headers=hdr_a,
            json={
                "sale_code": "VNT-9001",
                "is_external_product": False,
                "product_id": prod["id"],
                "folder_id": fld1["id"],
                "marketplace_id": mp_vinted["id"],
                "sale_price": "42.50",
                "currency": "eur",
                "shipping_label_url": "https://cdn.vinted.example/label/9001.pdf",
                "notes": "Enviar en caja mediana",
            },
        )
        assert sale_res.status_code == 201, sale_res.text
        sale = sale_res.json()
    finally:
        event_bus.clear_subscribers()

    assert sale["sale_code"] == "VNT-9001"
    assert sale["is_external_product"] is False
    assert sale["product_id"] == prod["id"]
    assert sale["folder_id"] == fld1["id"]
    assert sale["product_code_snapshot"] == "V-101"
    assert sale["product_title_snapshot"] == "Cazadora Denim Vintage"
    assert sale["marketplace_name_snapshot"] == "Vinted"
    assert sale["seller_name_snapshot"] == "Propietario"
    assert sale["sale_price"] == "42.50"
    assert sale["currency"] == "EUR"
    assert sale["status"] == "confirmed"

    # Eventos emitidos correctamente
    assert len(emitted_sales) == 1
    assert emitted_sales[0].sale_id == sale["id"]
    assert emitted_sales[0].product_id == prod["id"]
    assert len(emitted_sold) == 1
    assert emitted_sold[0].product_id == prod["id"]

    # Producto marcado automáticamente como vendido
    prod_after = client.get(f"/api/products/{prod['id']}", headers=hdr_a).json()
    assert prod_after["status"] == "sold"

    # Ana (tenedora de Carpeta 2) recibió la notificación vinculada a sale_id
    notifs = client.get("/api/notifications", headers=hdr_holder).json()["items"]
    assert len(notifs) == 1
    assert notifs[0]["event_type"] == "PRODUCT_SOLD"
    assert notifs[0]["sale_id"] == sale["id"]

    # Doble venta activa sobre el mismo producto -> 409 Conflict
    double_sale = client.post(
        "/api/sales",
        headers=hdr_a,
        json={
            "sale_code": "VNT-9002",
            "is_external_product": False,
            "product_id": prod["id"],
            "marketplace_id": mp_wallapop["id"],
            "sale_price": "40.00",
        },
    )
    assert double_sale.status_code == 409

    # Mismo (marketplace_id, sale_code) en la misma tienda -> 409 Conflict
    prod2 = client.post(
        "/api/products",
        headers=hdr_a,
        json={"code": "V-102", "name": "Camisa Rayas"},
    ).json()
    dup_code = client.post(
        "/api/sales",
        headers=hdr_a,
        json={
            "sale_code": "VNT-9001",
            "is_external_product": False,
            "product_id": prod2["id"],
            "marketplace_id": mp_vinted["id"],
            "sale_price": "19.00",
        },
    )
    assert dup_code.status_code == 409

    # Mismo sale_code en otro marketplace de la misma tienda -> permitido
    other_mp_same_code = client.post(
        "/api/sales",
        headers=hdr_a,
        json={
            "sale_code": "VNT-9001",
            "is_external_product": False,
            "product_id": prod2["id"],
            "marketplace_id": mp_wallapop["id"],
            "sale_price": "19.00",
        },
    )
    assert other_mp_same_code.status_code == 201

    # Cancelar primera venta permite registrar una nueva venta activa sobre prod1
    cancel_res = client.patch(
        f"/api/sales/{sale['id']}",
        headers=hdr_a,
        json={"status": "cancelled"},
    )
    assert cancel_res.status_code == 200
    assert cancel_res.json()["status"] == "cancelled"

    resale_res = client.post(
        "/api/sales",
        headers=hdr_a,
        json={
            "sale_code": "VNT-9003",
            "is_external_product": False,
            "product_id": prod["id"],
            "marketplace_id": mp_vinted["id"],
            "sale_price": "45.00",
        },
    )
    assert resale_res.status_code == 201

    # Aislamiento multi-tenant: Tienda B no ve las ventas de Tienda A
    assert client.get("/api/sales", headers=hdr_b).json()["total"] == 0
    assert client.get(f"/api/sales/{sale['id']}", headers=hdr_b).status_code == 404


def test_external_sale_and_private_r2_attachments_with_presigned_url_and_rbac(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner_a = _register_owner(client, "ext_sales_a@example.com", "Tienda Externa A")
    owner_b = _register_owner(client, "ext_sales_b@example.com", "Tienda Externa B")
    hdr_a = _auth_header(owner_a["tokens"]["access_token"])
    hdr_b = _auth_header(owner_b["tokens"]["access_token"])

    _, hdr_packer = _invite_and_accept(
        client,
        hdr_a,
        "ext_packer@example.com",
        "Pedro Empaquetador",
        ["fulfillment:view", "fulfillment:pack", "fulfillment:print_label"],
    )

    # Venta externa sin título ni SKU (solo para organizar etiquetas/envíos) -> permitida (201)
    minimal_ext = client.post(
        "/api/sales",
        headers=hdr_a,
        json={
            "sale_code": "EXT-MIN-001",
            "is_external_product": True,
            "marketplace_name": "Instagram",
            "sale_price": "25.00",
        },
    )
    assert minimal_ext.status_code == 201, minimal_ext.text
    assert minimal_ext.json()["is_external_product"] is True
    assert minimal_ext.json()["product_id"] is None

    # Venta externa válida sin tocar tabla products
    ext_res = client.post(
        "/api/sales",
        headers=hdr_a,
        json={
            "sale_code": "EXT-001",
            "is_external_product": True,
            "product_title_snapshot": "Bolso piel marrón fuera de catálogo",
            "marketplace_name": "Instagram",
            "sale_price": "65.00",
        },
    )
    assert ext_res.status_code == 201, ext_res.text
    ext_sale = ext_res.json()
    tenant_a_id = ext_sale["tenant_id"]
    assert ext_sale["is_external_product"] is True
    assert ext_sale["product_id"] is None
    assert client.get("/api/products", headers=hdr_a).json()["total"] == 0

    # Subir etiqueta PDF privada (shipping_label)
    pdf_res = client.post(
        f"/api/sales/{ext_sale['id']}/attachments",
        headers=hdr_a,
        data={"kind": "shipping_label"},
        files={"file": ("etiqueta_inpost.pdf", _make_pdf(), "application/pdf")},
    )
    assert pdf_res.status_code == 201, pdf_res.text
    pdf_att = pdf_res.json()
    assert pdf_att["kind"] == "shipping_label"
    assert pdf_att["mime_type"] == "application/pdf"

    # Verificar ruta estricta en BD: tenants/{tenant_id}/sales/{sale_id}/{uuid}.pdf
    db_gen = app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        att_row = db.get(SaleAttachment, pdf_att["id"])
        assert att_row is not None
        storage_key_to_check = att_row.storage_key
    finally:
        db_gen.close()
    assert storage_key_to_check.startswith(f"tenants/{tenant_a_id}/sales/{ext_sale['id']}/")
    assert storage_key_to_check.endswith(".pdf")

    # Archivo fraudulento no PDF ni imagen -> 415 Unsupported Media Type
    bad_file = client.post(
        f"/api/sales/{ext_sale['id']}/attachments",
        headers=hdr_a,
        data={"kind": "shipping_label"},
        files={"file": ("malicioso.html", b"<script>alert(1)</script>", "text/html")},
    )
    assert bad_file.status_code == 415

    # Empaquetador puede ver/imprimir la etiqueta privada y subir package_evidence, pero NO subir shipping_label
    url_local = client.get(
        f"/api/sales/{ext_sale['id']}/attachments/{pdf_att['id']}/url",
        headers=hdr_packer,
    )
    assert url_local.status_code == 200
    assert url_local.headers.get("cache-control") == "private, no-store"
    assert url_local.json()["delivery"] == "proxy"

    file_res = client.get(
        f"/api/sales/{ext_sale['id']}/attachments/{pdf_att['id']}/file",
        headers=hdr_packer,
    )
    assert file_res.status_code == 200
    assert file_res.content.startswith(b"%PDF-1.4")
    assert file_res.headers.get("x-content-type-options") == "nosniff"

    # Empaquetador sube foto de evidencia de paquete (package_evidence) -> 201
    ev_res = client.post(
        f"/api/sales/{ext_sale['id']}/attachments",
        headers=hdr_packer,
        data={"kind": "package_evidence"},
        files={"file": ("caja_cerrada.jpg", _make_jpeg(), "image/jpeg")},
    )
    assert ev_res.status_code == 201, ev_res.text

    # Empaquetador intenta subir shipping_label -> 403
    forbidden_lbl = client.post(
        f"/api/sales/{ext_sale['id']}/attachments",
        headers=hdr_packer,
        data={"kind": "shipping_label"},
        files={"file": ("otra.pdf", _make_pdf(), "application/pdf")},
    )
    assert forbidden_lbl.status_code == 403

    # Simular backend R2 para verificar Presigned URL directa
    monkeypatch.setattr(
        storage_service.storage_backend,
        "generate_presigned_get_url",
        lambda key, **kw: f"https://r2.example.invalid/{key}?X-Amz-Signature=sig123",
    )
    url_r2 = client.get(
        f"/api/sales/{ext_sale['id']}/attachments/{pdf_att['id']}/url",
        headers=hdr_packer,
    )
    assert url_r2.status_code == 200
    assert url_r2.json()["delivery"] == "presigned"
    assert "X-Amz-Signature=sig123" in url_r2.json()["url"]

    # Anti-IDOR: Tienda B recibe 404 en /url y /file
    assert (
        client.get(
            f"/api/sales/{ext_sale['id']}/attachments/{pdf_att['id']}/url",
            headers=hdr_b,
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/sales/{ext_sale['id']}/attachments/{pdf_att['id']}/file",
            headers=hdr_b,
        ).status_code
        == 404
    )

    # Borrado de adjunto elimina también el binario en disco/R2
    assert storage_service.storage_backend.resolve_local_path(storage_key_to_check) is not None
    del_att = client.delete(
        f"/api/sales/{ext_sale['id']}/attachments/{pdf_att['id']}",
        headers=hdr_a,
    )
    assert del_att.status_code == 204
    assert storage_service.storage_backend.resolve_local_path(storage_key_to_check) is None

    # Borrar espacio completo limpia ventas y adjuntos restantes sin error de FK
    assert client.delete("/api/settings/workspace", headers=hdr_a).status_code == 200


def test_alembic_migration_a2c7e5b91f04_idempotent_upgrade_and_downgrade() -> None:
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def _enable_fk(dbapi_conn, _):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    with engine.begin() as conn:
        for ddl in (
            "CREATE TABLE users (id VARCHAR(36) PRIMARY KEY, email VARCHAR(255) NOT NULL)",
            "CREATE TABLE tenants (id VARCHAR(36) PRIMARY KEY, name VARCHAR(120) NOT NULL)",
            "CREATE TABLE products (id VARCHAR(36) PRIMARY KEY, tenant_id VARCHAR(36) NOT NULL)",
            "CREATE TABLE folders (id VARCHAR(36) PRIMARY KEY, tenant_id VARCHAR(36) NOT NULL)",
            "CREATE TABLE tenant_marketplaces (id VARCHAR(36) PRIMARY KEY, tenant_id VARCHAR(36) NOT NULL)",
            """
            CREATE TABLE notifications (
                id VARCHAR(36) PRIMARY KEY,
                tenant_id VARCHAR(36) NOT NULL,
                sale_id VARCHAR(36) NULL,
                FOREIGN KEY (tenant_id) REFERENCES tenants(id) ON DELETE CASCADE
            )
            """,
        ):
            conn.execute(text(ddl))
        conn.execute(text("INSERT INTO users (id, email) VALUES ('u-1', 'a@b.com')"))
        conn.execute(text("INSERT INTO tenants (id, name) VALUES ('t-1', 'Tienda 1')"))

    mig = _load_migration_module()

    def _run_op(fn):
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                mig.op = Operations(ctx)
                fn()

    # Upgrade + idempotencia
    _run_op(mig.upgrade)
    _run_op(mig.upgrade)

    insp = sa.inspect(engine)
    assert {"sales", "sale_attachments"}.issubset(set(insp.get_table_names()))
    sale_indexes = {idx["name"] for idx in insp.get_indexes("sales")}
    assert "ix_sales_tenant_deleted_sold_at" in sale_indexes
    assert "ix_sales_tenant_seller_sold_at" in sale_indexes
    assert "ix_sales_tenant_product_status_deleted" in sale_indexes

    # Verificar FK notifications.sale_id -> sales.id ON DELETE SET NULL
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO sales (
                    id, tenant_id, sale_code, is_external_product,
                    marketplace_name_snapshot, seller_name_snapshot,
                    sale_price, currency, sold_at, status
                )
                VALUES (
                    's-1', 't-1', 'ORD-1', 1,
                    'Vinted', 'Ana',
                    20.00, 'EUR', '2026-12-29 12:00:00', 'confirmed'
                )
                """
            )
        )
        conn.execute(
            text("INSERT INTO notifications (id, tenant_id, sale_id) VALUES ('n-1', 't-1', 's-1')")
        )
        conn.execute(text("DELETE FROM sales WHERE id = 's-1'"))
        assert (
            conn.execute(text("SELECT sale_id FROM notifications WHERE id = 'n-1'")).scalar() is None
        )

    # Downgrade + re-upgrade limpio
    _run_op(mig.downgrade)
    insp_down = sa.inspect(engine)
    assert "sales" not in set(insp_down.get_table_names())
    assert "sale_attachments" not in set(insp_down.get_table_names())

    _run_op(mig.upgrade)
    assert {"sales", "sale_attachments"}.issubset(set(sa.inspect(engine).get_table_names()))


def test_quick_sale_defaults_vinted_optional_sku_auto_link_and_cover_photo(
    client: TestClient,
) -> None:
    owner = _register_owner(client, "quick_sales@example.com", "Tienda Ventas Rápidas")
    hdr = _auth_header(owner["tokens"]["access_token"])

    # 1. Crear venta mínima (solo precio): sale_code autogenerado, Vinted por defecto, fecha actual
    quick = client.post(
        "/api/sales",
        headers=hdr,
        json={
            "sale_price": "18.50",
            "shipping_label_url": "https://vinted.es/labels/quick-1.pdf",
        },
    )
    assert quick.status_code == 201, quick.text
    quick_body = quick.json()
    assert quick_body["sale_code"].startswith("VTA-")
    assert quick_body["marketplace_name_snapshot"] == "Vinted"
    assert quick_body["is_external_product"] is True
    assert quick_body["product_id"] is None
    assert quick_body["product_cover_photo_id"] is None
    assert quick_body["seller_name_snapshot"] == "Propietario"
    assert quick_body["sold_at"] is not None

    # 2. Producto en catálogo con foto de portada
    prod = client.post(
        "/api/products",
        headers=hdr,
        json={"code": "SKU-777", "name": "Sudadera Nike Gris", "base_price": "34.00"},
    ).json()
    fld = client.post(f"/api/products/{prod['id']}/folders", headers=hdr, json={}).json()
    photo = client.post(
        f"/api/folders/{fld['id']}/photos",
        headers=hdr,
        files=[("files", ("portada.jpg", _make_jpeg(), "image/jpeg"))],
    ).json()[0]

    # Lookup por SKU devuelve portada y datos antes de guardar
    lookup_hit = client.get("/api/sales/lookup-sku?sku=SKU-777", headers=hdr)
    assert lookup_hit.status_code == 200
    assert lookup_hit.json()["found"] is True
    assert lookup_hit.json()["product_id"] == prod["id"]
    assert lookup_hit.json()["cover_photo_id"] == photo["id"]
    assert lookup_hit.json()["has_active_sale"] is False

    # Registrar venta pasando solo sku + precio -> enlaza producto, marca vendido y devuelve portada
    sku_sale = client.post(
        "/api/sales",
        headers=hdr,
        json={"sku": "SKU-777", "sale_price": "32.00"},
    )
    assert sku_sale.status_code == 201, sku_sale.text
    sku_body = sku_sale.json()
    assert sku_body["is_external_product"] is False
    assert sku_body["product_id"] == prod["id"]
    assert sku_body["product_code_snapshot"] == "SKU-777"
    assert sku_body["product_title_snapshot"] == "Sudadera Nike Gris"
    assert sku_body["product_cover_photo_id"] == photo["id"]
    assert sku_body["marketplace_name_snapshot"] == "Vinted"

    # GET /api/sales también devuelve product_cover_photo_id
    listed = client.get("/api/sales", headers=hdr).json()["items"]
    matched = next(item for item in listed if item["id"] == sku_body["id"])
    assert matched["product_cover_photo_id"] == photo["id"]

    # 3. SKU que NO existe en catálogo -> se guarda sin error como venta externa
    ext_sku = client.post(
        "/api/sales",
        headers=hdr,
        json={"sku": "NO-EXISTE-99", "sale_price": "15.00"},
    )
    assert ext_sku.status_code == 201, ext_sku.text
    assert ext_sku.json()["is_external_product"] is True
    assert ext_sku.json()["product_id"] is None
    assert ext_sku.json()["product_code_snapshot"] == "NO-EXISTE-99"
    assert ext_sku.json()["product_cover_photo_id"] is None


def test_sale_excel_exported_toggle_and_migration(client: TestClient) -> None:
    owner = _register_owner(client, "excel_toggle@example.com", "Tienda Excel")
    hdr = _auth_header(owner["tokens"]["access_token"])

    created = client.post(
        "/api/sales",
        headers=hdr,
        json={"sale_price": "18.50"},
    )
    assert created.status_code == 201, created.text
    sale = created.json()
    assert sale["is_exported_excel"] is False

    toggled_on = client.post(f"/api/sales/{sale['id']}/toggle-excel", headers=hdr)
    assert toggled_on.status_code == 200, toggled_on.text
    assert toggled_on.json()["is_exported_excel"] is True

    toggled_off = client.post(f"/api/sales/{sale['id']}/toggle-excel", headers=hdr)
    assert toggled_off.status_code == 200, toggled_off.text
    assert toggled_off.json()["is_exported_excel"] is False

    patched = client.patch(
        f"/api/sales/{sale['id']}",
        headers=hdr,
        json={"is_exported_excel": True},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["is_exported_excel"] is True

    # Filtro por is_exported_excel=false / true
    assert client.get("/api/sales?is_exported_excel=true", headers=hdr).json()["total"] == 1
    assert client.get("/api/sales?is_exported_excel=false", headers=hdr).json()["total"] == 0

    # Verificación idempotente de migración Alembic c5e8a2f71d39
    mig_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "c5e8a2f71d39_add_sale_is_exported_excel.py"
    )
    spec = importlib.util.spec_from_file_location("mig_excel", mig_path)
    assert spec and spec.loader
    mig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig)

    engine = sa.create_engine("sqlite:///:memory:", future=True)
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE sales (id VARCHAR(36) PRIMARY KEY)"))
        ctx_op = MigrationContext.configure(conn)
        with Operations.context(ctx_op):
            mig.upgrade()
            mig.upgrade()  # idempotente
        cols = {c["name"] for c in sa.inspect(conn).get_columns("sales")}
        assert "is_exported_excel" in cols
        with Operations.context(ctx_op):
            mig.downgrade()
        cols_after = {c["name"] for c in sa.inspect(conn).get_columns("sales")}
        assert "is_exported_excel" not in cols_after


def test_post_shipping_lifecycle_states_and_return_restore(client: TestClient) -> None:
    owner = _register_owner(client, "lifecycle@example.com", "Tienda Ciclo")
    hdr = _auth_header(owner["tokens"]["access_token"])

    # Crear producto y venta vinculada con etiqueta
    prod = client.post(
        "/api/products",
        headers=hdr,
        json={"name": "Chaqueta Vintage", "code": "LC-001", "base_price": "35.00"},
    ).json()

    sale1 = client.post(
        "/api/sales",
        headers=hdr,
        json={
            "product_id": prod["id"],
            "sale_price": "35.00",
            "shipping_label_url": "https://labels.example.com/lc001.pdf",
        },
    )
    assert sale1.status_code == 201, sale1.text
    sale1_id = sale1.json()["id"]
    assert sale1.json()["shipment_status"] == "pending_pack"

    # Avanzar por estados post-envío: shipped -> delivered -> returning -> returned (restaurando producto)
    for st in ("shipped", "delivered", "returning"):
        res = client.patch(
            f"/api/sales/{sale1_id}",
            headers=hdr,
            json={"shipment_status": st},
        )
        assert res.status_code == 200, res.text
        assert res.json()["shipment_status"] == st

    # Marcar como devuelto y restaurar el producto a disponible
    returned = client.patch(
        f"/api/sales/{sale1_id}",
        headers=hdr,
        json={"shipment_status": "returned", "restore_product_available": True},
    )
    assert returned.status_code == 200, returned.text
    assert returned.json()["shipment_status"] == "returned"
    prod_after_return = client.get(f"/api/products/{prod['id']}", headers=hdr).json()
    assert prod_after_return["status"] == "available"

    # Filtro por grupo de devoluciones/incidencias encuentra sale1
    filtered_ret = client.get(
        "/api/sales?shipment_status=returning,returned,not_collected,lost",
        headers=hdr,
    )
    assert filtered_ret.status_code == 200
    assert filtered_ret.json()["total"] == 1
    assert filtered_ret.json()["items"][0]["id"] == sale1_id

    # Como fue devuelto, se puede volver a vender el mismo producto sin 409
    sale2 = client.post(
        "/api/sales",
        headers=hdr,
        json={"product_id": prod["id"], "sale_price": "32.00"},
    )
    assert sale2.status_code == 201, sale2.text
    sale2_id = sale2.json()["id"]

    # Marcar como extraviado (lost): el producto NO vuelve a disponible
    lost = client.patch(
        f"/api/sales/{sale2_id}",
        headers=hdr,
        json={"shipment_status": "lost", "restore_product_available": True},
    )
    assert lost.status_code == 200, lost.text
    assert lost.json()["shipment_status"] == "lost"
    prod_after_lost = client.get(f"/api/products/{prod['id']}", headers=hdr).json()
    assert prod_after_lost["status"] == "sold"

    # Marcar una venta externa como completada y filtrar por completed
    sale3 = client.post(
        "/api/sales",
        headers=hdr,
        json={"sale_price": "20.00"},
    ).json()
    comp = client.patch(
        f"/api/sales/{sale3['id']}",
        headers=hdr,
        json={"shipment_status": "completed"},
    )
    assert comp.status_code == 200
    assert comp.json()["shipment_status"] == "completed"
    only_comp = client.get("/api/sales?shipment_status=completed", headers=hdr).json()
    assert only_comp["total"] == 1
    assert only_comp["items"][0]["id"] == sale3["id"]


def test_bundle_sales_split_and_individual_pricing_and_migration(client: TestClient) -> None:
    owner = _register_owner(client, "bundles@example.com", "Tienda Lotes")
    hdr = _auth_header(owner["tokens"]["access_token"])

    # Crear 3 productos en catálogo
    p1 = client.post("/api/products", headers=hdr, json={"name": "Chaqueta Azul", "code": "LOT-1"}).json()
    p2 = client.post("/api/products", headers=hdr, json={"name": "Pantalón Beige", "code": "LOT-2"}).json()
    p3 = client.post("/api/products", headers=hdr, json={"name": "Camiseta Blanca", "code": "LOT-3"}).json()

    # 1. Crear lote de 3 prendas en modo DIVIDIR (25.00 / 3 -> 8.34, 8.33, 8.33)
    bundle_split = client.post(
        "/api/sales",
        headers=hdr,
        json={
            "price_mode": "split",
            "sale_price": "25.00",
            "shipping_label_url": "https://labels.example.com/lote1.pdf",
            "items": [
                {"sku": "LOT-1"},
                {"sku": "LOT-2"},
                {"sku": "LOT-3"},
            ],
        },
    )
    assert bundle_split.status_code == 201, bundle_split.text
    b1 = bundle_split.json()
    assert b1["is_bundle"] is True
    assert b1["sale_price"] == "25.00"
    assert len(b1["items"]) == 3
    assert [it["unit_price"] for it in b1["items"]] == ["8.34", "8.33", "8.33"]
    assert [it["product_code_snapshot"] for it in b1["items"]] == ["LOT-1", "LOT-2", "LOT-3"]

    # Los 3 productos quedaron en estado sold
    for pid in (p1["id"], p2["id"], p3["id"]):
        assert client.get(f"/api/products/{pid}", headers=hdr).json()["status"] == "sold"

    # Buscar por el 3er SKU encuentra tanto la venta como el envío
    search_sales = client.get("/api/sales?q=LOT-3", headers=hdr).json()
    assert search_sales["total"] == 1
    assert search_sales["items"][0]["id"] == b1["id"]

    queue = client.get("/api/shipments?status=pending_pack", headers=hdr).json()
    assert queue["total"] == 1
    assert queue["items"][0]["is_bundle"] is True
    assert len(queue["items"][0]["items"]) == 3

    # Intentar vender de nuevo el producto 2 del lote activo -> 409
    dup = client.post("/api/sales", headers=hdr, json={"sku": "LOT-2", "sale_price": "10.00"})
    assert dup.status_code == 409

    # Cancelar el lote restaurando disponibilidad -> los 3 productos vuelven a available
    cancelled = client.patch(
        f"/api/sales/{b1['id']}",
        headers=hdr,
        json={"status": "cancelled", "restore_product_available": True},
    )
    assert cancelled.status_code == 200, cancelled.text
    for pid in (p1["id"], p2["id"], p3["id"]):
        assert client.get(f"/api/products/{pid}", headers=hdr).json()["status"] == "available"

    # 2. Crear lote de 2 prendas en modo INDIVIDUAL (15.00 + 9.50 -> total 24.50)
    bundle_ind = client.post(
        "/api/sales",
        headers=hdr,
        json={
            "price_mode": "individual",
            "items": [
                {"sku": "LOT-1", "unit_price": "15.00"},
                {"sku": "LOT-2", "unit_price": "9.50"},
            ],
        },
    )
    assert bundle_ind.status_code == 201, bundle_ind.text
    b2 = bundle_ind.json()
    assert b2["is_bundle"] is True
    assert b2["sale_price"] == "24.50"
    assert [it["unit_price"] for it in b2["items"]] == ["15.00", "9.50"]

    # Verificación idempotente de migración Alembic d9a4c1e8b205
    mig_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "d9a4c1e8b205_create_sale_items_table.py"
    )
    spec = importlib.util.spec_from_file_location("mig_sale_items", mig_path)
    assert spec and spec.loader
    mig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig)

    engine = sa.create_engine("sqlite:///:memory:", future=True)
    with engine.begin() as conn:
        for tbl in ("tenants", "sales", "products", "folders"):
            conn.execute(sa.text(f"CREATE TABLE {tbl} (id VARCHAR(36) PRIMARY KEY)"))
        ctx_op = MigrationContext.configure(conn)
        with Operations.context(ctx_op):
            mig.upgrade()
            mig.upgrade()  # idempotente
        assert "sale_items" in sa.inspect(conn).get_table_names()
        with Operations.context(ctx_op):
            mig.downgrade()
        assert "sale_items" not in sa.inspect(conn).get_table_names()


def test_sales_seller_filter_me(client: TestClient) -> None:
    owner = _register_owner(client, "seller_filter_owner@example.com", "Tienda Filtro Vendedor")
    owner_hdr = _auth_header(owner["tokens"]["access_token"])

    member, member_hdr = _invite_and_accept(
        client, owner_hdr, "seller_filter_ana@example.com", "Ana", ["sales:view", "sales:create"]
    )

    s1 = client.post("/api/sales", headers=owner_hdr, json={"sale_price": "10.00"})
    assert s1.status_code == 201, s1.text
    s2 = client.post("/api/sales", headers=member_hdr, json={"sale_price": "20.00"})
    assert s2.status_code == 201, s2.text

    # 'me' resuelve al usuario autenticado: cada uno ve solo sus ventas
    mine_owner = client.get("/api/sales?seller_user_id=me", headers=owner_hdr).json()
    owner_ids = {i["id"] for i in mine_owner["items"]}
    assert s1.json()["id"] in owner_ids
    assert s2.json()["id"] not in owner_ids

    mine_ana = client.get("/api/sales?seller_user_id=me", headers=member_hdr).json()
    ana_ids = {i["id"] for i in mine_ana["items"]}
    assert s2.json()["id"] in ana_ids
    assert s1.json()["id"] not in ana_ids

    # Por user_id explícito también funciona
    by_member_id = client.get(
        f"/api/sales?seller_user_id={member['user']['id']}", headers=owner_hdr
    ).json()
    assert {i["id"] for i in by_member_id["items"]} == {s2.json()["id"]}
