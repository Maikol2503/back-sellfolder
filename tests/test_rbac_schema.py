import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.core.permissions import ALL_PERMISSION_CODES, DEFAULT_TENANT_ROLE_TEMPLATES
from app.db.base import Base
import app.models  # noqa: F401
from app.models.rbac import (
    Permission,
    TenantInvitationPermission,
    TenantMemberPermission,
    TenantRole,
    TenantRolePermission,
)
from app.models.tenant import Tenant
from app.models.tenant_invitation import TenantInvitation
from app.models.tenant_member import TenantMember
from app.models.user import User
from app.repositories.rbac_repository import RbacRepository


def _load_migration_module():
    mig_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "f3c9d4b82e15_create_rbac_permissions_and_roles_schema.py"
    )
    spec = importlib.util.spec_from_file_location("mig_f3c9d4b82e15", mig_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _make_sqlite_engine(url: str = "sqlite://"):
    engine = create_engine(url, connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def _enable_fk(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    return engine


def test_rbac_models_repository_uniqueness_and_cascades() -> None:
    engine = _make_sqlite_engine()
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)

    with SessionLocal() as db:
        repo = RbacRepository(db)

        # 1. Siembra idempotente de los 12 permisos globales
        seeded_1 = repo.seed_global_permissions()
        seeded_2 = repo.seed_global_permissions()
        assert set(seeded_1.keys()) == set(ALL_PERMISSION_CODES)
        assert len(seeded_1) == 12
        assert len(seeded_2) == 12

        # Unicidad en permissions.code
        db.add(Permission(code="catalog:view", module="catalog", description="dup"))
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()

        # Re-sembrar tras rollback
        repo.seed_global_permissions()

        user = User(email="rbac_owner@example.com", password_hash="hash", full_name="Owner")
        db.add(user)
        db.flush()
        tenant = Tenant(name="Tienda RBAC", slug="tienda-rbac", owner_id=user.id)
        db.add(tenant)
        db.flush()

        # 2. Siembra idempotente de plantillas base (Vendedor, Creador, Empaquetador)
        repo.seed_default_roles_for_tenant(tenant.id)
        repo.seed_default_roles_for_tenant(tenant.id)
        roles = repo.list_roles_for_tenant(tenant.id)
        assert len(roles) == len(DEFAULT_TENANT_ROLE_TEMPLATES)
        roles_by_code = {
            r.code: {rp.permission.code for rp in r.role_permissions}
            for r in roles
        }
        assert roles_by_code["seller"] == {
            "catalog:view",
            "catalog:take",
            "sales:view",
            "sales:create",
        }
        assert roles_by_code["creator"] == {
            "catalog:view",
            "catalog:take",
            "catalog:create",
            "catalog:edit",
            "catalog:delete",
        }
        assert roles_by_code["packer"] == {
            "fulfillment:view",
            "fulfillment:pack",
            "fulfillment:print_label",
        }

        # 3. Asignar y actualizar permisos N:M de miembro e invitación
        member = TenantMember(tenant_id=tenant.id, user_id=user.id, is_owner=False)
        invitation = TenantInvitation(tenant_id=tenant.id, token_hash="tok_rbac_123")
        db.add_all([member, invitation])
        db.flush()

        repo.set_member_permissions(member.id, ["fulfillment:view", "fulfillment:pack"])
        assert repo.get_member_permission_codes(member.id) == {
            "fulfillment:view",
            "fulfillment:pack",
        }

        repo.set_member_permissions(member.id, ["fulfillment:view", "fulfillment:print_label"])
        assert repo.get_member_permission_codes(member.id) == {
            "fulfillment:view",
            "fulfillment:print_label",
        }

        repo.set_invitation_permissions(invitation.id, ["sales:view", "sales:create"])
        assert repo.get_invitation_permission_codes(invitation.id) == {
            "sales:view",
            "sales:create",
        }
        db.commit()

        # 4. CASCADE al eliminar tenant -> borra roles, role_permissions, member_permissions e invitation_permissions
        db.delete(tenant)
        db.commit()

        assert db.scalars(select(TenantRole)).all() == []
        assert db.scalars(select(TenantRolePermission)).all() == []
        assert db.scalars(select(TenantMemberPermission)).all() == []
        assert db.scalars(select(TenantInvitationPermission)).all() == []
        # El catálogo global de permisos permanece intacto
        assert len(db.scalars(select(Permission)).all()) == 12


def test_alembic_migration_f3c9d4b82e15_upgrade_seeds_idempotent_and_downgrade(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "rbac_migration.sqlite"
    engine = _make_sqlite_engine(f"sqlite:///{db_file}")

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
                "FOREIGN KEY(tenant_id) REFERENCES tenants(id) ON DELETE CASCADE)"
            )
        )
        conn.execute(
            text(
                "CREATE TABLE tenant_invitations ("
                "id VARCHAR(36) PRIMARY KEY, "
                "tenant_id VARCHAR(36) NOT NULL, "
                "FOREIGN KEY(tenant_id) REFERENCES tenants(id) ON DELETE CASCADE)"
            )
        )
        conn.execute(text("INSERT INTO users (id) VALUES ('u1')"))
        conn.execute(text("INSERT INTO tenants (id, owner_id) VALUES ('t1', 'u1')"))
        conn.execute(text("INSERT INTO tenants (id, owner_id) VALUES ('t2', 'u1')"))

    mig = _load_migration_module()

    def _run(fn) -> None:
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                fn()

    # 1. Upgrade crea las 5 tablas y siembra 12 permisos + 3 roles por cada tienda existente
    _run(mig.upgrade)

    insp = sa.inspect(engine)
    tables = set(insp.get_table_names())
    for expected in (
        "permissions",
        "tenant_roles",
        "tenant_role_permissions",
        "tenant_member_permissions",
        "tenant_invitation_permissions",
    ):
        assert expected in tables

    with engine.connect() as conn:
        perm_codes = {
            row[0] for row in conn.execute(text("SELECT code FROM permissions")).fetchall()
        }
        assert perm_codes == set(ALL_PERMISSION_CODES)

        role_count = conn.execute(text("SELECT COUNT(*) FROM tenant_roles")).scalar()
        assert role_count == 6  # 3 plantillas * 2 tiendas

        role_perm_count = conn.execute(
            text("SELECT COUNT(*) FROM tenant_role_permissions")
        ).scalar()
        # (4 + 5 + 3) permisos por tienda * 2 tiendas = 24
        assert role_perm_count == 24

    # 2. Idempotencia: re-ejecutar upgrade no duplica tablas ni semillas
    _run(mig.upgrade)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM permissions")).scalar() == 12
        assert conn.execute(text("SELECT COUNT(*) FROM tenant_roles")).scalar() == 6
        assert conn.execute(text("SELECT COUNT(*) FROM tenant_role_permissions")).scalar() == 24

    # 3. Downgrade elimina las 5 tablas limpiamente
    _run(mig.downgrade)
    insp_after = sa.inspect(engine)
    tables_after = set(insp_after.get_table_names())
    for dropped in (
        "permissions",
        "tenant_roles",
        "tenant_role_permissions",
        "tenant_member_permissions",
        "tenant_invitation_permissions",
    ):
        assert dropped not in tables_after
