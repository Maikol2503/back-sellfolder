import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text

from app.core.permissions import ALL_PERMISSION_CODES


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _load_migration(filename: str, mod_name: str):
    mig_path = Path(__file__).resolve().parents[1] / "alembic" / "versions" / filename
    spec = importlib.util.spec_from_file_location(mod_name, mig_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_rbac_scopes_enforcement_packer_gets_403_on_catalog_and_owner_has_all(
    client: TestClient,
) -> None:
    # 1. Propietario recibe los 12 scopes completos automáticamente y plantillas de rol
    owner = client.post(
        "/api/auth/register",
        json={
            "email": "rbac_boss@example.com",
            "password": "Password123",
            "full_name": "Maikol",
            "store_name": "Tienda RBAC Live",
        },
    ).json()
    assert set(owner["permissions"]["scopes"]) == set(ALL_PERMISSION_CODES)
    hdr_owner = _auth_header(owner["tokens"]["access_token"])

    # Consultar catálogo RBAC y plantillas de rol (/api/team/rbac)
    rbac_meta = client.get("/api/team/rbac", headers=hdr_owner)
    assert rbac_meta.status_code == 200
    meta_body = rbac_meta.json()
    assert len(meta_body["permissions"]) == 12
    roles_by_code = {r["code"]: r for r in meta_body["roles"]}
    assert set(roles_by_code.keys()) == {"seller", "creator", "packer"}
    assert set(roles_by_code["packer"]["scopes"]) == {
        "fulfillment:view",
        "fulfillment:pack",
        "fulfillment:print_label",
    }

    # Dueño crea producto de prueba
    prod = client.post(
        "/api/products",
        headers=hdr_owner,
        json={"code": "PACK-1", "name": "Chaqueta"},
    ).json()

    # 2. Invitar a un Empaquetador con SOLO fulfillment:view y fulfillment:pack
    inv_packer = client.post(
        "/api/team/invitations",
        headers=hdr_owner,
        json={
            "label": "Empaquetador",
            "invited_email": "packer@example.com",
            "scopes": ["fulfillment:view", "fulfillment:pack"],
        },
    )
    assert inv_packer.status_code == 201
    inv_body = inv_packer.json()
    assert inv_body["invitation"]["scopes"] == ["fulfillment:view", "fulfillment:pack"]
    assert inv_body["invitation"]["can_view"] is False
    assert inv_body["invitation"]["can_edit"] is False
    assert inv_body["invitation"]["can_delete"] is False

    packer = client.post(
        "/api/team/invitations/accept-register",
        json={
            "token": inv_body["invite_token"],
            "email": "packer@example.com",
            "password": "Password123",
            "full_name": "Pedro Packer",
        },
    ).json()
    assert packer["permissions"]["is_owner"] is False
    assert packer["permissions"]["scopes"] == ["fulfillment:view", "fulfillment:pack"]
    hdr_packer = _auth_header(packer["tokens"]["access_token"])

    # Verificar /api/auth/me conserva scopes exactos
    me_packer = client.get("/api/auth/me", headers=hdr_packer).json()
    assert me_packer["permissions"]["scopes"] == ["fulfillment:view", "fulfillment:pack"]

    # Criterio de verificación Bloque 2:
    # Un miembro con solo fulfillment:view y fulfillment:pack recibe 403 en catálogo (ver, crear, editar, borrar)
    assert client.get("/api/products", headers=hdr_packer).status_code == 403
    assert client.post("/api/products", headers=hdr_packer, json={"code": "X"}).status_code == 403
    assert (
        client.patch(
            f"/api/products/{prod['id']}",
            headers=hdr_packer,
            json={"name": "Hackeado"},
        ).status_code
        == 403
    )
    assert client.delete(f"/api/products/{prod['id']}", headers=hdr_packer).status_code == 403
    assert client.get("/api/team/rbac", headers=hdr_packer).status_code == 403

    # 3. Validación de consistencia por módulo: fulfillment:pack sin fulfillment:view -> 400
    bad_inv = client.post(
        "/api/team/invitations",
        headers=hdr_owner,
        json={
            "label": "Mal",
            "invited_email": "bad_scope@example.com",
            "scopes": ["fulfillment:pack"],
        },
    )
    assert bad_inv.status_code == 400

    # 4. Aplicar plantilla Creador al empaquetador vía PATCH scopes -> ahora SÍ puede editar catálogo
    members = client.get("/api/team/members", headers=hdr_owner).json()["items"]
    packer_member = next(m for m in members if m["user"]["email"] == "packer@example.com")

    upd = client.patch(
        f"/api/team/members/{packer_member['id']}",
        headers=hdr_owner,
        json={"scopes": roles_by_code["creator"]["scopes"]},
    )
    assert upd.status_code == 200
    assert set(upd.json()["scopes"]) == set(roles_by_code["creator"]["scopes"])
    assert upd.json()["can_edit"] is True
    assert upd.json()["can_delete"] is True

    edit_ok = client.patch(
        f"/api/products/{prod['id']}",
        headers=hdr_packer,
        json={"name": "Chaqueta Editada"},
    )
    assert edit_ok.status_code == 200
    assert edit_ok.json()["name"] == "Chaqueta Editada"


def test_alembic_backfill_a9e4c7f12b60_migrates_existing_booleans_without_loss(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "rbac_backfill.sqlite"
    engine = create_engine(f"sqlite:///{db_file}")

    @event.listens_for(engine, "connect")
    def _enable_fk(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE users (id VARCHAR(36) PRIMARY KEY)"))
        conn.execute(
            text(
                "CREATE TABLE tenants ("
                "id VARCHAR(36) PRIMARY KEY, "
                "owner_id VARCHAR(36) NOT NULL, "
                "FOREIGN KEY(owner_id) REFERENCES users(id))"
            )
        )
        conn.execute(
            text(
                "CREATE TABLE tenant_members ("
                "id VARCHAR(36) PRIMARY KEY, "
                "tenant_id VARCHAR(36) NOT NULL, "
                "user_id VARCHAR(36) NOT NULL, "
                "is_owner BOOLEAN NOT NULL, "
                "can_view BOOLEAN NOT NULL, "
                "can_take BOOLEAN NOT NULL, "
                "can_delete BOOLEAN NOT NULL, "
                "can_create BOOLEAN NOT NULL, "
                "can_edit BOOLEAN NOT NULL, "
                "can_manage_team BOOLEAN NOT NULL, "
                "FOREIGN KEY(tenant_id) REFERENCES tenants(id) ON DELETE CASCADE)"
            )
        )
        conn.execute(
            text(
                "CREATE TABLE tenant_invitations ("
                "id VARCHAR(36) PRIMARY KEY, "
                "tenant_id VARCHAR(36) NOT NULL, "
                "can_view BOOLEAN NOT NULL, "
                "can_take BOOLEAN NOT NULL, "
                "can_delete BOOLEAN NOT NULL, "
                "can_create BOOLEAN NOT NULL, "
                "can_edit BOOLEAN NOT NULL, "
                "can_manage_team BOOLEAN NOT NULL, "
                "FOREIGN KEY(tenant_id) REFERENCES tenants(id) ON DELETE CASCADE)"
            )
        )
        conn.execute(text("INSERT INTO users (id) VALUES ('u_owner'), ('u_guest')"))
        conn.execute(text("INSERT INTO tenants (id, owner_id) VALUES ('t1', 'u_owner')"))
        # Dueño + invitado con can_view=1, can_take=1, can_delete=1
        conn.execute(
            text(
                "INSERT INTO tenant_members "
                "(id, tenant_id, user_id, is_owner, can_view, can_take, can_delete, can_create, can_edit, can_manage_team) "
                "VALUES "
                "('m_owner', 't1', 'u_owner', 1, 1, 1, 1, 1, 1, 1), "
                "('m_guest', 't1', 'u_guest', 0, 1, 1, 1, 0, 0, 0)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO tenant_invitations "
                "(id, tenant_id, can_view, can_take, can_delete, can_create, can_edit, can_manage_team) "
                "VALUES ('inv_1', 't1', 1, 1, 0, 1, 1, 0)"
            )
        )

    mig_schema = _load_migration(
        "f3c9d4b82e15_create_rbac_permissions_and_roles_schema.py",
        "mig_f3c9d4b82e15_backfill",
    )
    mig_backfill = _load_migration(
        "a9e4c7f12b60_backfill_rbac_member_and_invitation_permissions.py",
        "mig_a9e4c7f12b60_backfill",
    )

    def _run(fn) -> None:
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                fn()

    _run(mig_schema.upgrade)
    _run(mig_backfill.upgrade)

    with engine.connect() as conn:
        owner_codes = {
            row[0]
            for row in conn.execute(
                text(
                    "SELECT p.code FROM tenant_member_permissions tmp "
                    "JOIN permissions p ON p.id = tmp.permission_id "
                    "WHERE tmp.tenant_member_id = 'm_owner'"
                )
            ).fetchall()
        }
        guest_codes = {
            row[0]
            for row in conn.execute(
                text(
                    "SELECT p.code FROM tenant_member_permissions tmp "
                    "JOIN permissions p ON p.id = tmp.permission_id "
                    "WHERE tmp.tenant_member_id = 'm_guest'"
                )
            ).fetchall()
        }
        inv_codes = {
            row[0]
            for row in conn.execute(
                text(
                    "SELECT p.code FROM tenant_invitation_permissions tip "
                    "JOIN permissions p ON p.id = tip.permission_id "
                    "WHERE tip.tenant_invitation_id = 'inv_1'"
                )
            ).fetchall()
        }

    assert owner_codes == set(ALL_PERMISSION_CODES)
    assert guest_codes == {"catalog:view", "catalog:take", "catalog:delete"}
    assert inv_codes == {"catalog:view", "catalog:take", "catalog:create", "catalog:edit"}

    # Idempotencia: re-ejecutar backfill no duplica filas
    _run(mig_backfill.upgrade)
    with engine.connect() as conn:
        assert (
            conn.execute(text("SELECT COUNT(*) FROM tenant_member_permissions")).scalar()
            == 12 + 3
        )
        assert (
            conn.execute(text("SELECT COUNT(*) FROM tenant_invitation_permissions")).scalar()
            == 4
        )
