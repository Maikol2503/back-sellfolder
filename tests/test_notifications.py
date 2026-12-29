import io

from fastapi.testclient import TestClient
from PIL import Image


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _make_sample_jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (60, 60), color=(20, 140, 130)).save(buf, format="JPEG")
    return buf.getvalue()


def test_notifications_persist_when_product_is_sold_and_permanently_deleted(
    client: TestClient,
) -> None:
    owner = client.post(
        "/api/auth/register",
        json={
            "email": "owner_notif@example.com",
            "password": "Password123",
            "full_name": "Maikol",
            "store_name": "Tienda Notif",
        },
    ).json()
    hdr_owner = _auth_header(owner["tokens"]["access_token"])

    # Invitar a dos empleadas (Novia y Mamá)
    inv_1 = client.post(
        "/api/team/invitations",
        headers=hdr_owner,
        json={"label": "Novia", "invited_email": "novia_notif@example.com"},
    ).json()
    novia = client.post(
        "/api/team/invitations/accept-register",
        json={
            "token": inv_1["invite_token"],
            "email": "novia_notif@example.com",
            "password": "Password123",
            "full_name": "Novia",
        },
    ).json()
    hdr_novia = _auth_header(novia["tokens"]["access_token"])

    inv_2 = client.post(
        "/api/team/invitations",
        headers=hdr_owner,
        json={"label": "Mamá", "invited_email": "mama_notif@example.com"},
    ).json()
    mama = client.post(
        "/api/team/invitations/accept-register",
        json={
            "token": inv_2["invite_token"],
            "email": "mama_notif@example.com",
            "password": "Password123",
            "full_name": "Mamá",
        },
    ).json()
    hdr_mama = _auth_header(mama["tokens"]["access_token"])

    # Dueño crea producto #1234 con 2 grupos distintos
    garment = client.post(
        "/api/products",
        headers=hdr_owner,
        json={"code": "1234", "name": "Chaqueta Vintage"},
    ).json()
    g1 = client.post(f"/api/products/{garment['id']}/folders", headers=hdr_owner, json={}).json()
    g2 = client.post(f"/api/products/{garment['id']}/folders", headers=hdr_owner, json={}).json()

    up = client.post(
        f"/api/folders/{g1['id']}/photos",
        headers=hdr_owner,
        files=[
            ("files", ("chaqueta_portada.jpg", _make_sample_jpeg(), "image/jpeg")),
            ("files", ("chaqueta_2.jpg", _make_sample_jpeg(), "image/jpeg")),
            ("files", ("chaqueta_3.jpg", _make_sample_jpeg(), "image/jpeg")),
        ],
    )
    assert up.status_code == 201
    cover_photo_id = up.json()[0]["id"]

    # Novia aparta Grupo 1 y Mamá aparta Grupo 2
    assert client.post(f"/api/folders/{g1['id']}/take", headers=hdr_novia).status_code == 200
    assert client.post(f"/api/folders/{g2['id']}/take", headers=hdr_mama).status_code == 200

    # Verificar filtro taken_by_user_id=me y por usuario
    mine_novia = client.get("/api/products?taken_by_user_id=me", headers=hdr_novia).json()
    assert mine_novia["total"] == 1
    assert mine_novia["items"][0]["id"] == garment["id"]

    # Dueño marca el producto como vendido -> Novia y Mamá reciben notificación PRODUCT_SOLD
    sold_res = client.patch(
        f"/api/products/{garment['id']}",
        headers=hdr_owner,
        json={"status": "sold"},
    )
    assert sold_res.status_code == 200

    # Dueño manda a papelera el producto vendido: todas las fotos van a papelera
    assert client.delete(f"/api/products/{garment['id']}", headers=hdr_owner).status_code == 204
    trash_after_sold = client.get("/api/photos?only_trashed=true", headers=hdr_owner).json()
    assert trash_after_sold["total"] == 3
    # La foto de portada sigue accesible para notificaciones
    assert client.get(f"/api/photos/{cover_photo_id}/file", headers=hdr_novia).status_code == 200

    # Luego el dueño borra definitivamente el producto de la papelera
    assert client.delete(f"/api/products/{garment['id']}/permanent", headers=hdr_owner).status_code == 204

    # Aunque el producto ya no existe en BD, Novia y Mamá conservan su notificación intacta
    unread_novia = client.get("/api/notifications/unread-count", headers=hdr_novia).json()
    assert unread_novia["unread_count"] == 1

    notif_novia = client.get("/api/notifications", headers=hdr_novia).json()
    assert notif_novia["total"] == 1
    item_n = notif_novia["items"][0]
    assert item_n["event_type"] == "PRODUCT_SOLD"
    assert item_n["entity_type"] == "product"
    assert item_n["product_id"] is None  # Producto ya eliminado
    assert item_n["product_code"] == "1234"
    assert item_n["product_name"] == "Chaqueta Vintage"
    assert item_n["reference_code"] == "1234"
    assert item_n["reference_title"] == "Chaqueta Vintage"
    assert item_n["reference_subtitle"] == "Carpeta 1"
    assert item_n["folder_number"] == 1
    assert item_n["actor_name"] == "Maikol"
    assert item_n["thumbnail_data_url"].startswith("data:image/jpeg;base64,")
    assert "Maikol" in item_n["message"]
    assert "Carpeta 1" in item_n["message"]

    notif_mama = client.get("/api/notifications", headers=hdr_mama).json()
    assert notif_mama["total"] == 1
    assert notif_mama["items"][0]["folder_number"] == 2

    # Marcar como leída
    read_res = client.post(f"/api/notifications/{item_n['id']}/read", headers=hdr_novia)
    assert read_res.status_code == 200
    assert read_res.json()["is_read"] is True
    assert client.get("/api/notifications/unread-count", headers=hdr_novia).json()["unread_count"] == 0

    # Segundo caso: producto aún disponible eliminado directamente por el dueño -> PRODUCT_DELETED
    garment_2 = client.post(
        "/api/products",
        headers=hdr_owner,
        json={"code": "5678", "name": "Bolso Negro"},
    ).json()
    g2_1 = client.post(f"/api/products/{garment_2['id']}/folders", headers=hdr_owner, json={}).json()
    assert client.post(f"/api/folders/{g2_1['id']}/take", headers=hdr_mama).status_code == 200
    assert client.delete(f"/api/products/{garment_2['id']}", headers=hdr_owner).status_code == 204

    mama_unread = client.get("/api/notifications?only_unread=true", headers=hdr_mama).json()
    assert mama_unread["total"] == 2
    assert mama_unread["items"][0]["event_type"] == "PRODUCT_DELETED"
    assert mama_unread["items"][0]["product_code"] == "5678"

    # Marcar todas como leídas
    all_read = client.post("/api/notifications/read-all", headers=hdr_mama).json()
    assert all_read["marked_count"] == 2
    assert client.get("/api/notifications/unread-count", headers=hdr_mama).json()["unread_count"] == 0


def test_web_push_delivers_with_high_urgency_across_workspaces_and_supports_test_endpoint(
    client: TestClient,
    monkeypatch,
) -> None:
    from app.core.config import settings
    from app.services import notification_service

    monkeypatch.setattr(settings, "VAPID_PUBLIC_KEY", "test_pub_key")
    monkeypatch.setattr(settings, "VAPID_PRIVATE_KEY", "test_priv_key")
    monkeypatch.setattr(settings, "VAPID_CLAIM_EMAIL", "mailto:soporte@sellfolder.com")

    sent_pushes: list[dict] = []

    def fake_webpush(**kwargs):
        sent_pushes.append(kwargs)

    monkeypatch.setattr(notification_service, "webpush", fake_webpush)

    owner = client.post(
        "/api/auth/register",
        json={
            "email": "owner_push@example.com",
            "password": "Password123",
            "full_name": "Maikol",
            "store_name": "Tienda Push 1",
        },
    ).json()
    hdr_owner = _auth_header(owner["tokens"]["access_token"])

    inv = client.post(
        "/api/team/invitations",
        headers=hdr_owner,
        json={"label": "Laura", "invited_email": "laura_push@example.com"},
    ).json()
    laura = client.post(
        "/api/team/invitations/accept-register",
        json={
            "token": inv["invite_token"],
            "email": "laura_push@example.com",
            "password": "Password123",
            "full_name": "Laura",
        },
    ).json()
    hdr_laura = _auth_header(laura["tokens"]["access_token"])

    # Laura crea un segundo espacio y registra la suscripción push mientras está en ese otro espacio
    laura_own = client.post(
        "/api/auth/create-store",
        headers=hdr_laura,
        json={"store_name": "Espacio Laura"},
    ).json()
    hdr_laura_own = _auth_header(laura_own["tokens"]["access_token"])

    sub_res = client.post(
        "/api/notifications/push/subscribe",
        headers=hdr_laura_own,
        json={
            "endpoint": "https://fcm.googleapis.com/fcm/send/device-1",
            "keys": {"p256dh": "pub_key_1", "auth": "auth_1"},
        },
    )
    assert sub_res.status_code == 204

    # Probar endpoint /push/test
    test_res = client.post("/api/notifications/push/test", headers=hdr_laura_own)
    assert test_res.status_code == 200
    assert test_res.json() == {"sent_count": 1}
    assert len(sent_pushes) == 1
    assert sent_pushes[0]["headers"] == {"Urgency": "high"}

    # En Tienda Push 1, Laura aparta una carpeta y el dueño la marca vendida -> Laura recibe push aunque su suscripción se guardó en Espacio Laura
    prod = client.post(
        "/api/products",
        headers=hdr_owner,
        json={"code": "9090", "name": "Abrigo Lana"},
    ).json()
    fld = client.post(f"/api/products/{prod['id']}/folders", headers=hdr_owner, json={}).json()
    assert client.post(f"/api/folders/{fld['id']}/take", headers=hdr_laura).status_code == 200

    assert (
        client.patch(
            f"/api/products/{prod['id']}",
            headers=hdr_owner,
            json={"status": "sold"},
        ).status_code
        == 200
    )

    assert len(sent_pushes) == 2
    assert sent_pushes[1]["headers"] == {"Urgency": "high"}
    assert "9090" in sent_pushes[1]["data"]


def test_multidomain_notifications_sale_shipment_and_migration_d4f9b2e61a08(
    tmp_path,
) -> None:
    import importlib.util
    from pathlib import Path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    import sqlalchemy as sa
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import sessionmaker

    from app.db.base import Base
    import app.models  # noqa: F401
    from app.models.tenant import Tenant
    from app.models.user import User
    from app.services.notification_service import NotificationService

    # 1. Verificar create_domain_notification para sale y shipment (sin JSON)
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)

    with SessionLocal() as db:
        u = User(email="multi_notif@example.com", password_hash="h", full_name="Operador")
        db.add(u)
        db.flush()
        t = Tenant(name="Tienda Multi", slug="tienda-multi", owner_id=u.id)
        db.add(t)
        db.flush()

        svc = NotificationService(db)
        sale_n = svc.create_domain_notification(
            tenant_id=t.id,
            recipient_user_id=u.id,
            entity_type="sale",
            event_type="SALE_REGISTERED",
            title="Nueva venta #VNT-42",
            message="Se registró una venta en Vinted.",
            actor_user_id=u.id,
            actor_name="Operador",
            sale_id="sale-uuid-42",
            reference_code="VNT-42",
            reference_title="Chaqueta Cuero",
            reference_subtitle="Vinted · 35.00 EUR",
            send_push=False,
        )
        ship_n = svc.create_domain_notification(
            tenant_id=t.id,
            recipient_user_id=u.id,
            entity_type="shipment",
            event_type="SHIPMENT_PACKED",
            title="Envío empaquetado #VNT-42",
            message="El paquete quedó listo para recogida.",
            actor_name="Pedro",
            shipment_id="ship-uuid-42",
            reference_code="VNT-42",
            reference_title="Chaqueta Cuero",
            reference_subtitle="Correos · Empaquetado",
            send_push=False,
        )
        db.commit()

        assert sale_n.entity_type == "sale"
        assert sale_n.sale_id == "sale-uuid-42"
        assert sale_n.reference_subtitle == "Vinted · 35.00 EUR"
        assert ship_n.entity_type == "shipment"
        assert ship_n.shipment_id == "ship-uuid-42"
        assert ship_n.actor_name == "Pedro"

    # 2. Verificar migración Alembic d4f9b2e61a08 (backfill + idempotencia + downgrade)
    db_file = tmp_path / "notif_multidomain_migration.sqlite"
    mig_engine = create_engine(f"sqlite:///{db_file}")
    with mig_engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE notifications ("
                "id VARCHAR(36) PRIMARY KEY, "
                "tenant_id VARCHAR(36) NOT NULL, "
                "recipient_user_id VARCHAR(36) NOT NULL, "
                "product_id VARCHAR(36), "
                "event_type VARCHAR(40) NOT NULL, "
                "title VARCHAR(200) NOT NULL, "
                "message TEXT NOT NULL, "
                "product_code VARCHAR(64), "
                "product_name VARCHAR(200), "
                "folder_number INTEGER, "
                "actor_name VARCHAR(120), "
                "thumbnail_data_url TEXT, "
                "is_read BOOLEAN NOT NULL)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO notifications "
                "(id, tenant_id, recipient_user_id, event_type, title, message, "
                "product_code, product_name, folder_number, actor_name, is_read) "
                "VALUES ('n1', 't1', 'u1', 'PRODUCT_SOLD', 'Vendido', 'Msg', "
                "'1234', 'Chaqueta', 2, 'Maikol', 0)"
            )
        )

    mig_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "d4f9b2e61a08_generalize_notifications_multidomain.py"
    )
    spec = importlib.util.spec_from_file_location("mig_d4f9b2e61a08", mig_path)
    assert spec is not None and spec.loader is not None
    mig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig)

    def _run(fn) -> None:
        with mig_engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                fn()

    _run(mig.upgrade)
    with mig_engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT entity_type, reference_code, reference_title, reference_subtitle "
                "FROM notifications WHERE id = 'n1'"
            )
        ).fetchone()
    assert row == ("product", "1234", "Chaqueta", "Carpeta 2")

    # Idempotencia
    _run(mig.upgrade)

    # Downgrade limpio
    _run(mig.downgrade)
    cols_after = {c["name"] for c in sa.inspect(mig_engine).get_columns("notifications")}
    for removed in (
        "entity_type",
        "sale_id",
        "shipment_id",
        "reference_code",
        "reference_title",
        "reference_subtitle",
    ):
        assert removed not in cols_after
