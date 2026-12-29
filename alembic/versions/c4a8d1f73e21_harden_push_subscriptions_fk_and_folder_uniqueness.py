"""harden_push_subscriptions_fk_and_folder_uniqueness

Revision ID: c4a8d1f73e21
Revises: b9e5c3d02f16
Create Date: 2026-12-29 17:10:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.db.base import NAMING_CONVENTION


revision: str = "c4a8d1f73e21"
down_revision: Union[str, Sequence[str], None] = "b9e5c3d02f16"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PUSH_TENANT_FK_NAME = "fk_push_subscriptions_tenant_id_tenants"
FOLDERS_UQ_NAME = "uq_folders_product_folder_number"


def _has_folder_number_unique(inspector: sa.Inspector) -> bool:
    for uq in inspector.get_unique_constraints("folders"):
        if uq.get("name") == FOLDERS_UQ_NAME or uq.get("column_names") == [
            "product_id",
            "folder_number",
        ]:
            return True
    for idx in inspector.get_indexes("folders"):
        if idx.get("unique") and (
            idx.get("name") == FOLDERS_UQ_NAME
            or idx.get("column_names") == ["product_id", "folder_number"]
        ):
            return True
    return False


def _get_push_tenant_fks(inspector: sa.Inspector) -> list[dict]:
    return [
        fk
        for fk in inspector.get_foreign_keys("push_subscriptions")
        if fk.get("constrained_columns") == ["tenant_id"]
        and fk.get("referred_table") == "tenants"
    ]


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    dialect = bind.dialect.name
    tables = set(inspector.get_table_names())

    # 1. push_subscriptions.tenant_id: permitir NULL y cambiar FK a ON DELETE SET NULL
    if "push_subscriptions" in tables:
        columns = {col["name"]: col for col in inspector.get_columns("push_subscriptions")}
        tenant_fks = _get_push_tenant_fks(inspector)
        is_already_set_null = (
            len(tenant_fks) == 1
            and (tenant_fks[0].get("options") or {}).get("ondelete", "").upper() == "SET NULL"
        )
        is_already_nullable = bool(
            "tenant_id" in columns and columns["tenant_id"].get("nullable", False)
        )

        if not (is_already_set_null and is_already_nullable):
            if dialect == "sqlite":
                with op.batch_alter_table(
                    "push_subscriptions",
                    recreate="always",
                    naming_convention=NAMING_CONVENTION,
                ) as batch_op:
                    seen_names: set[str] = set()
                    for fk in tenant_fks:
                        fk_name = fk.get("name") or PUSH_TENANT_FK_NAME
                        if fk_name not in seen_names:
                            batch_op.drop_constraint(fk_name, type_="foreignkey")
                            seen_names.add(fk_name)
                    batch_op.alter_column(
                        "tenant_id",
                        existing_type=sa.String(length=36),
                        nullable=True,
                    )
                    batch_op.create_foreign_key(
                        PUSH_TENANT_FK_NAME,
                        "tenants",
                        ["tenant_id"],
                        ["id"],
                        ondelete="SET NULL",
                    )
            else:
                for fk in tenant_fks:
                    if fk.get("name"):
                        op.drop_constraint(fk["name"], "push_subscriptions", type_="foreignkey")
                op.alter_column(
                    "push_subscriptions",
                    "tenant_id",
                    existing_type=sa.String(length=36),
                    nullable=True,
                )
                op.create_foreign_key(
                    PUSH_TENANT_FK_NAME,
                    "push_subscriptions",
                    "tenants",
                    ["tenant_id"],
                    ["id"],
                    ondelete="SET NULL",
                )

    # 2. folders: añadir restricción única compuesta UNIQUE(product_id, folder_number)
    if "folders" in tables and not _has_folder_number_unique(inspector):
        if dialect == "sqlite":
            with op.batch_alter_table("folders", recreate="always") as batch_op:
                batch_op.create_unique_constraint(
                    FOLDERS_UQ_NAME,
                    ["product_id", "folder_number"],
                )
        else:
            op.create_unique_constraint(
                FOLDERS_UQ_NAME,
                "folders",
                ["product_id", "folder_number"],
            )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    dialect = bind.dialect.name
    tables = set(inspector.get_table_names())

    # 1. Revertir UNIQUE(product_id, folder_number) en folders
    if "folders" in tables and _has_folder_number_unique(inspector):
        if dialect == "sqlite":
            with op.batch_alter_table("folders", recreate="always") as batch_op:
                batch_op.drop_constraint(FOLDERS_UQ_NAME, type_="unique")
        else:
            op.drop_constraint(FOLDERS_UQ_NAME, "folders", type_="unique")

    # 2. Revertir push_subscriptions.tenant_id a NOT NULL + ON DELETE CASCADE
    if "push_subscriptions" in tables:
        bind.execute(sa.text("DELETE FROM push_subscriptions WHERE tenant_id IS NULL"))
        tenant_fks = _get_push_tenant_fks(inspector)
        if dialect == "sqlite":
            with op.batch_alter_table(
                "push_subscriptions",
                recreate="always",
                naming_convention=NAMING_CONVENTION,
            ) as batch_op:
                seen_names: set[str] = set()
                for fk in tenant_fks:
                    fk_name = fk.get("name") or PUSH_TENANT_FK_NAME
                    if fk_name not in seen_names:
                        batch_op.drop_constraint(fk_name, type_="foreignkey")
                        seen_names.add(fk_name)
                batch_op.alter_column(
                    "tenant_id",
                    existing_type=sa.String(length=36),
                    nullable=False,
                )
                batch_op.create_foreign_key(
                    PUSH_TENANT_FK_NAME,
                    "tenants",
                    ["tenant_id"],
                    ["id"],
                    ondelete="CASCADE",
                )
        else:
            for fk in tenant_fks:
                if fk.get("name"):
                    op.drop_constraint(fk["name"], "push_subscriptions", type_="foreignkey")
            op.alter_column(
                "push_subscriptions",
                "tenant_id",
                existing_type=sa.String(length=36),
                nullable=False,
            )
            op.create_foreign_key(
                PUSH_TENANT_FK_NAME,
                "push_subscriptions",
                "tenants",
                ["tenant_id"],
                ["id"],
                ondelete="CASCADE",
            )
