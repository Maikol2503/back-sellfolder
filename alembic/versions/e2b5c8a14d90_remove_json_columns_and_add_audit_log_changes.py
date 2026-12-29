"""remove_json_columns_and_add_audit_log_changes

Revision ID: e2b5c8a14d90
Revises: d7f2a9c41b83
Create Date: 2026-12-29 17:35:00.000000

"""
import json
from typing import Any, Optional, Sequence, Union
import uuid

from alembic import op
import sqlalchemy as sa


revision: str = "e2b5c8a14d90"
down_revision: Union[str, Sequence[str], None] = "d7f2a9c41b83"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _stringify_value(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple, set)):
        return ", ".join(str(item) for item in value)
    return str(value)


def _table_columns(inspector: sa.Inspector, table_name: str) -> set[str]:
    return {col["name"] for col in inspector.get_columns(table_name)}


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    dialect = bind.dialect.name
    tables = set(inspector.get_table_names())

    # 1. Leer detalles JSON existentes de audit_logs y retirar audit_logs.details antes de poblar
    #    audit_log_changes (en SQLite batch_alter_table recrea audit_logs y dispararía ON DELETE CASCADE).
    rows_to_insert: list[dict[str, Optional[str]]] = []
    if "audit_logs" in tables:
        audit_cols = _table_columns(inspector, "audit_logs")
        if "details" in audit_cols:
            existing_rows = bind.execute(
                sa.text(
                    "SELECT id, action, details FROM audit_logs "
                    "WHERE details IS NOT NULL AND details != ''"
                )
            ).fetchall()

            for log_id, action, raw_details in existing_rows:
                try:
                    parsed = json.loads(raw_details)
                except (TypeError, ValueError):
                    continue
                if not isinstance(parsed, dict):
                    continue

                if (
                    action == "PRODUCT_STATUS_CHANGED"
                    and "from" in parsed
                    and "to" in parsed
                ):
                    rows_to_insert.append(
                        {
                            "id": str(uuid.uuid4()),
                            "audit_log_id": log_id,
                            "field_name": "status",
                            "old_value": _stringify_value(parsed.get("from")),
                            "new_value": _stringify_value(parsed.get("to")),
                        }
                    )
                    continue

                for key, val in parsed.items():
                    clean_field = str(key).strip()[:100]
                    if not clean_field or val is None:
                        continue
                    rows_to_insert.append(
                        {
                            "id": str(uuid.uuid4()),
                            "audit_log_id": log_id,
                            "field_name": clean_field,
                            "old_value": None,
                            "new_value": _stringify_value(val),
                        }
                    )

            if dialect == "sqlite":
                with op.batch_alter_table("audit_logs") as batch_op:
                    batch_op.drop_column("details")
            else:
                op.drop_column("audit_logs", "details")

    # 2. Crear tabla relacional hija audit_log_changes si no existe
    if "audit_log_changes" not in tables:
        op.create_table(
            "audit_log_changes",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("audit_log_id", sa.String(length=36), nullable=False),
            sa.Column("field_name", sa.String(length=100), nullable=False),
            sa.Column("old_value", sa.Text(), nullable=True),
            sa.Column("new_value", sa.Text(), nullable=True),
            sa.ForeignKeyConstraint(
                ["audit_log_id"],
                ["audit_logs.id"],
                name=op.f("fk_audit_log_changes_audit_log_id_audit_logs"),
                ondelete="CASCADE",
            ),
            sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_log_changes")),
        )
        op.create_index(
            op.f("ix_audit_log_changes_audit_log_id"),
            "audit_log_changes",
            ["audit_log_id"],
            unique=False,
        )

    # 3. Insertar cambios migrados de forma idempotente
    if rows_to_insert:
        existing_change_parents = {
            row[0]
            for row in bind.execute(
                sa.text("SELECT DISTINCT audit_log_id FROM audit_log_changes")
            ).fetchall()
        }
        filtered_rows = [
            row for row in rows_to_insert if row["audit_log_id"] not in existing_change_parents
        ]
        if filtered_rows:
            insert_stmt = sa.text(
                "INSERT INTO audit_log_changes "
                "(id, audit_log_id, field_name, old_value, new_value) "
                "VALUES (:id, :audit_log_id, :field_name, :old_value, :new_value)"
            )
            bind.execute(insert_stmt, filtered_rows)

    # 4. Retirar tenant_settings.extra_settings
    if "tenant_settings" in tables:
        settings_cols = _table_columns(inspector, "tenant_settings")
        if "extra_settings" in settings_cols:
            if dialect == "sqlite":
                with op.batch_alter_table("tenant_settings") as batch_op:
                    batch_op.drop_column("extra_settings")
            else:
                op.drop_column("tenant_settings", "extra_settings")


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    # 1. Restaurar tenant_settings.extra_settings
    if "tenant_settings" in tables:
        settings_cols = _table_columns(inspector, "tenant_settings")
        if "extra_settings" not in settings_cols:
            op.add_column(
                "tenant_settings",
                sa.Column("extra_settings", sa.Text(), nullable=True),
            )

    # 2. Restaurar audit_logs.details y reconstruir snapshot desde audit_log_changes
    if "audit_logs" in tables:
        audit_cols = _table_columns(inspector, "audit_logs")
        if "details" not in audit_cols:
            op.add_column(
                "audit_logs",
                sa.Column("details", sa.Text(), nullable=True),
            )

        if "audit_log_changes" in tables:
            change_rows = bind.execute(
                sa.text(
                    "SELECT audit_log_id, field_name, new_value "
                    "FROM audit_log_changes"
                )
            ).fetchall()
            grouped: dict[str, dict[str, Optional[str]]] = {}
            for log_id, field_name, new_value in change_rows:
                grouped.setdefault(log_id, {})[field_name] = new_value

            for log_id, payload in grouped.items():
                bind.execute(
                    sa.text("UPDATE audit_logs SET details = :details WHERE id = :id"),
                    {"details": json.dumps(payload, ensure_ascii=False), "id": log_id},
                )

    # 3. Eliminar tabla hija audit_log_changes
    if "audit_log_changes" in tables:
        existing_indexes = {
            idx.get("name") for idx in inspector.get_indexes("audit_log_changes")
        }
        idx_name = op.f("ix_audit_log_changes_audit_log_id")
        if idx_name in existing_indexes:
            op.drop_index(idx_name, table_name="audit_log_changes")
        op.drop_table("audit_log_changes")
