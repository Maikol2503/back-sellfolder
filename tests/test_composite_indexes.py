import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
import sqlalchemy as sa
from sqlalchemy import create_engine, text
from sqlalchemy.dialects import mysql
from sqlalchemy.schema import CreateIndex

from app.db.base import Base
import app.models  # noqa: F401 - Registra todos los modelos en Base.metadata


EXPECTED_COMPOSITE_INDEXES = {
    "products": {
        "ix_products_tenant_deleted_status_created": [
            "tenant_id",
            "deleted_at",
            "status",
            "created_at",
        ],
    },
    "folders": {
        "ix_folders_tenant_product_deleted_number": [
            "tenant_id",
            "product_id",
            "deleted_at",
            "folder_number",
        ],
    },
    "photos": {
        "ix_photos_tenant_folder_deleted_position": [
            "tenant_id",
            "folder_id",
            "deleted_at",
            "position",
        ],
    },
    "notifications": {
        "ix_notifications_tenant_recipient_read_created": [
            "tenant_id",
            "recipient_user_id",
            "is_read",
            "created_at",
        ],
    },
    "audit_logs": {
        "ix_audit_logs_tenant_created": [
            "tenant_id",
            "created_at",
        ],
        "ix_audit_logs_tenant_action_created": [
            "tenant_id",
            "action",
            "created_at",
        ],
    },
}


def _load_migration_module():
    mig_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "d7f2a9c41b83_add_tenant_composite_indexes.py"
    )
    spec = importlib.util.spec_from_file_location("mig_d7f2a9c41b83", mig_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_models_define_composite_indexes_and_compile_for_mysql_and_explain() -> None:
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    inspector = sa.inspect(engine)

    # 1. Verificar que los 6 índices existen en el esquema creado por Base.metadata
    for table_name, expected in EXPECTED_COMPOSITE_INDEXES.items():
        actual = {
            idx["name"]: idx["column_names"]
            for idx in inspector.get_indexes(table_name)
        }
        for idx_name, cols in expected.items():
            assert idx_name in actual, f"Falta índice {idx_name} en {table_name}"
            assert actual[idx_name] == cols

    # 2. Verificar compilación DDL para MySQL/TiDB con cláusula DESC en los índices temporales
    mysql_dialect = mysql.dialect()
    compiled_ddl: dict[str, str] = {}
    for table_name in EXPECTED_COMPOSITE_INDEXES:
        table = Base.metadata.tables[table_name]
        for idx in table.indexes:
            if idx.name in EXPECTED_COMPOSITE_INDEXES[table_name]:
                compiled_ddl[idx.name] = str(CreateIndex(idx).compile(dialect=mysql_dialect))

    assert "created_at DESC" in compiled_ddl["ix_products_tenant_deleted_status_created"]
    assert "created_at DESC" in compiled_ddl["ix_notifications_tenant_recipient_read_created"]
    assert "created_at DESC" in compiled_ddl["ix_audit_logs_tenant_created"]
    assert "created_at DESC" in compiled_ddl["ix_audit_logs_tenant_action_created"]

    # 3. Verificar en EXPLAIN QUERY PLAN que las consultas principales usan cada índice compuesto
    queries_and_indexes = [
        (
            "SELECT id FROM products WHERE tenant_id = 't1' AND deleted_at IS NULL "
            "AND status = 'available' ORDER BY created_at DESC LIMIT 50",
            "ix_products_tenant_deleted_status_created",
        ),
        (
            "SELECT id FROM folders WHERE tenant_id = 't1' AND product_id = 'p1' "
            "AND deleted_at IS NULL ORDER BY folder_number ASC LIMIT 20",
            "ix_folders_tenant_product_deleted_number",
        ),
        (
            "SELECT id FROM photos WHERE tenant_id = 't1' AND folder_id = 'f1' "
            "AND deleted_at IS NULL ORDER BY position ASC",
            "ix_photos_tenant_folder_deleted_position",
        ),
        (
            "SELECT id FROM notifications WHERE tenant_id = 't1' AND recipient_user_id = 'u1' "
            "AND is_read = 0 ORDER BY created_at DESC LIMIT 30",
            "ix_notifications_tenant_recipient_read_created",
        ),
        (
            "SELECT id FROM audit_logs WHERE tenant_id = 't1' "
            "ORDER BY created_at DESC LIMIT 50",
            "ix_audit_logs_tenant_created",
        ),
        (
            "SELECT id FROM audit_logs WHERE tenant_id = 't1' AND action = 'PRODUCT_CREATED' "
            "ORDER BY created_at DESC LIMIT 50",
            "ix_audit_logs_tenant_action_created",
        ),
    ]

    with engine.connect() as conn:
        for sql, expected_index in queries_and_indexes:
            plan_rows = conn.execute(text(f"EXPLAIN QUERY PLAN {sql}")).fetchall()
            plan_text = " | ".join(str(row[-1]) for row in plan_rows)
            assert expected_index in plan_text, (
                f"Se esperaba índice {expected_index}, plan obtenido: {plan_text}"
            )
            assert "USE TEMP B-TREE FOR ORDER BY" not in plan_text, (
                f"Ordenación fuera de índice inesperada para {expected_index}: {plan_text}"
            )


def test_alembic_migration_d7f2a9c41b83_upgrade_idempotent_and_downgrade(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "composite_idx_migration.sqlite"
    engine = create_engine(f"sqlite:///{db_file}")

    # Crear tablas base sin los nuevos índices compuestos (estado en c4a8d1f73e21)
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE products ("
                "id VARCHAR(36) PRIMARY KEY, tenant_id VARCHAR(36), "
                "deleted_at DATETIME, status VARCHAR(20), created_at DATETIME)"
            )
        )
        conn.execute(
            text(
                "CREATE TABLE folders ("
                "id VARCHAR(36) PRIMARY KEY, tenant_id VARCHAR(36), "
                "product_id VARCHAR(36), deleted_at DATETIME, folder_number INTEGER)"
            )
        )
        conn.execute(
            text(
                "CREATE TABLE photos ("
                "id VARCHAR(36) PRIMARY KEY, tenant_id VARCHAR(36), "
                "folder_id VARCHAR(36), deleted_at DATETIME, position INTEGER)"
            )
        )
        conn.execute(
            text(
                "CREATE TABLE notifications ("
                "id VARCHAR(36) PRIMARY KEY, tenant_id VARCHAR(36), "
                "recipient_user_id VARCHAR(36), is_read BOOLEAN, created_at DATETIME)"
            )
        )
        conn.execute(
            text(
                "CREATE TABLE audit_logs ("
                "id VARCHAR(36) PRIMARY KEY, tenant_id VARCHAR(36), "
                "action VARCHAR(64), created_at DATETIME)"
            )
        )

    mig = _load_migration_module()

    def _run(fn) -> None:
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                fn()

    # 1. Upgrade inicial
    _run(mig.upgrade)

    insp = sa.inspect(engine)
    for table_name, expected in EXPECTED_COMPOSITE_INDEXES.items():
        actual = {idx["name"]: idx["column_names"] for idx in insp.get_indexes(table_name)}
        for idx_name, cols in expected.items():
            assert actual.get(idx_name) == cols

    # 2. Idempotencia: re-ejecutar upgrade no falla
    _run(mig.upgrade)

    # 3. Downgrade elimina los 6 índices limpiamente
    _run(mig.downgrade)
    insp_after = sa.inspect(engine)
    for table_name, expected in EXPECTED_COMPOSITE_INDEXES.items():
        actual_names = {idx["name"] for idx in insp_after.get_indexes(table_name)}
        for idx_name in expected:
            assert idx_name not in actual_names

    # 4. Downgrade idempotente y re-upgrade limpio
    _run(mig.downgrade)
    _run(mig.upgrade)
    insp_final = sa.inspect(engine)
    for table_name, expected in EXPECTED_COMPOSITE_INDEXES.items():
        actual_names = {idx["name"] for idx in insp_final.get_indexes(table_name)}
        for idx_name in expected:
            assert idx_name in actual_names
