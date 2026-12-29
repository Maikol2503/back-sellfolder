import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient
import sqlalchemy as sa
from sqlalchemy import create_engine, event, text

from app.services.commerce_masters_service import build_tracking_url


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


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
    scopes: list[str],
) -> dict[str, str]:
    inv_res = client.post(
        "/api/team/invitations",
        headers=owner_hdr,
        json={
            "label": f"Invite {email}",
            "invited_email": email,
            "scopes": scopes,
            "max_uses": 1,
        },
    )
    assert inv_res.status_code == 201, inv_res.text
    token = inv_res.json()["invite_token"]

    acc_res = client.post(
        "/api/team/invitations/accept-register",
        json={
            "token": token,
            "email": email,
            "password": "Password123",
            "full_name": "Miembro",
        },
    )
    assert acc_res.status_code in (200, 201), acc_res.text
    return _auth_header(acc_res.json()["tokens"]["access_token"])


def _load_migration_module():
    mig_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "f1b8c4e29a73_create_tenant_marketplaces_and_carriers.py"
    )
    spec = importlib.util.spec_from_file_location("mig_f1b8c4e29a73", mig_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_marketplaces_and_carriers_crud_validation_and_isolation(client: TestClient) -> None:
    owner_a = _register_owner(client, "masters_a@example.com", "Tienda Maestros A")
    owner_b = _register_owner(client, "masters_b@example.com", "Tienda Maestros B")
    hdr_a = _auth_header(owner_a["tokens"]["access_token"])
    hdr_b = _auth_header(owner_b["tokens"]["access_token"])

    # Empieza vacío por defecto
    assert client.get("/api/marketplaces", headers=hdr_a).json() == {"items": [], "total": 0}
    assert client.get("/api/carriers", headers=hdr_a).json() == {"items": [], "total": 0}

    # Crear marketplace con código autogenerado desde nombre con acentos
    mp_res = client.post(
        "/api/marketplaces",
        headers=hdr_a,
        json={
            "name": "Tienda Física Centro",
            "color_hex": "#09b1ba",
            "default_commission_pct": "5.50",
        },
    )
    assert mp_res.status_code == 201, mp_res.text
    mp = mp_res.json()
    assert mp["code"] == "tienda_fisica_centro"
    assert mp["color_hex"] == "#09B1BA"
    assert mp["default_commission_pct"] == "5.50"
    assert mp["is_active"] is True

    # Duplicado en la misma tienda -> 409
    dup_mp = client.post(
        "/api/marketplaces",
        headers=hdr_a,
        json={"name": "Otro", "code": "tienda_fisica_centro"},
    )
    assert dup_mp.status_code == 409

    # Mismo código en Tienda B -> permitido (UNIQUE por tenant_id + code)
    mp_b = client.post(
        "/api/marketplaces",
        headers=hdr_b,
        json={"name": "Tienda Física", "code": "tienda_fisica_centro"},
    )
    assert mp_b.status_code == 201

    # Validaciones de esquema
    assert (
        client.post(
            "/api/marketplaces",
            headers=hdr_a,
            json={"name": "Malo", "color_hex": "red"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/marketplaces",
            headers=hdr_a,
            json={"name": "Malo2", "default_commission_pct": "150.00"},
        ).status_code
        == 422
    )

    # Crear transportista + validación anti-XSS en tracking_url_template
    bad_carrier = client.post(
        "/api/carriers",
        headers=hdr_a,
        json={
            "name": "XSS Carrier",
            "tracking_url_template": "javascript:alert(1)",
        },
    )
    assert bad_carrier.status_code == 422

    car_res = client.post(
        "/api/carriers",
        headers=hdr_a,
        json={
            "name": "InPost Locker",
            "tracking_url_template": "https://inpost.es/track?n={tracking_number}",
        },
    )
    assert car_res.status_code == 201, car_res.text
    carrier = car_res.json()
    assert carrier["code"] == "inpost_locker"
    assert (
        build_tracking_url(carrier["tracking_url_template"], "ES 1234/56")
        == "https://inpost.es/track?n=ES%201234%2F56"
    )

    # Aislamiento multi-tenant (anti-IDOR)
    assert (
        client.patch(
            f"/api/marketplaces/{mp['id']}",
            headers=hdr_b,
            json={"name": "Hackeado"},
        ).status_code
        == 404
    )
    assert client.delete(f"/api/carriers/{carrier['id']}", headers=hdr_b).status_code == 404

    # Desactivar y filtrar only_active
    upd_mp = client.patch(
        f"/api/marketplaces/{mp['id']}",
        headers=hdr_a,
        json={"is_active": False, "default_commission_pct": "0.00"},
    )
    assert upd_mp.status_code == 200
    assert upd_mp.json()["is_active"] is False
    assert client.get("/api/marketplaces?only_active=true", headers=hdr_a).json()["total"] == 0
    assert client.get("/api/marketplaces", headers=hdr_a).json()["total"] == 1

    upd_car = client.patch(
        f"/api/carriers/{carrier['id']}",
        headers=hdr_a,
        json={"is_active": False, "tracking_url_template": ""},
    )
    assert upd_car.status_code == 200
    assert upd_car.json()["tracking_url_template"] is None
    assert client.get("/api/carriers?only_active=true", headers=hdr_a).json()["total"] == 0

    # Seed defaults idempotente
    seeded_mp_1 = client.post("/api/marketplaces/seed-defaults", headers=hdr_a)
    assert seeded_mp_1.status_code == 200
    count_after_seed = seeded_mp_1.json()["total"]
    assert count_after_seed == 7  # 1 custom + 6 presets
    seeded_mp_2 = client.post("/api/marketplaces/seed-defaults", headers=hdr_a)
    assert seeded_mp_2.json()["total"] == count_after_seed

    seeded_car_1 = client.post("/api/carriers/seed-defaults", headers=hdr_a)
    assert seeded_car_1.status_code == 200
    assert seeded_car_1.json()["total"] == 6  # 1 custom + 5 presets
    assert client.post("/api/carriers/seed-defaults", headers=hdr_a).json()["total"] == 6

    # Borrado definitivo de marketplace y carrier
    assert client.delete(f"/api/marketplaces/{mp['id']}", headers=hdr_a).status_code == 204
    assert client.delete(f"/api/carriers/{carrier['id']}", headers=hdr_a).status_code == 204

    # Borrado completo del espacio limpia ambas tablas sin error de FK
    del_ws = client.delete("/api/settings/workspace", headers=hdr_a)
    assert del_ws.status_code == 200, del_ws.text


def test_marketplaces_and_carriers_rbac_permissions(client: TestClient) -> None:
    owner = _register_owner(client, "masters_rbac_owner@example.com", "Tienda RBAC Maestros")
    owner_hdr = _auth_header(owner["tokens"]["access_token"])

    client.post("/api/marketplaces/seed-defaults", headers=owner_hdr)
    client.post("/api/carriers/seed-defaults", headers=owner_hdr)

    seller_hdr = _invite_and_accept(
        client,
        owner_hdr,
        "masters_seller@example.com",
        ["catalog:view", "catalog:take", "sales:view", "sales:create"],
    )
    packer_hdr = _invite_and_accept(
        client,
        owner_hdr,
        "masters_packer@example.com",
        ["fulfillment:view", "fulfillment:pack", "fulfillment:print_label"],
    )
    creator_hdr = _invite_and_accept(
        client,
        owner_hdr,
        "masters_creator@example.com",
        ["catalog:view", "catalog:create", "catalog:edit"],
    )
    manager_hdr = _invite_and_accept(
        client,
        owner_hdr,
        "masters_manager@example.com",
        ["sales:view", "sales:manage"],
    )

    # Vendedor y empaquetador pueden leer marketplaces y carriers, pero no modificarlos
    for hdr in (seller_hdr, packer_hdr):
        assert client.get("/api/marketplaces", headers=hdr).status_code == 200
        assert client.get("/api/carriers", headers=hdr).status_code == 200
        assert (
            client.post("/api/marketplaces", headers=hdr, json={"name": "eBay"}).status_code == 403
        )
        assert client.post("/api/carriers", headers=hdr, json={"name": "DHL"}).status_code == 403

    # Creador (solo catalog:*) no tiene acceso a módulos de ventas/envíos
    assert client.get("/api/marketplaces", headers=creator_hdr).status_code == 403
    assert client.get("/api/carriers", headers=creator_hdr).status_code == 403

    # Manager con sales:manage sí puede crear y borrar
    c_mp = client.post("/api/marketplaces", headers=manager_hdr, json={"name": "eBay"})
    assert c_mp.status_code == 201
    c_car = client.post("/api/carriers", headers=manager_hdr, json={"name": "DHL"})
    assert c_car.status_code == 201
    assert client.delete(f"/api/marketplaces/{c_mp.json()['id']}", headers=manager_hdr).status_code == 204
    assert client.delete(f"/api/carriers/{c_car.json()['id']}", headers=manager_hdr).status_code == 204


def test_alembic_migration_f1b8c4e29a73_idempotent_upgrade_and_downgrade() -> None:
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def _enable_fk(dbapi_conn, _):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE tenants (
                    id VARCHAR(36) PRIMARY KEY,
                    name VARCHAR(120) NOT NULL
                )
                """
            )
        )
        conn.execute(text("INSERT INTO tenants (id, name) VALUES ('t-1', 'Tienda 1')"))

    mig = _load_migration_module()

    def _run_op(fn):
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                mig.op = Operations(ctx)
                fn()

    # Upgrade + idempotencia al repetir upgrade
    _run_op(mig.upgrade)
    _run_op(mig.upgrade)

    insp = sa.inspect(engine)
    tables = set(insp.get_table_names())
    assert {"tenant_marketplaces", "tenant_carriers"}.issubset(tables)

    mp_cols = {c["name"] for c in insp.get_columns("tenant_marketplaces")}
    assert {
        "id",
        "tenant_id",
        "name",
        "code",
        "color_hex",
        "default_commission_pct",
        "is_active",
        "created_at",
        "updated_at",
    }.issubset(mp_cols)

    car_cols = {c["name"] for c in insp.get_columns("tenant_carriers")}
    assert {
        "id",
        "tenant_id",
        "name",
        "code",
        "tracking_url_template",
        "is_active",
        "created_at",
        "updated_at",
    }.issubset(car_cols)

    mp_indexes = {idx["name"] for idx in insp.get_indexes("tenant_marketplaces")}
    assert "ix_tenant_marketplaces_tenant_active_name" in mp_indexes
    car_indexes = {idx["name"] for idx in insp.get_indexes("tenant_carriers")}
    assert "ix_tenant_carriers_tenant_active_name" in car_indexes

    # Verificar ON DELETE CASCADE al borrar tenant
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO tenant_marketplaces (id, tenant_id, name, code, default_commission_pct, is_active)
                VALUES ('m-1', 't-1', 'Vinted', 'vinted', 0.00, 1)
                """
            )
        )
        conn.execute(
            text(
                """
                INSERT INTO tenant_carriers (id, tenant_id, name, code, is_active)
                VALUES ('c-1', 't-1', 'InPost', 'inpost', 1)
                """
            )
        )
        conn.execute(text("DELETE FROM tenants WHERE id = 't-1'"))
        assert conn.execute(text("SELECT COUNT(*) FROM tenant_marketplaces")).scalar() == 0
        assert conn.execute(text("SELECT COUNT(*) FROM tenant_carriers")).scalar() == 0

    # Downgrade + re-upgrade limpio
    _run_op(mig.downgrade)
    insp_after_down = sa.inspect(engine)
    assert "tenant_marketplaces" not in set(insp_after_down.get_table_names())
    assert "tenant_carriers" not in set(insp_after_down.get_table_names())

    _run_op(mig.upgrade)
    insp_after_reup = sa.inspect(engine)
    assert {"tenant_marketplaces", "tenant_carriers"}.issubset(
        set(insp_after_reup.get_table_names())
    )
