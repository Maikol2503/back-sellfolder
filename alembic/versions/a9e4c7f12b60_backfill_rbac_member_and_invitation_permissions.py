"""backfill_rbac_member_and_invitation_permissions

Revision ID: a9e4c7f12b60
Revises: f3c9d4b82e15
Create Date: 2026-12-29 18:05:00.000000

"""
from datetime import datetime, timezone
from typing import Sequence, Union
import uuid

from alembic import op
import sqlalchemy as sa

from app.core.permissions import (
    ALL_PERMISSION_CODES,
    DEFAULT_PERMISSIONS,
    LEGACY_FLAG_TO_PERMISSION_CODE,
)


revision: str = "a9e4c7f12b60"
down_revision: Union[str, Sequence[str], None] = "f3c9d4b82e15"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _ensure_permissions_map(bind: sa.Connection, now: datetime) -> dict[str, str]:
    existing = {
        row[0]: row[1]
        for row in bind.execute(sa.text("SELECT code, id FROM permissions")).fetchall()
    }
    for seed in DEFAULT_PERMISSIONS:
        if seed.code not in existing:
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
            existing[seed.code] = perm_id
    return existing


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "permissions" not in tables:
        return

    now = datetime.now(timezone.utc)
    perms_by_code = _ensure_permissions_map(bind, now)

    # 1. Migrar los 6 booleanos de tenant_members -> tenant_member_permissions sin pérdida
    if "tenant_members" in tables and "tenant_member_permissions" in tables:
        member_cols = {col["name"] for col in inspector.get_columns("tenant_members")}
        required_cols = {"id", "is_owner", *LEGACY_FLAG_TO_PERMISSION_CODE.keys()}
        if required_cols.issubset(member_cols):
            existing_pairs = {
                (row[0], row[1])
                for row in bind.execute(
                    sa.text(
                        "SELECT tenant_member_id, permission_id FROM tenant_member_permissions"
                    )
                ).fetchall()
            }
            members = bind.execute(
                sa.text(
                    "SELECT id, is_owner, can_view, can_take, can_delete, "
                    "can_create, can_edit, can_manage_team FROM tenant_members"
                )
            ).fetchall()

            rows_to_insert: list[dict[str, object]] = []
            for (
                member_id,
                is_owner,
                can_view,
                can_take,
                can_delete,
                can_create,
                can_edit,
                can_manage_team,
            ) in members:
                if is_owner:
                    target_codes = list(ALL_PERMISSION_CODES)
                else:
                    flag_values = {
                        "can_view": bool(can_view),
                        "can_take": bool(can_take),
                        "can_delete": bool(can_delete),
                        "can_create": bool(can_create),
                        "can_edit": bool(can_edit),
                        "can_manage_team": bool(can_manage_team),
                    }
                    target_codes = [
                        LEGACY_FLAG_TO_PERMISSION_CODE[flag]
                        for flag, enabled in flag_values.items()
                        if enabled
                    ]

                for code in target_codes:
                    perm_id = perms_by_code.get(code)
                    if perm_id and (member_id, perm_id) not in existing_pairs:
                        rows_to_insert.append(
                            {
                                "id": str(uuid.uuid4()),
                                "tenant_member_id": member_id,
                                "permission_id": perm_id,
                                "created_at": now,
                            }
                        )
                        existing_pairs.add((member_id, perm_id))

            if rows_to_insert:
                bind.execute(
                    sa.text(
                        "INSERT INTO tenant_member_permissions "
                        "(id, tenant_member_id, permission_id, created_at) "
                        "VALUES (:id, :tenant_member_id, :permission_id, :created_at)"
                    ),
                    rows_to_insert,
                )

    # 2. Migrar los 6 booleanos de tenant_invitations -> tenant_invitation_permissions sin pérdida
    if "tenant_invitations" in tables and "tenant_invitation_permissions" in tables:
        inv_cols = {col["name"] for col in inspector.get_columns("tenant_invitations")}
        required_cols = {"id", *LEGACY_FLAG_TO_PERMISSION_CODE.keys()}
        if required_cols.issubset(inv_cols):
            existing_pairs = {
                (row[0], row[1])
                for row in bind.execute(
                    sa.text(
                        "SELECT tenant_invitation_id, permission_id "
                        "FROM tenant_invitation_permissions"
                    )
                ).fetchall()
            }
            invitations = bind.execute(
                sa.text(
                    "SELECT id, can_view, can_take, can_delete, "
                    "can_create, can_edit, can_manage_team FROM tenant_invitations"
                )
            ).fetchall()

            rows_to_insert = []
            for (
                inv_id,
                can_view,
                can_take,
                can_delete,
                can_create,
                can_edit,
                can_manage_team,
            ) in invitations:
                flag_values = {
                    "can_view": bool(can_view),
                    "can_take": bool(can_take),
                    "can_delete": bool(can_delete),
                    "can_create": bool(can_create),
                    "can_edit": bool(can_edit),
                    "can_manage_team": bool(can_manage_team),
                }
                for flag, enabled in flag_values.items():
                    if not enabled:
                        continue
                    perm_id = perms_by_code.get(LEGACY_FLAG_TO_PERMISSION_CODE[flag])
                    if perm_id and (inv_id, perm_id) not in existing_pairs:
                        rows_to_insert.append(
                            {
                                "id": str(uuid.uuid4()),
                                "tenant_invitation_id": inv_id,
                                "permission_id": perm_id,
                                "created_at": now,
                            }
                        )
                        existing_pairs.add((inv_id, perm_id))

            if rows_to_insert:
                bind.execute(
                    sa.text(
                        "INSERT INTO tenant_invitation_permissions "
                        "(id, tenant_invitation_id, permission_id, created_at) "
                        "VALUES (:id, :tenant_invitation_id, :permission_id, :created_at)"
                    ),
                    rows_to_insert,
                )


def downgrade() -> None:
    # Las columnas booleanas legacy siguen intactas en esta fase, por lo que
    # revertir el backfill únicamente limpia las filas puente pobladas.
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "tenant_member_permissions" in tables:
        bind.execute(sa.text("DELETE FROM tenant_member_permissions"))
    if "tenant_invitation_permissions" in tables:
        bind.execute(sa.text("DELETE FROM tenant_invitation_permissions"))
