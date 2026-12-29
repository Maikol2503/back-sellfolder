from decimal import Decimal
import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient
import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
from app.db.base import Base
from app.models.folder import Folder
from app.models.notification import PushSubscription
from app.models.product import Product
from app.models.tenant import Tenant
from app.models.user import User
from app.repositories.folder_repository import FolderRepository
from app.services import notification_service


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _load_migration_module():
    mig_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "c4a8d1f73e21_harden_push_subscriptions_fk_and_folder_uniqueness.py"
    )
    spec = importlib.util.spec_from_file_location("mig_c4a8d1f73e21", mig_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_push_subscription_survives_workspace_deletion_for_other_active_stores(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "VAPID_PUBLIC_KEY", "test_pub_key")
    monkeypatch.setattr(settings, "VAPID_PRIVATE_KEY", "test_priv_key")
    monkeypatch.setattr(settings, "VAPID_CLAIM_EMAIL", "mailto:soporte@sellfolder.com")

    sent_pushes: list[dict] = []
    monkeypatch.setattr(notification_service, "webpush", lambda **kwargs: sent_pushes.append(kwargs))

    owner_a = client.post(
        "/api/auth/register",
        json={
            "email": "owner_a_push@example.com",
            "password": "Password123",
            "full_name": "Dueño A",
            "store_name": "Tienda A",
        },
    ).json()
    hdr_a = _auth_header(owner_a["tokens"]["access_token"])

    inv = client.post(
        "/api/team/invitations",
        headers=hdr_a,
        json={"label": "Marta", "invited_email": "marta_push@example.com"},
    ).json()
    marta = client.post(
        "/api/team/invitations/accept-register",
        json={
            "token": inv["invite_token"],
            "email": "marta_push@example.com",
            "password": "Password123",
            "full_name": "Marta",
        },
    ).json()
    hdr_marta_a = _auth_header(marta["tokens"]["access_token"])

    # Marta crea su propia tienda B y suscribe su dispositivo Web Push desde tienda B
    marta_b = client.post(
        "/api/auth/create-store",
        headers=hdr_marta_a,
        json={"store_name": "Tienda B Temporal"},
    ).json()
    hdr_marta_b = _auth_header(marta_b["tokens"]["access_token"])

    assert (
        client.post(
            "/api/notifications/push/subscribe",
            headers=hdr_marta_b,
            json={
                "endpoint": "https://fcm.googleapis.com/fcm/send/marta-device-1",
                "keys": {"p256dh": "pub_marta", "auth": "auth_marta"},
            },
        ).status_code
        == 204
    )

    # Marta elimina su Tienda B -> su suscripción Push debe conservarse (tenant_id=NULL) para Tienda A
    del_ws = client.delete("/api/settings/workspace", headers=hdr_marta_b)
    assert del_ws.status_code == 200
    assert del_ws.json()["switched_auth"] is not None

    # En Tienda A, Marta aparta una carpeta y Dueño A marca vendido -> Marta sigue recibiendo Web Push
    prod = client.post(
        "/api/products",
        headers=hdr_a,
        json={"code": "SKU-PUSH-1", "name": "Chaqueta"},
    ).json()
    fld = client.post(f"/api/products/{prod['id']}/folders", headers=hdr_a, json={}).json()
    assert client.post(f"/api/folders/{fld['id']}/take", headers=hdr_marta_a).status_code == 200

    assert (
        client.patch(
            f"/api/products/{prod['id']}",
            headers=hdr_a,
            json={"status": "sold"},
        ).status_code
        == 200
    )

    assert len(sent_pushes) == 1
    assert sent_pushes[0]["subscription_info"]["endpoint"] == "https://fcm.googleapis.com/fcm/send/marta-device-1"
    assert "SKU-PUSH-1" in sent_pushes[0]["data"]


def test_db_level_push_subscription_set_null_and_folder_unique_constraint() -> None:
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def _enable_fk(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)

    with SessionLocal() as db:
        user = User(email="db_fk@example.com", password_hash="hash", full_name="User FK")
        db.add(user)
        db.flush()

        tenant_1 = Tenant(name="T1", slug="t1", owner_id=user.id)
        tenant_2 = Tenant(name="T2", slug="t2", owner_id=user.id)
        db.add_all([tenant_1, tenant_2])
        db.flush()

        sub = PushSubscription(
            user_id=user.id,
            tenant_id=tenant_1.id,
            endpoint="https://push.example/dev-1",
            p256dh="k1",
            auth="a1",
        )
        db.add(sub)
        db.commit()

        # Al borrar tenant_1 directamente en BD, FK ON DELETE SET NULL mantiene la suscripción viva
        db.delete(tenant_1)
        db.commit()

        db.expire_all()
        reloaded = db.scalar(select(PushSubscription).where(PushSubscription.id == sub.id))
        assert reloaded is not None
        assert reloaded.tenant_id is None
        assert reloaded.user_id == user.id

        # UNIQUE(product_id, folder_number): impide duplicar folder_number en el mismo producto
        prod_1 = Product(tenant_id=tenant_2.id, code="P1")
        prod_2 = Product(tenant_id=tenant_2.id, code="P2")
        db.add_all([prod_1, prod_2])
        db.flush()

        f1 = Folder(
            tenant_id=tenant_2.id,
            product_id=prod_1.id,
            folder_number=1,
            title="A",
            description="A",
            price=Decimal("10.00"),
        )
        # Mismo folder_number en otro producto sí es válido
        f2_other_prod = Folder(
            tenant_id=tenant_2.id,
            product_id=prod_2.id,
            folder_number=1,
            title="B",
            description="B",
            price=Decimal("10.00"),
        )
        db.add_all([f1, f2_other_prod])
        db.commit()

        dup_folder = Folder(
            tenant_id=tenant_2.id,
            product_id=prod_1.id,
            folder_number=1,
            title="C",
            description="C",
            price=Decimal("10.00"),
        )
        db.add(dup_folder)
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()


def test_folder_creation_retries_on_concurrent_number_collision(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = client.post(
        "/api/auth/register",
        json={
            "email": "folder_race@example.com",
            "password": "Password123",
            "full_name": "Race Owner",
            "store_name": "Tienda Race",
        },
    ).json()
    hdr = _auth_header(owner["tokens"]["access_token"])

    prod = client.post("/api/products", headers=hdr, json={"code": "RACE-1"}).json()
    first = client.post(f"/api/products/{prod['id']}/folders", headers=hdr, json={})
    assert first.status_code == 201
    assert first.json()["folder_number"] == 1

    # Simular que el primer intento devuelve folder_number=1 (colisión concurrente) y el segundo devuelve 2
    original_next = FolderRepository.next_folder_number
    calls = {"count": 0}

    def flaky_next(self: FolderRepository, tenant_id: str, product_id: str) -> int:
        calls["count"] += 1
        if calls["count"] == 1:
            return 1
        return original_next(self, tenant_id, product_id)

    monkeypatch.setattr(FolderRepository, "next_folder_number", flaky_next)

    second = client.post(f"/api/products/{prod['id']}/folders", headers=hdr, json={})
    assert second.status_code == 201
    assert second.json()["folder_number"] == 2
    assert calls["count"] == 2

    # Si siempre colisiona, devuelve 409 limpio (nunca 500)
    monkeypatch.setattr(FolderRepository, "next_folder_number", lambda self, tid, pid: 1)
    conflict = client.post(f"/api/products/{prod['id']}/folders", headers=hdr, json={})
    assert conflict.status_code == 409


def test_product_sku_uniqueness_and_trash_release_rules(client: TestClient) -> None:
    owner = client.post(
        "/api/auth/register",
        json={
            "email": "sku_rules@example.com",
            "password": "Password123",
            "full_name": "SKU Owner",
            "store_name": "Tienda SKU",
        },
    ).json()
    hdr = _auth_header(owner["tokens"]["access_token"])

    p1 = client.post("/api/products", headers=hdr, json={"code": "SKU-100"}).json()
    p2 = client.post("/api/products", headers=hdr, json={"code": "SKU-200"}).json()

    # Colisión con producto activo en create y update
    dup_create = client.post("/api/products", headers=hdr, json={"code": "SKU-100"})
    assert dup_create.status_code == 409
    assert "activo" in dup_create.json()["detail"].lower()

    dup_update = client.patch(f"/api/products/{p2['id']}", headers=hdr, json={"code": "SKU-100"})
    assert dup_update.status_code == 409
    assert "activo" in dup_update.json()["detail"].lower()

    # Enviar p1 a la papelera: su SKU queda reservado hasta restaurar o purgar
    assert client.delete(f"/api/products/{p1['id']}", headers=hdr).status_code == 204

    trashed_create = client.post("/api/products", headers=hdr, json={"code": "SKU-100"})
    assert trashed_create.status_code == 409
    assert "papelera" in trashed_create.json()["detail"].lower()

    trashed_update = client.patch(
        f"/api/products/{p2['id']}",
        headers=hdr,
        json={"code": "SKU-100"},
    )
    assert trashed_update.status_code == 409
    assert "papelera" in trashed_update.json()["detail"].lower()

    # Restaurar p1 desde papelera funciona sin conflictos manteniendo SKU-100
    restored = client.post(f"/api/products/{p1['id']}/restore", headers=hdr)
    assert restored.status_code == 200
    assert restored.json()["code"] == "SKU-100"

    # Enviar p1 de nuevo a papelera y vaciar papelera (incluso con 0 fotos) -> libera SKU-100
    assert client.delete(f"/api/products/{p1['id']}", headers=hdr).status_code == 204
    assert client.delete("/api/photos/trash/empty", headers=hdr).status_code == 200

    reused_update = client.patch(
        f"/api/products/{p2['id']}",
        headers=hdr,
        json={"code": "SKU-100"},
    )
    assert reused_update.status_code == 200
    assert reused_update.json()["code"] == "SKU-100"


def test_alembic_migration_c4a8d1f73e21_upgrade_idempotent_and_downgrade(tmp_path: Path) -> None:
    db_file = tmp_path / "migration_test.sqlite"
    engine = create_engine(f"sqlite:///{db_file}")

    @event.listens_for(engine, "connect")
    def _enable_fk(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    # Construir esquema previo exacto (estado en revisión b9e5c3d02f16)
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE users (
                    id VARCHAR(36) PRIMARY KEY
                );
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE tenants (
                    id VARCHAR(36) PRIMARY KEY,
                    owner_id VARCHAR(36) NOT NULL,
                    FOREIGN KEY(owner_id) REFERENCES users(id)
                );
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE products (
                    id VARCHAR(36) PRIMARY KEY,
                    tenant_id VARCHAR(36) NOT NULL,
                    FOREIGN KEY(tenant_id) REFERENCES tenants(id) ON DELETE CASCADE
                );
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE folders (
                    id VARCHAR(36) PRIMARY KEY,
                    tenant_id VARCHAR(36) NOT NULL,
                    product_id VARCHAR(36) NOT NULL,
                    folder_number INTEGER NOT NULL,
                    FOREIGN KEY(tenant_id) REFERENCES tenants(id) ON DELETE CASCADE,
                    FOREIGN KEY(product_id) REFERENCES products(id) ON DELETE CASCADE
                );
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE push_subscriptions (
                    id VARCHAR(36) PRIMARY KEY,
                    user_id VARCHAR(36) NOT NULL,
                    tenant_id VARCHAR(36) NOT NULL,
                    endpoint TEXT NOT NULL,
                    p256dh VARCHAR(255) NOT NULL,
                    auth VARCHAR(255) NOT NULL,
                    created_at DATETIME NOT NULL,
                    updated_at DATETIME NOT NULL,
                    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE,
                    FOREIGN KEY(tenant_id) REFERENCES tenants(id) ON DELETE CASCADE
                );
                """
            )
        )
        conn.execute(text("INSERT INTO users (id) VALUES ('u1')"))
        conn.execute(text("INSERT INTO tenants (id, owner_id) VALUES ('t1', 'u1')"))
        conn.execute(text("INSERT INTO products (id, tenant_id) VALUES ('p1', 't1')"))
        conn.execute(
            text(
                "INSERT INTO folders (id, tenant_id, product_id, folder_number) "
                "VALUES ('f1', 't1', 'p1', 1)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO push_subscriptions "
                "(id, user_id, tenant_id, endpoint, p256dh, auth, created_at, updated_at) "
                "VALUES ('s1', 'u1', 't1', 'https://push/1', 'k', 'a', '2026-12-29', '2026-12-29')"
            )
        )

    mig = _load_migration_module()

    def _run(fn) -> None:
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                fn()

    # 1. Aplicar upgrade
    _run(mig.upgrade)

    insp = sa.inspect(engine)
    cols = {c["name"]: c for c in insp.get_columns("push_subscriptions")}
    assert cols["tenant_id"]["nullable"] is True
    push_tenant_fks = [
        fk
        for fk in insp.get_foreign_keys("push_subscriptions")
        if fk.get("constrained_columns") == ["tenant_id"]
    ]
    assert len(push_tenant_fks) == 1
    assert (push_tenant_fks[0].get("options") or {}).get("ondelete", "").upper() == "SET NULL"

    folder_uqs = insp.get_unique_constraints("folders")
    assert any(
        uq.get("name") == "uq_folders_product_folder_number"
        and uq.get("column_names") == ["product_id", "folder_number"]
        for uq in folder_uqs
    )

    # 2. Idempotencia: volver a ejecutar upgrade no falla ni duplica restricciones
    _run(mig.upgrade)

    # 3. Verificar en vivo que borrar tenant t1 deja s1 con tenant_id=NULL y no lo borra
    with engine.begin() as conn:
        # Eliminar producto y carpeta antes de probar duplicidad / borrado de tenant
        with pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO folders (id, tenant_id, product_id, folder_number) "
                    "VALUES ('f_dup', 't1', 'p1', 1)"
                )
            )
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM tenants WHERE id = 't1'"))
        row = conn.execute(
            text("SELECT user_id, tenant_id FROM push_subscriptions WHERE id = 's1'")
        ).fetchone()
        assert row == ("u1", None)

    # 4. Aplicar downgrade y verificar reversión limpia
    _run(mig.downgrade)
    insp_after = sa.inspect(engine)
    cols_after = {c["name"]: c for c in insp_after.get_columns("push_subscriptions")}
    assert cols_after["tenant_id"]["nullable"] is False
    push_fks_after = [
        fk
        for fk in insp_after.get_foreign_keys("push_subscriptions")
        if fk.get("constrained_columns") == ["tenant_id"]
    ]
    assert len(push_fks_after) == 1
    assert (push_fks_after[0].get("options") or {}).get("ondelete", "").upper() == "CASCADE"
    assert not any(
        uq.get("name") == "uq_folders_product_folder_number"
        for uq in insp_after.get_unique_constraints("folders")
    )
