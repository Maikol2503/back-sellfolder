import asyncio
import io
from pathlib import Path
import time
from typing import Any

from fastapi import BackgroundTasks
from PIL import Image
import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.deps import AuthContext
from app.core.config import settings
from app.core.events import (
    DomainEventBus,
    ProductMarkedSold,
    SaleRegistered,
    ShipmentPacked,
    ShipmentShipped,
    event_bus,
)
from app.core.permissions import ALL_PERMISSION_CODES
from app.db.base import Base
import app.models  # noqa: F401
from app.models.audit_log import AuditLog
from app.models.folder import Folder
from app.models.notification import Notification, PushSubscription
from app.models.photo import Photo
from app.models.product import Product
from app.models.tenant import Tenant
from app.models.tenant_member import TenantMember
from app.models.user import User
from app.schemas.team import CreateInvitationRequest
from app.services import (
    catalog_service,
    email_service,
    notification_service,
    photo_service,
    storage_service,
)
from app.services.catalog_service import CatalogService
from app.services.photo_service import PhotoService
from app.services.storage_service import LocalDiskStorageBackend
from app.services.team_service import TeamService


def _make_jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (80, 80), (20, 120, 200)).save(buf, format="JPEG")
    return buf.getvalue()


def _make_test_session_local():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _enable_fk(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)


def test_domain_event_bus_supports_all_events_and_custom_queue_adapter() -> None:
    bus = DomainEventBus()
    received: list[Any] = []
    queued_jobs: list[tuple] = []

    class FakeRedisArqQueue:
        def enqueue(self, func, *args, **kwargs) -> None:
            queued_jobs.append((func, args, kwargs))

    bus.subscribe(ProductMarkedSold, lambda e: received.append(("sold", e.product_id)))
    bus.subscribe(SaleRegistered, lambda e: received.append(("sale", e.sale_id)))
    bus.subscribe(ShipmentPacked, lambda e: received.append(("packed", e.shipment_id)))
    bus.subscribe(ShipmentShipped, lambda e: received.append(("shipped", e.tracking_number)))

    q = FakeRedisArqQueue()
    bus.publish(ProductMarkedSold(tenant_id="t1", product_id="p1"), task_queue=q)
    bus.publish(SaleRegistered(tenant_id="t1", sale_id="s1"), task_queue=q)
    bus.publish(ShipmentPacked(tenant_id="t1", shipment_id="sh1"), task_queue=q)
    bus.publish(
        ShipmentShipped(tenant_id="t1", shipment_id="sh1", tracking_number="TRK-99"),
        task_queue=q,
    )

    # Nada ejecutado síncronamente hasta que el worker consuma la cola
    assert len(queued_jobs) == 4
    assert received == []

    for fn, args, kwargs in queued_jobs:
        fn(*args, **kwargs)

    assert received == [
        ("sold", "p1"),
        ("sale", "s1"),
        ("packed", "sh1"),
        ("shipped", "TRK-99"),
    ]


def test_mark_product_sold_responds_under_200ms_without_waiting_for_slow_web_push(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    SessionLocal = _make_test_session_local()
    test_storage = LocalDiskStorageBackend(base_dir=tmp_path / "uploads")
    monkeypatch.setattr(storage_service, "storage_backend", test_storage)
    monkeypatch.setattr(photo_service, "storage_backend", test_storage)
    monkeypatch.setattr(catalog_service, "storage_backend", test_storage)

    monkeypatch.setattr(settings, "VAPID_PUBLIC_KEY", "pub")
    monkeypatch.setattr(settings, "VAPID_PRIVATE_KEY", "priv")
    monkeypatch.setattr(settings, "VAPID_CLAIM_EMAIL", "mailto:soporte@sellfolder.com")

    sent_pushes: list[dict[str, Any]] = []

    def slow_webpush(**kwargs):
        time.sleep(0.45)  # Simula latencia HTTPS lenta de FCM / Apple Push (450 ms)
        sent_pushes.append(kwargs)

    monkeypatch.setattr(notification_service, "webpush", slow_webpush)

    published_events: list[ProductMarkedSold] = []
    event_bus.subscribe(ProductMarkedSold, lambda e: published_events.append(e))

    try:
        with SessionLocal() as db:
            owner = User(email="fast_owner@example.com", password_hash="h", full_name="Maikol")
            seller = User(email="fast_seller@example.com", password_hash="h", full_name="Laura")
            db.add_all([owner, seller])
            db.flush()

            tenant = Tenant(name="Tienda Fast", slug="tienda-fast", owner_id=owner.id)
            db.add(tenant)
            db.flush()

            owner_m = TenantMember(tenant_id=tenant.id, user_id=owner.id, is_owner=True)
            seller_m = TenantMember(tenant_id=tenant.id, user_id=seller.id, is_owner=False)
            db.add_all([owner_m, seller_m])
            db.flush()

            db.add(
                PushSubscription(
                    user_id=seller.id,
                    tenant_id=tenant.id,
                    endpoint="https://fcm.googleapis.com/fcm/send/slow-device",
                    p256dh="k",
                    auth="a",
                )
            )

            product = Product(tenant_id=tenant.id, code="FAST-1", name="Abrigo", status="available")
            db.add(product)
            db.flush()

            folder = Folder(
                tenant_id=tenant.id,
                product_id=product.id,
                folder_number=1,
                title="Abrigo",
                description="Desc",
                price=25,
                is_taken=True,
                taken_by_user_id=seller.id,
            )
            db.add(folder)
            db.flush()

            key = f"tenants/{tenant.id}/products/{product.id}/folders/{folder.id}/cover.jpg"
            test_storage.save_bytes(key, _make_jpeg(), "image/jpeg")
            db.add(
                Photo(
                    tenant_id=tenant.id,
                    product_id=product.id,
                    folder_id=folder.id,
                    storage_key=key,
                    original_filename="cover.jpg",
                    mime_type="image/jpeg",
                    file_size_bytes=100,
                    width=80,
                    height=80,
                    position=1,
                    sha256_hash="0" * 64,
                )
            )
            db.commit()

            ctx = AuthContext(
                user=owner,
                tenant=tenant,
                membership=owner_m,
                scopes=frozenset(ALL_PERMISSION_CODES),
            )
            bg_tasks = BackgroundTasks()

            # 1. Marcar vendido debe responder en <200 ms SIN esperar a slow_webpush (450 ms)
            t0 = time.monotonic()
            detail = CatalogService(db).update_product_status(
                ctx=ctx,
                product_id=product.id,
                next_status="sold",
                background_tasks=bg_tasks,
            )
            elapsed_ms = (time.monotonic() - t0) * 1000.0

            assert detail.status == "sold"
            assert elapsed_ms < 200.0, f"Demasiado lento: {elapsed_ms:.1f} ms"
            assert len(sent_pushes) == 0  # Push aún no se ejecutó en el ciclo síncrono
            assert len(published_events) == 0  # Handler de evento encolado en BackgroundTasks

            # Notificación y log de auditoría YA están persistidos inmediatamente en BD
            notifs = db.scalars(select(Notification).where(Notification.tenant_id == tenant.id)).all()
            logs = db.scalars(
                select(AuditLog).where(
                    AuditLog.tenant_id == tenant.id,
                    AuditLog.action == "PRODUCT_STATUS_CHANGED",
                )
            ).all()
            assert len(notifs) == 1
            assert notifs[0].thumbnail_data_url is None  # Miniatura diferida a BackgroundTasks
            assert len(logs) == 1

            # 2. Al ejecutarse BackgroundTasks tras enviar la respuesta HTTP, se genera miniatura,
            #    se envía Web Push y se dispara ProductMarkedSold
            asyncio.run(bg_tasks())

            assert len(sent_pushes) == 1
            assert len(published_events) == 1
            assert published_events[0].product_id == product.id

        with SessionLocal() as verify_db:
            updated_notif = verify_db.scalar(select(Notification))
            assert updated_notif is not None
            assert updated_notif.thumbnail_data_url is not None
            assert updated_notif.thumbnail_data_url.startswith("data:image/jpeg;base64,")
    finally:
        event_bus.clear_subscribers()


def test_bulk_r2_delete_and_invitation_email_run_in_background_tasks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    SessionLocal = _make_test_session_local()
    test_storage = LocalDiskStorageBackend(base_dir=tmp_path / "uploads")
    monkeypatch.setattr(storage_service, "storage_backend", test_storage)
    monkeypatch.setattr(photo_service, "storage_backend", test_storage)

    monkeypatch.setattr(settings, "RESEND_API_KEY", "re_test_123")
    delivered_emails: list[str] = []

    def slow_resend(**kwargs):
        time.sleep(0.35)
        delivered_emails.append(kwargs["to_email"])

    monkeypatch.setattr(email_service, "_deliver_resend_message", slow_resend)

    with SessionLocal() as db:
        owner = User(email="bg_owner@example.com", password_hash="h", full_name="Maikol")
        db.add(owner)
        db.flush()
        tenant = Tenant(name="Tienda BG", slug="tienda-bg", owner_id=owner.id)
        db.add(tenant)
        db.flush()
        owner_m = TenantMember(tenant_id=tenant.id, user_id=owner.id, is_owner=True)
        db.add(owner_m)
        db.flush()

        prod = Product(tenant_id=tenant.id, code="BG-1", name="Pantalón")
        db.add(prod)
        db.flush()

        key = f"tenants/{tenant.id}/products/{prod.id}/trash_photo.jpg"
        test_storage.save_bytes(key, _make_jpeg(), "image/jpeg")
        photo = Photo(
            tenant_id=tenant.id,
            product_id=prod.id,
            folder_id=None,
            storage_key=key,
            original_filename="trash_photo.jpg",
            mime_type="image/jpeg",
            file_size_bytes=100,
            width=80,
            height=80,
            position=1,
            sha256_hash="1" * 64,
        )
        photo.deleted_at = prod.created_at
        db.add(photo)
        db.commit()

        ctx = AuthContext(
            user=owner,
            tenant=tenant,
            membership=owner_m,
            scopes=frozenset(ALL_PERMISSION_CODES),
        )

        # 1. Vaciar papelera encola borrado físico en R2/disco fuera del ciclo síncrono
        bg_trash = BackgroundTasks()
        res = PhotoService(db).empty_trash(ctx=ctx, background_tasks=bg_trash)
        assert res.processed_count == 1
        assert (tmp_path / "uploads" / key).exists()  # Aún no borrado síncronamente
        asyncio.run(bg_trash())
        assert not (tmp_path / "uploads" / key).exists()  # Borrado al ejecutar BackgroundTasks

        # 2. Invitación por correo encola Resend fuera del ciclo síncrono (<200 ms)
        bg_email = BackgroundTasks()
        t0 = time.monotonic()
        inv_res = TeamService(db).create_invitation(
            ctx=ctx,
            payload=CreateInvitationRequest(label="Ana", invited_email="ana_bg@example.com"),
            background_tasks=bg_email,
        )
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        assert inv_res.email_sent is True
        assert elapsed_ms < 200.0
        assert delivered_emails == []
        asyncio.run(bg_email())
        assert delivered_emails == ["ana_bg@example.com"]
