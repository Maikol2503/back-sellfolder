import importlib.util
import json
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient
import sqlalchemy as sa
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.orm import sessionmaker

from app.db.base import Base
import app.models  # noqa: F401
from app.models.audit_log import AuditLog, AuditLogChange


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _load_migration_module():
    mig_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "e2b5c8a14d90_remove_json_columns_and_add_audit_log_changes.py"
    )
    spec = importlib.util.spec_from_file_location("mig_e2b5c8a14d90", mig_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_schema_has_zero_json_columns_and_audit_log_changes_cascades() -> None:
    # 1. Ninguna tabla del modelo tiene columnas JSON ni las columnas retiradas
    for table_name, table in Base.metadata.tables.items():
        for col in table.columns:
            assert not isinstance(col.type, sa.JSON), (
                f"Columna JSON prohibida encontrada: {table_name}.{col.name}"
            )

    assert "details" not in Base.metadata.tables["audit_logs"].columns
    assert "extra_settings" not in Base.metadata.tables["tenant_settings"].columns
    assert "audit_log_changes" in Base.metadata.tables

    # 2. Verificar CASCADE de audit_logs -> audit_log_changes en BD
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def _enable_fk(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)

    with SessionLocal() as db:
        log_entry = AuditLog(action="PRODUCT_STATUS_CHANGED", entity_type="product", entity_id="p1")
        db.add(log_entry)
        db.flush()

        change = AuditLogChange(
            audit_log_id=log_entry.id,
            field_name="status",
            old_value="available",
            new_value="sold",
        )
        db.add(change)
        db.commit()

        assert len(db.scalars(select(AuditLogChange)).all()) == 1

        db.delete(log_entry)
        db.commit()

        assert len(db.scalars(select(AuditLogChange)).all()) == 0


def test_audit_api_persists_normalized_changes_without_json(client: TestClient) -> None:
    owner = client.post(
        "/api/auth/register",
        json={
            "email": "audit_rel@example.com",
            "password": "Password123",
            "full_name": "Audit Owner",
            "store_name": "Tienda Audit",
        },
    ).json()
    hdr = _auth_header(owner["tokens"]["access_token"])

    product = client.post(
        "/api/products",
        headers=hdr,
        json={"code": "AUD-1", "name": "Cazadora"},
    ).json()

    status_res = client.post(
        f"/api/products/{product['id']}/status",
        headers=hdr,
        json={"status": "sold"},
    )
    assert status_res.status_code == 200

    audit_res = client.get("/api/audit", headers=hdr)
    assert audit_res.status_code == 200
    items = audit_res.json()["items"]

    status_log = next(item for item in items if item["action"] == "PRODUCT_STATUS_CHANGED")
    assert status_log["changes"] == [
        {"field_name": "status", "old_value": "available", "new_value": "sold"}
    ]
    assert status_log["details"] == {"status": "sold"}

    create_log = next(item for item in items if item["action"] == "PRODUCT_CREATED")
    changes_by_field = {c["field_name"]: c for c in create_log["changes"]}
    assert changes_by_field["code"]["new_value"] == "AUD-1"
    assert changes_by_field["name"]["new_value"] == "Cazadora"
    assert create_log["details"]["code"] == "AUD-1"
    assert create_log["details"]["name"] == "Cazadora"


def test_alembic_migration_e2b5c8a14d90_migrates_data_is_idempotent_and_downgrades(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "zero_json_migration.sqlite"
    engine = create_engine(f"sqlite:///{db_file}")

    @event.listens_for(engine, "connect")
    def _enable_fk(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE audit_logs ("
                "id VARCHAR(36) PRIMARY KEY, "
                "tenant_id VARCHAR(36), "
                "user_id VARCHAR(36), "
                "action VARCHAR(64) NOT NULL, "
                "entity_type VARCHAR(64), "
                "entity_id VARCHAR(36), "
                "details TEXT, "
                "ip_address VARCHAR(45), "
                "created_at DATETIME NOT NULL)"
            )
        )
        conn.execute(
            text(
                "CREATE TABLE tenant_settings ("
                "id VARCHAR(36) PRIMARY KEY, "
                "tenant_id VARCHAR(36) NOT NULL, "
                "extra_settings TEXT)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO audit_logs (id, tenant_id, action, details, created_at) "
                "VALUES (:id, 't1', :action, :details, '2026-12-29 12:00:00')"
            ),
            [
                {
                    "id": "log-1",
                    "action": "PRODUCT_CREATED",
                    "details": json.dumps({"code": "1234", "name": "Camisa"}),
                },
                {
                    "id": "log-2",
                    "action": "PRODUCT_STATUS_CHANGED",
                    "details": json.dumps({"from": "available", "to": "sold"}),
                },
                {
                    "id": "log-3",
                    "action": "LEGACY_BROKEN_JSON",
                    "details": "{not-valid-json",
                },
            ],
        )
        conn.execute(
            text(
                "INSERT INTO tenant_settings (id, tenant_id, extra_settings) "
                "VALUES ('ts-1', 't1', '{}')"
            )
        )

    mig = _load_migration_module()

    def _run(fn) -> None:
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                fn()

    # 1. Upgrade: migra datos JSON a audit_log_changes y elimina ambas columnas JSON
    _run(mig.upgrade)

    insp = sa.inspect(engine)
    assert "audit_log_changes" in insp.get_table_names()
    assert "details" not in {c["name"] for c in insp.get_columns("audit_logs")}
    assert "extra_settings" not in {c["name"] for c in insp.get_columns("tenant_settings")}

    with engine.connect() as conn:
        changes = conn.execute(
            text(
                "SELECT audit_log_id, field_name, old_value, new_value "
                "FROM audit_log_changes ORDER BY audit_log_id, field_name"
            )
        ).fetchall()

    assert changes == [
        ("log-1", "code", None, "1234"),
        ("log-1", "name", None, "Camisa"),
        ("log-2", "status", "available", "sold"),
    ]

    # 2. Idempotencia: volver a ejecutar upgrade no falla ni duplica filas
    _run(mig.upgrade)
    with engine.connect() as conn:
        count_after = conn.execute(text("SELECT COUNT(*) FROM audit_log_changes")).scalar()
    assert count_after == 3

    # 3. Downgrade: restaura columnas y reconstruye details desde audit_log_changes
    _run(mig.downgrade)
    insp_down = sa.inspect(engine)
    assert "audit_log_changes" not in insp_down.get_table_names()
    assert "details" in {c["name"] for c in insp_down.get_columns("audit_logs")}
    assert "extra_settings" in {c["name"] for c in insp_down.get_columns("tenant_settings")}

    with engine.connect() as conn:
        restored = dict(
            conn.execute(text("SELECT id, details FROM audit_logs")).fetchall()
        )
    assert json.loads(restored["log-1"]) == {"code": "1234", "name": "Camisa"}
    assert json.loads(restored["log-2"]) == {"status": "sold"}
