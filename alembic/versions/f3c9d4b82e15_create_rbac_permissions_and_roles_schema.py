"""create_rbac_permissions_and_roles_schema

Revision ID: f3c9d4b82e15
Revises: e2b5c8a14d90
Create Date: 2026-12-29 17:45:00.000000

"""
from datetime import datetime, timezone
from typing import Sequence, Union
import uuid

from alembic import op
import sqlalchemy as sa

from app.core.permissions import DEFAULT_PERMISSIONS, DEFAULT_TENANT_ROLE_TEMPLATES


revision: str = "f3c9d4b82e15"
down_revision: Union[str, Sequence[str], None] = "e2b5c8a14d90"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _seed_permissions_and_default_roles(bind: sa.Connection) -> None:
    now = datetime.now(timezone.utc)

    # 1. Sembrar catálogo maestro global de permisos (idempotente)
    existing_perms = {
        row[0]: row[1]
        for row in bind.execute(sa.text("SELECT code, id FROM permissions")).fetchall()
    }
    for seed in DEFAULT_PERMISSIONS:
        if seed.code not in existing_perms:
            perm_id = str(uuid.uuid4())
            bind.execute(
                sa.text(
                    "INSERT INTO permissions (id, code, module, description, created_at, updated_at) "
                    "VALUES (:id, :code, :module, :description, :created_at, :updated_at)"
                ),
                {
                    "id": perm_id,
                    "code": seed.code,
                    "module": seed.module,
                    "description": seed.description,
                    "created_at": now,
                    "updated_at": now,
                },
            )
            existing_perms[seed.code] = perm_id

    # 2. Sembrar plantillas base de rol por cada tienda existente (idempotente)
    inspector = sa.inspect(bind)
    if "tenants" not in set(inspector.get_table_names()):
        return

    tenant_ids = [
        row[0] for row in bind.execute(sa.text("SELECT id FROM tenants")).fetchall()
    ]
    if not tenant_ids:
        return

    existing_roles = {
        (row[0], row[1]): row[2]
        for row in bind.execute(
            sa.text("SELECT tenant_id, code, id FROM tenant_roles")
        ).fetchall()
    }
    existing_role_perms = {
        (row[0], row[1])
        for row in bind.execute(
            sa.text("SELECT role_id, permission_id FROM tenant_role_permissions")
        ).fetchall()
    }

    for tenant_id in tenant_ids:
        for tpl in DEFAULT_TENANT_ROLE_TEMPLATES:
            role_id = existing_roles.get((tenant_id, tpl.code))
            if role_id is None:
                role_id = str(uuid.uuid4())
                bind.execute(
                    sa.text(
                        "INSERT INTO tenant_roles "
                        "(id, tenant_id, code, name, description, is_system, created_at, updated_at) "
                        "VALUES (:id, :tenant_id, :code, :name, :description, :is_system, :created_at, :updated_at)"
                    ),
                    {
                        "id": role_id,
                        "tenant_id": tenant_id,
                        "code": tpl.code,
                        "name": tpl.name,
                        "description": tpl.description,
                        "is_system": True,
                        "created_at": now,
                        "updated_at": now,
                    },
                )
                existing_roles[(tenant_id, tpl.code)] = role_id

            for perm_code in tpl.permission_codes:
                perm_id = existing_perms.get(perm_code)
                if perm_id and (role_id, perm_id) not in existing_role_perms:
                    bind.execute(
                        sa.text(
                            "INSERT INTO tenant_role_permissions (id, role_id, permission_id) "
                            "VALUES (:id, :role_id, :permission_id)"
                        ),
                        {
                            "id": str(uuid.uuid4()),
                            "role_id": role_id,
                            "permission_id": perm_id,
                        },
                    )
                    existing_role_perms.add((role_id, perm_id))


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    # 1. permissions (catálogo maestro global)
    if "permissions" not in tables:
        op.create_table(
            "permissions",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("code", sa.String(length=64), nullable=False),
            sa.Column("module", sa.String(length=32), nullable=False),
            sa.Column("description", sa.String(length=200), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("id", name=op.f("pk_permissions")),
        )
        op.create_index(op.f("ix_permissions_code"), "permissions", ["code"], unique=True)
        op.create_index(op.f("ix_permissions_module"), "permissions", ["module"], unique=False)

    # 2. tenant_roles (plantillas de rol por tienda)
    if "tenant_roles" not in tables:
        op.create_table(
            "tenant_roles",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("tenant_id", sa.String(length=36), nullable=False),
            sa.Column("code", sa.String(length=40), nullable=False),
            sa.Column("name", sa.String(length=80), nullable=False),
            sa.Column("description", sa.String(length=200), nullable=True),
            sa.Column("is_system", sa.Boolean(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(
                ["tenant_id"],
                ["tenants.id"],
                name=op.f("fk_tenant_roles_tenant_id_tenants"),
                ondelete="CASCADE",
            ),
            sa.PrimaryKeyConstraint("id", name=op.f("pk_tenant_roles")),
            sa.UniqueConstraint("tenant_id", "code", name="uq_tenant_roles_tenant_code"),
        )
        op.create_index(op.f("ix_tenant_roles_tenant_id"), "tenant_roles", ["tenant_id"], unique=False)

    # 3. tenant_role_permissions (puente N:M rol <-> permiso)
    if "tenant_role_permissions" not in tables:
        op.create_table(
            "tenant_role_permissions",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("role_id", sa.String(length=36), nullable=False),
            sa.Column("permission_id", sa.String(length=36), nullable=False),
            sa.ForeignKeyConstraint(
                ["role_id"],
                ["tenant_roles.id"],
                name=op.f("fk_tenant_role_permissions_role_id_tenant_roles"),
                ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["permission_id"],
                ["permissions.id"],
                name=op.f("fk_tenant_role_permissions_permission_id_permissions"),
                ondelete="CASCADE",
            ),
            sa.PrimaryKeyConstraint("id", name=op.f("pk_tenant_role_permissions")),
            sa.UniqueConstraint(
                "role_id",
                "permission_id",
                name="uq_tenant_role_permissions_role_perm",
            ),
        )
        op.create_index(
            op.f("ix_tenant_role_permissions_role_id"),
            "tenant_role_permissions",
            ["role_id"],
            unique=False,
        )
        op.create_index(
            op.f("ix_tenant_role_permissions_permission_id"),
            "tenant_role_permissions",
            ["permission_id"],
            unique=False,
        )

    # 4. tenant_member_permissions (puente N:M miembro <-> permiso)
    if "tenant_member_permissions" not in tables:
        op.create_table(
            "tenant_member_permissions",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("tenant_member_id", sa.String(length=36), nullable=False),
            sa.Column("permission_id", sa.String(length=36), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(
                ["tenant_member_id"],
                ["tenant_members.id"],
                name=op.f("fk_tenant_member_permissions_tenant_member_id_tenant_members"),
                ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["permission_id"],
                ["permissions.id"],
                name=op.f("fk_tenant_member_permissions_permission_id_permissions"),
                ondelete="CASCADE",
            ),
            sa.PrimaryKeyConstraint("id", name=op.f("pk_tenant_member_permissions")),
            sa.UniqueConstraint(
                "tenant_member_id",
                "permission_id",
                name="uq_tenant_member_permissions_member_perm",
            ),
        )
        op.create_index(
            op.f("ix_tenant_member_permissions_tenant_member_id"),
            "tenant_member_permissions",
            ["tenant_member_id"],
            unique=False,
        )
        op.create_index(
            op.f("ix_tenant_member_permissions_permission_id"),
            "tenant_member_permissions",
            ["permission_id"],
            unique=False,
        )

    # 5. tenant_invitation_permissions (puente N:M invitación <-> permiso)
    if "tenant_invitation_permissions" not in tables:
        op.create_table(
            "tenant_invitation_permissions",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("tenant_invitation_id", sa.String(length=36), nullable=False),
            sa.Column("permission_id", sa.String(length=36), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(
                ["tenant_invitation_id"],
                ["tenant_invitations.id"],
                name=op.f("fk_tenant_invitation_permissions_tenant_invitation_id_tenant_invitations"),
                ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["permission_id"],
                ["permissions.id"],
                name=op.f("fk_tenant_invitation_permissions_permission_id_permissions"),
                ondelete="CASCADE",
            ),
            sa.PrimaryKeyConstraint("id", name=op.f("pk_tenant_invitation_permissions")),
            sa.UniqueConstraint(
                "tenant_invitation_id",
                "permission_id",
                name="uq_tenant_invitation_permissions_inv_perm",
            ),
        )
        op.create_index(
            op.f("ix_tenant_invitation_permissions_tenant_invitation_id"),
            "tenant_invitation_permissions",
            ["tenant_invitation_id"],
            unique=False,
        )
        op.create_index(
            op.f("ix_tenant_invitation_permissions_permission_id"),
            "tenant_invitation_permissions",
            ["permission_id"],
            unique=False,
        )

    # 6. Siembra inicial de permisos globales y roles base
    _seed_permissions_and_default_roles(bind)


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    for table_name in (
        "tenant_invitation_permissions",
        "tenant_member_permissions",
        "tenant_role_permissions",
        "tenant_roles",
        "permissions",
    ):
        if table_name in tables:
            op.drop_table(table_name)
