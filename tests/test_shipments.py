import importlib.util
import io
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient
from PIL import Image
import sqlalchemy as sa
from sqlalchemy import create_engine, event, text

from app.core.events import ShipmentPacked, ShipmentShipped, event_bus


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _make_jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (200, 250), (60, 140, 220)).save(buf, format="JPEG")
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
        / "b4d9f1a63e28_create_shipments_table.py"
    )
    spec = importlib.util.spec_from_file_location("mig_b4d9f1a63e28", mig_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_end_to_end_catalog_and_external_sales_to_fulfillment_queue(client: TestClient) -> None:
    owner_a = _register_owner(client, "ship_owner_a@example.com", "Tienda Envíos A")
    owner_b = _register_owner(client, "ship_owner_b@example.com", "Tienda Envíos B")
    hdr_a = _auth_header(owner_a["tokens"]["access_token"])
    hdr_b = _auth_header(owner_b["tokens"]["access_token"])

    # Empaquetador puro (sin catalog:view) + Vendedor
    _, hdr_packer = _invite_and_accept(
        client,
        hdr_a,
        "ship_packer@example.com",
        "Carlos Empaquetador",
        ["fulfillment:view", "fulfillment:pack", "fulfillment:print_label"],
    )
    _, hdr_seller = _invite_and_accept(
        client,
        hdr_a,
        "ship_seller@example.com",
        "Laura Vendedora",
        ["catalog:view", "catalog:take", "sales:view", "sales:create"],
    )

    # Configurar marketplace y carrier con tracking_url_template
    mp = client.post(
        "/api/marketplaces",
        headers=hdr_a,
        json={"name": "Vinted", "code": "vinted"},
    ).json()
    carrier = client.post(
        "/api/carriers",
        headers=hdr_a,
        json={
            "name": "InPost",
            "code": "inpost",
            "tracking_url_template": "https://inpost.es/track?n={tracking_number}",
        },
    ).json()

    # 1. Producto con foto de portada en Carpeta 1
    prod = client.post(
        "/api/products",
        headers=hdr_a,
        json={"code": "SHP-100", "name": "Abrigo Lana Gris"},
    ).json()
    fld = client.post(f"/api/products/{prod['id']}/folders", headers=hdr_a, json={}).json()
    up_photo = client.post(
        f"/api/folders/{fld['id']}/photos",
        headers=hdr_a,
        files=[("files", ("portada.jpg", _make_jpeg(), "image/jpeg"))],
    )
    assert up_photo.status_code == 201
    cover_photo_id = up_photo.json()[0]["id"]

    # Vendedora registra la venta de catálogo CON URL de etiqueta -> marca vendido y activa pending_pack
    sale_cat = client.post(
        "/api/sales",
        headers=hdr_seller,
        json={
            "sale_code": "VNT-501",
            "is_external_product": False,
            "product_id": prod["id"],
            "folder_id": fld["id"],
            "marketplace_id": mp["id"],
            "sale_price": "55.00",
            "shipping_label_url": "https://vinted.es/labels/vnt-501.pdf",
            "notes": "Incluir bolsa protectora",
        },
    )
    assert sale_cat.status_code == 201, sale_cat.text
    sale_cat_body = sale_cat.json()
    assert sale_cat_body["shipment_id"] is not None
    assert sale_cat_body["shipment_status"] == "pending_pack"

    # 2. Venta externa SIN URL de etiqueta inicialmente -> queda en awaiting_label (no ensucia pending_pack)
    sale_ext = client.post(
        "/api/sales",
        headers=hdr_seller,
        json={
            "sale_code": "EXT-502",
            "is_external_product": True,
            "product_title_snapshot": "Zapatillas Runner 42",
            "marketplace_name": "Wallapop",
            "sale_price": "38.00",
        },
    ).json()
    assert sale_ext["shipment_status"] == "awaiting_label"
    assert client.get("/api/shipments?status=pending_pack", headers=hdr_packer).json()["total"] == 1

    # Al subir la etiqueta PDF privada -> se activa automáticamente en pending_pack
    lbl_att = client.post(
        f"/api/sales/{sale_ext['id']}/attachments",
        headers=hdr_seller,
        data={"kind": "shipping_label"},
        files={"file": ("etiqueta_ext.pdf", _make_pdf(), "application/pdf")},
    ).json()
    assert client.get("/api/products", headers=hdr_a).json()["total"] == 1

    # 3. Empaquetador consulta la cola (más recientes primero)
    queue_res = client.get("/api/shipments?status=pending_pack", headers=hdr_packer)
    assert queue_res.status_code == 200
    queue = queue_res.json()
    assert queue["total"] == 2
    assert queue["counts_by_status"]["pending_pack"] == 2
    # Orden más reciente primero (DESC): primero EXT-502, luego VNT-501
    assert [i["sale_code"] for i in queue["items"]] == ["EXT-502", "VNT-501"]

    ship_ext = queue["items"][0]
    ship_cat = queue["items"][1]
    assert ship_cat["product_cover_photo_id"] == cover_photo_id
    assert ship_ext["product_cover_photo_id"] is None
    assert len(ship_ext["attachments"]) == 1
    assert ship_ext["attachments"][0]["id"] == lbl_att["id"]

    # Empaquetador puro puede cargar la miniatura de portada de la prenda para verla en su cola
    cover_url_res = client.get(
        f"/api/photos/{cover_photo_id}/url?variant=thumb",
        headers=hdr_packer,
    )
    assert cover_url_res.status_code == 200

    # Empaquetador imprime la etiqueta privada de la venta externa -> registra label_printed_at
    printed = client.post(
        f"/api/shipments/{ship_ext['id']}/label-printed",
        headers=hdr_packer,
    )
    assert printed.status_code == 200
    assert printed.json()["label_printed_at"] is not None

    # 4. Empaquetador añade notas, carrier, tracking y avanza a packed y shipped en 1 toque
    packed_events: list[ShipmentPacked] = []
    shipped_events: list[ShipmentShipped] = []
    event_bus.subscribe(ShipmentPacked, packed_events.append)
    event_bus.subscribe(ShipmentShipped, shipped_events.append)
    try:
        upd_packed = client.patch(
            f"/api/shipments/{ship_cat['id']}",
            headers=hdr_packer,
            json={
                "status": "packed",
                "carrier_id": carrier["id"],
                "tracking_number": "INP-998877",
                "packer_notes": "Caja reforzada lista",
            },
        )
        assert upd_packed.status_code == 200, upd_packed.text
        body_packed = upd_packed.json()
        assert body_packed["status"] == "packed"
        assert body_packed["packed_at"] is not None
        assert body_packed["packed_by_name"] == "Carlos Empaquetador"
        assert body_packed["carrier_name"] == "InPost"
        assert body_packed["tracking_url"] == "https://inpost.es/track?n=INP-998877"
        assert body_packed["packer_notes"] == "Caja reforzada lista"

        upd_shipped = client.patch(
            f"/api/shipments/{ship_cat['id']}",
            headers=hdr_packer,
            json={"status": "shipped"},
        )
        assert upd_shipped.status_code == 200
        assert upd_shipped.json()["status"] == "shipped"
        assert upd_shipped.json()["shipped_at"] is not None
    finally:
        event_bus.clear_subscribers()

    assert len(packed_events) == 1
    assert packed_events[0].shipment_id == ship_cat["id"]
    assert len(shipped_events) == 1
    assert shipped_events[0].tracking_number == "INP-998877"

    # Vendedora recibió notificaciones de empaquetado y envío vinculadas a sale_id y shipment_id
    seller_notifs = client.get("/api/notifications", headers=hdr_seller).json()["items"]
    ev_types = {n["event_type"] for n in seller_notifs}
    assert {"SHIPMENT_PACKED", "SHIPMENT_SHIPPED"}.issubset(ev_types)
    for n in seller_notifs:
        if n["event_type"] in {"SHIPMENT_PACKED", "SHIPMENT_SHIPPED"}:
            assert n["shipment_id"] == ship_cat["id"]
            assert n["sale_id"] == sale_cat_body["id"]

    # Cancelar venta externa cancela automáticamente su shipment aún pendiente
    assert (
        client.patch(
            f"/api/sales/{sale_ext['id']}",
            headers=hdr_a,
            json={"status": "cancelled"},
        ).status_code
        == 200
    )
    ship_ext_after = client.get(f"/api/shipments/{ship_ext['id']}", headers=hdr_packer).json()
    assert ship_ext_after["status"] == "cancelled"

    # Anti-IDOR: Tienda B recibe 404 en el envío de Tienda A
    assert client.get(f"/api/shipments/{ship_cat['id']}", headers=hdr_b).status_code == 404
    assert (
        client.patch(
            f"/api/shipments/{ship_cat['id']}",
            headers=hdr_b,
            json={"status": "issue"},
        ).status_code
        == 404
    )

    # Borrado de espacio completo limpia shipments sin errores de FK
    assert client.delete("/api/settings/workspace", headers=hdr_a).status_code == 200


def test_alembic_migration_b4d9f1a63e28_backfill_fk_and_downgrade() -> None:
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def _enable_fk(dbapi_conn, _):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    with engine.begin() as conn:
        for ddl in (
            "CREATE TABLE users (id VARCHAR(36) PRIMARY KEY)",
            "CREATE TABLE tenants (id VARCHAR(36) PRIMARY KEY)",
            "CREATE TABLE tenant_carriers (id VARCHAR(36) PRIMARY KEY, tenant_id VARCHAR(36) NOT NULL)",
            """
            CREATE TABLE sales (
                id VARCHAR(36) PRIMARY KEY,
                tenant_id VARCHAR(36) NOT NULL,
                status VARCHAR(24) NOT NULL,
                deleted_at DATETIME NULL,
                FOREIGN KEY (tenant_id) REFERENCES tenants(id) ON DELETE CASCADE
            )
            """,
            """
            CREATE TABLE notifications (
                id VARCHAR(36) PRIMARY KEY,
                tenant_id VARCHAR(36) NOT NULL,
                shipment_id VARCHAR(36) NULL,
                FOREIGN KEY (tenant_id) REFERENCES tenants(id) ON DELETE CASCADE
            )
            """,
        ):
            conn.execute(text(ddl))
        conn.execute(text("INSERT INTO tenants (id) VALUES ('t-1')"))
        conn.execute(
            text("INSERT INTO sales (id, tenant_id, status, deleted_at) VALUES ('s-1', 't-1', 'confirmed', NULL)")
        )
        conn.execute(
            text("INSERT INTO sales (id, tenant_id, status, deleted_at) VALUES ('s-2', 't-1', 'cancelled', NULL)")
        )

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
    assert "shipments" in set(insp.get_table_names())
    indexes = {idx["name"] for idx in insp.get_indexes("shipments")}
    assert "ix_shipments_tenant_status_created_at" in indexes

    # Backfill creó 2 filas 1:1 con estado correcto
    with engine.begin() as conn:
        rows = dict(conn.execute(text("SELECT sale_id, status FROM shipments")).fetchall())
        assert rows == {"s-1": "pending_pack", "s-2": "cancelled"}

        sh_id = conn.execute(text("SELECT id FROM shipments WHERE sale_id = 's-1'")).scalar()
        conn.execute(
            text("INSERT INTO notifications (id, tenant_id, shipment_id) VALUES ('n-1', 't-1', :sid)"),
            {"sid": sh_id},
        )
        # Borrar venta -> borra shipment (CASCADE) -> pone notifications.shipment_id = NULL (SET NULL)
        conn.execute(text("DELETE FROM sales WHERE id = 's-1'"))
        assert (
            conn.execute(text("SELECT COUNT(*) FROM shipments WHERE sale_id = 's-1'")).scalar() == 0
        )
        assert (
            conn.execute(text("SELECT shipment_id FROM notifications WHERE id = 'n-1'")).scalar()
            is None
        )

    # Downgrade + re-upgrade limpio
    _run_op(mig.downgrade)
    assert "shipments" not in set(sa.inspect(engine).get_table_names())
    _run_op(mig.upgrade)
    assert "shipments" in set(sa.inspect(engine).get_table_names())


def test_reverting_product_from_sold_to_available_removes_active_sale_and_shipment(
    client: TestClient,
) -> None:
    owner = _register_owner(client, "revert_sold@example.com", "Tienda Revertir Venta")
    hdr = _auth_header(owner["tokens"]["access_token"])

    prod = client.post(
        "/api/products",
        headers=hdr,
        json={"code": "REV-01", "name": "Chaqueta Roja", "base_price": "40.00"},
    ).json()

    # Registrar venta con etiqueta -> marca producto vendido, aparece en Ventas y en Empaquetado
    sale_res = client.post(
        "/api/sales",
        headers=hdr,
        json={
            "sku": "REV-01",
            "sale_price": "40.00",
            "shipping_label_url": "https://vinted.es/labels/rev-01.pdf",
        },
    )
    assert sale_res.status_code == 201, sale_res.text
    assert client.get("/api/products/" + prod["id"], headers=hdr).json()["status"] == "sold"
    assert client.get("/api/sales", headers=hdr).json()["total"] == 1
    assert client.get("/api/shipments?status=pending_pack", headers=hdr).json()["total"] == 1

    # Devolver el producto a disponible -> debe retirar venta activa y envío pendiente
    revert_res = client.post(
        f"/api/products/{prod['id']}/status",
        headers=hdr,
        json={"status": "available"},
    )
    assert revert_res.status_code == 200, revert_res.text
    assert revert_res.json()["status"] == "available"
    assert client.get("/api/sales", headers=hdr).json()["total"] == 0
    assert client.get("/api/shipments?status=pending_pack", headers=hdr).json()["total"] == 0
    assert client.get("/api/shipments", headers=hdr).json()["total"] == 0

    # Permite volver a vender el mismo producto sin error 409
    resale_res = client.post(
        "/api/sales",
        headers=hdr,
        json={
            "sku": "REV-01",
            "sale_price": "42.00",
            "shipping_label_url": "https://vinted.es/labels/rev-01-b.pdf",
        },
    )
    assert resale_res.status_code == 201, resale_res.text
    assert client.get("/api/sales", headers=hdr).json()["total"] == 1


def test_cancelling_or_deleting_unshipped_sale_restores_product_available_but_shipped_stays_sold(
    client: TestClient,
) -> None:
    owner = _register_owner(client, "restore_avail@example.com", "Tienda Restaurar Stock")
    hdr = _auth_header(owner["tokens"]["access_token"])

    # 1) Eliminar venta sin enviar -> producto vuelve a available
    p1 = client.post(
        "/api/products",
        headers=hdr,
        json={"code": "DEL-01", "name": "Sudadera Gris", "base_price": "25.00"},
    ).json()
    s1 = client.post(
        "/api/sales",
        headers=hdr,
        json={
            "sku": "DEL-01",
            "sale_price": "25.00",
            "shipping_label_url": "https://vinted.es/labels/del-01.pdf",
        },
    ).json()
    assert client.get(f"/api/products/{p1['id']}", headers=hdr).json()["status"] == "sold"
    del_res = client.delete(f"/api/sales/{s1['id']}", headers=hdr)
    assert del_res.status_code == 204
    assert client.get(f"/api/products/{p1['id']}", headers=hdr).json()["status"] == "available"
    assert client.get("/api/shipments?status=pending_pack", headers=hdr).json()["total"] == 0

    # 2) Cancelar venta sin enviar -> producto vuelve a available
    p2 = client.post(
        "/api/products",
        headers=hdr,
        json={"code": "CAN-01", "name": "Pantalón Cargo", "base_price": "30.00"},
    ).json()
    s2 = client.post(
        "/api/sales",
        headers=hdr,
        json={"sku": "CAN-01", "sale_price": "30.00"},
    ).json()
    assert client.get(f"/api/products/{p2['id']}", headers=hdr).json()["status"] == "sold"
    can_res = client.patch(
        f"/api/sales/{s2['id']}",
        headers=hdr,
        json={"status": "cancelled"},
    )
    assert can_res.status_code == 200
    assert client.get(f"/api/products/{p2['id']}", headers=hdr).json()["status"] == "available"

    # 3) Eliminar venta YA enviada (shipped) -> producto se mantiene en sold
    p3 = client.post(
        "/api/products",
        headers=hdr,
        json={"code": "SHP-01", "name": "Abrigo Lana", "base_price": "60.00"},
    ).json()
    s3 = client.post(
        "/api/sales",
        headers=hdr,
        json={
            "sku": "SHP-01",
            "sale_price": "60.00",
            "shipping_label_url": "https://vinted.es/labels/shp-01.pdf",
        },
    ).json()
    ship_id = s3["shipment_id"]
    assert (
        client.patch(
            f"/api/shipments/{ship_id}",
            headers=hdr,
            json={"status": "shipped"},
        ).status_code
        == 200
    )
    assert client.delete(f"/api/sales/{s3['id']}", headers=hdr).status_code == 204
    assert client.get(f"/api/products/{p3['id']}", headers=hdr).json()["status"] == "sold"
