"""add_tenant_composite_indexes

Revision ID: d7f2a9c41b83
Revises: c4a8d1f73e21
Create Date: 2026-12-29 17:20:00.000000

"""
from typing import Any, Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d7f2a9c41b83"
down_revision: Union[str, Sequence[str], None] = "c4a8d1f73e21"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# (index_name, table_name, columns_expr, expected_column_names)
COMPOSITE_INDEXES: tuple[tuple[str, str, list[Any], list[str]], ...] = (
    (
        "ix_products_tenant_deleted_status_created",
        "products",
        ["tenant_id", "deleted_at", "status", sa.text("created_at DESC")],
        ["tenant_id", "deleted_at", "status", "created_at"],
    ),
    (
        "ix_folders_tenant_product_deleted_number",
        "folders",
        ["tenant_id", "product_id", "deleted_at", "folder_number"],
        ["tenant_id", "product_id", "deleted_at", "folder_number"],
    ),
    (
        "ix_photos_tenant_folder_deleted_position",
        "photos",
        ["tenant_id", "folder_id", "deleted_at", "position"],
        ["tenant_id", "folder_id", "deleted_at", "position"],
    ),
    (
        "ix_notifications_tenant_recipient_read_created",
        "notifications",
        ["tenant_id", "recipient_user_id", "is_read", sa.text("created_at DESC")],
        ["tenant_id", "recipient_user_id", "is_read", "created_at"],
    ),
    (
        "ix_audit_logs_tenant_created",
        "audit_logs",
        ["tenant_id", sa.text("created_at DESC")],
        ["tenant_id", "created_at"],
    ),
    (
        "ix_audit_logs_tenant_action_created",
        "audit_logs",
        ["tenant_id", "action", sa.text("created_at DESC")],
        ["tenant_id", "action", "created_at"],
    ),
)


def _index_exists(
    inspector: sa.Inspector,
    table_name: str,
    index_name: str,
    expected_columns: list[str],
) -> bool:
    for idx in inspector.get_indexes(table_name):
        if idx.get("name") == index_name:
            return True
        if idx.get("column_names") == expected_columns:
            return True
    return False


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    for index_name, table_name, columns_expr, expected_columns in COMPOSITE_INDEXES:
        if table_name not in tables:
            continue
        if not _index_exists(inspector, table_name, index_name, expected_columns):
            op.create_index(index_name, table_name, columns_expr, unique=False)


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    for index_name, table_name, _columns_expr, _expected_columns in reversed(COMPOSITE_INDEXES):
        if table_name not in tables:
            continue
        existing_names = {idx.get("name") for idx in inspector.get_indexes(table_name)}
        if index_name in existing_names:
            op.drop_index(index_name, table_name=table_name)
