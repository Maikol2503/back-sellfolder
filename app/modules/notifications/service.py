import base64
from dataclasses import dataclass, field
from datetime import datetime, timezone
import io
import json
import logging
from typing import Any, Callable, Literal, Optional

from fastapi import BackgroundTasks, HTTPException, status
from PIL import Image, ImageOps
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext
from app.core.config import settings
from app.core.events import (
    build_isolated_session_factory,
    resolve_task_queue,
    run_delete_storage_keys_job,
    run_notification_post_effects_job,
)
from app.models.folder import Folder
from app.modules.notifications.models import Notification, PushSubscription
from app.models.photo import Photo
from app.models.product import Product
from app.modules.notifications.repository import NotificationRepository
from app.modules.notifications.schemas import (
    MarkAllReadResponse,
    NotificationListResponse,
    NotificationRead,
    PushSubscriptionCreate,
    UnreadCountResponse,
    VapidPublicKeyResponse,
)
from app.shared.storage import backend as storage_service

logger = logging.getLogger(__name__)

try:
    from pywebpush import WebPushException, webpush
except ImportError:  # pragma: no cover
    webpush = None  # type: ignore[assignment]
    WebPushException = Exception  # type: ignore[misc, assignment]

EventKind = Literal["PRODUCT_SOLD", "PRODUCT_DELETED"]


@dataclass
class NotificationDispatchBatch:
    """Lote de post-efectos lentos (miniaturas Base64 + Web Push) listos para encolar tras commit."""

    tenant_id: str
    created_count: int = 0
    thumbnail_tasks: list[tuple[str, str]] = field(default_factory=list)
    push_tasks: list[dict[str, Any]] = field(default_factory=list)

    def enqueue(
        self,
        *,
        db: Session,
        background_tasks: Optional[BackgroundTasks] = None,
        storage_keys_to_delete: Optional[list[str]] = None,
        storage_delete_fn: Optional[Callable[[str], None]] = None,
    ) -> None:
        queue = resolve_task_queue(background_tasks=background_tasks)
        if not self.thumbnail_tasks and not self.push_tasks:
            if storage_keys_to_delete:
                queue.enqueue(
                    run_delete_storage_keys_job,
                    tenant_id=self.tenant_id,
                    storage_keys=storage_keys_to_delete,
                    delete_fn=storage_delete_fn,
                )
            return

        session_factory = build_isolated_session_factory(db)
        queue.enqueue(
            run_notification_post_effects_job,
            session_factory=session_factory,
            tenant_id=self.tenant_id,
            thumbnail_tasks=self.thumbnail_tasks,
            push_tasks=self.push_tasks,
            storage_keys_to_delete=storage_keys_to_delete,
            storage_delete_fn=storage_delete_fn,
        )


def _build_thumbnail_data_url(storage_key: str) -> Optional[str]:
    """Genera una miniatura JPEG ligera (128x128 px) para conservar la foto en la notificación."""
    try:
        raw = storage_service.storage_backend.read_bytes(storage_key)
        with Image.open(io.BytesIO(raw)) as img:
            transposed = ImageOps.exif_transpose(img)
            if transposed.mode in {"RGBA", "LA"} or (
                transposed.mode == "P" and "transparency" in transposed.info
            ):
                rgba = transposed.convert("RGBA")
                bg = Image.new("RGB", rgba.size, (255, 255, 255))
                bg.paste(rgba, mask=rgba.split()[3])
                rgb = bg
            else:
                rgb = transposed.convert("RGB")
            rgb.thumbnail((128, 128), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=76, optimize=True)
            b64 = base64.b64encode(buf.getvalue()).decode("ascii")
            return f"data:image/jpeg;base64,{b64}"
    except Exception:
        return None


class NotificationService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = NotificationRepository(db)

    @staticmethod
    def _product_label(product: Product) -> str:
        ignored = {"Prenda sin título", "Producto sin título", ""}
        clean_name = (product.name or "").strip()
        if product.code and clean_name not in ignored:
            return f"#{product.code} · {clean_name}"
        if product.code:
            return f"Producto #{product.code}"
        if clean_name not in ignored:
            return clean_name
        return "Producto sin código"

    def _find_cover_photo_for_product_or_folders(
        self,
        tenant_id: str,
        product_id: str,
        preferred_folder_ids: list[str],
    ) -> Optional[Photo]:
        """Busca primero la portada de la carpeta apartada; si no tiene, usa la portada general del producto."""
        if preferred_folder_ids:
            stmt_fld = (
                select(Photo)
                .where(
                    Photo.tenant_id == tenant_id,
                    Photo.product_id == product_id,
                    Photo.folder_id.in_(preferred_folder_ids),
                    Photo.deleted_at.is_(None),
                )
                .order_by(Photo.position.asc(), Photo.created_at.asc())
                .limit(1)
            )
            found = self.db.scalar(stmt_fld)
            if found is not None:
                return found

        stmt_any = (
            select(Photo)
            .where(
                Photo.tenant_id == tenant_id,
                Photo.product_id == product_id,
                Photo.deleted_at.is_(None),
            )
            .order_by(Photo.position.asc(), Photo.created_at.asc())
            .limit(1)
        )
        return self.db.scalar(stmt_any)

    def prepare_product_holder_notifications(
        self,
        tenant_id: str,
        product: Product,
        actor_user_id: str,
        actor_name: str,
        event_type: EventKind,
        sale_id: Optional[str] = None,
    ) -> NotificationDispatchBatch:
        """
        Inserta las filas `notifications` dentro de la transacción activa sin ejecutar I/O lento
        (sin leer R2 para miniaturas Base64 ni llamar a FCM/Apple Push). Devuelve el lote de
        post-efectos para encolar fuera del ciclo HTTP tras `db.commit()`.
        """
        batch = NotificationDispatchBatch(tenant_id=tenant_id)
        stmt = (
            select(Folder)
            .where(
                Folder.tenant_id == tenant_id,
                Folder.product_id == product.id,
                Folder.deleted_at.is_(None),
                Folder.is_taken.is_(True),
                Folder.taken_by_user_id.is_not(None),
                Folder.taken_by_user_id != actor_user_id,
            )
            .order_by(Folder.folder_number.asc())
        )
        taken_folders = list(self.db.scalars(stmt).all())
        if not taken_folders:
            return batch

        label = self._product_label(product)
        folders_by_user: dict[str, list[Folder]] = {}
        for fld in taken_folders:
            uid = fld.taken_by_user_id
            if uid:
                folders_by_user.setdefault(uid, []).append(fld)

        for recipient_id, user_folders in folders_by_user.items():
            folder_nums = ", ".join(f"Carpeta {f.folder_number}" for f in user_folders)
            first_folder_num = user_folders[0].folder_number
            apartada_word = "apartada" if len(user_folders) == 1 else "apartadas"

            cover_photo = self._find_cover_photo_for_product_or_folders(
                tenant_id=tenant_id,
                product_id=product.id,
                preferred_folder_ids=[f.id for f in user_folders],
            )
            cover_photo_id = cover_photo.id if cover_photo is not None else None

            if event_type == "PRODUCT_SOLD":
                title = f"Vendido: {label}"
                message = (
                    f"{actor_name} marcó como vendido {label} ({folder_nums} que tenías {apartada_word}). "
                    f"Retíralo de las plataformas de venta donde lo tengas publicado."
                )
            else:
                title = f"Producto eliminado: {label}"
                message = (
                    f"{actor_name} eliminó {label} ({folder_nums} que tenías {apartada_word}). "
                    f"Revísalo y bórralo de tus anuncios si ya no está disponible."
                )

            notif = Notification(
                tenant_id=tenant_id,
                recipient_user_id=recipient_id,
                actor_user_id=actor_user_id,
                entity_type="product",
                product_id=product.id,
                sale_id=sale_id,
                event_type=event_type,
                title=title[:200],
                message=message,
                reference_code=product.code,
                reference_title=product.name,
                reference_subtitle=folder_nums[:200],
                product_code=product.code,
                product_name=product.name,
                folder_number=first_folder_num,
                actor_name=actor_name,
                cover_photo_id=cover_photo_id,
                thumbnail_data_url=None,
                is_read=False,
            )
            self.repo.add(notif)
            self.db.flush()

            batch.created_count += 1
            if cover_photo is not None:
                batch.thumbnail_tasks.append((notif.id, cover_photo.storage_key))
            batch.push_tasks.append(
                {
                    "user_id": recipient_id,
                    "title": title[:200],
                    "body": message,
                    "url": "/notifications",
                }
            )

        return batch

    def notify_product_holders(
        self,
        tenant_id: str,
        product: Product,
        actor_user_id: str,
        actor_name: str,
        event_type: EventKind,
        background_tasks: Optional[BackgroundTasks] = None,
    ) -> int:
        """
        Wrapper retrocompatible: prepara notificaciones y encola post-efectos.
        Para llamadas dentro de una transacción con commit posterior, preferir
        `prepare_product_holder_notifications` + `batch.enqueue(...)` tras `db.commit()`.
        """
        batch = self.prepare_product_holder_notifications(
            tenant_id=tenant_id,
            product=product,
            actor_user_id=actor_user_id,
            actor_name=actor_name,
            event_type=event_type,
        )
        batch.enqueue(db=self.db, background_tasks=background_tasks)
        return batch.created_count

    def create_domain_notification(
        self,
        *,
        tenant_id: str,
        recipient_user_id: str,
        entity_type: Literal["product", "sale", "shipment"],
        event_type: str,
        title: str,
        message: str,
        actor_user_id: Optional[str] = None,
        actor_name: Optional[str] = None,
        product_id: Optional[str] = None,
        sale_id: Optional[str] = None,
        shipment_id: Optional[str] = None,
        reference_code: Optional[str] = None,
        reference_title: Optional[str] = None,
        reference_subtitle: Optional[str] = None,
        cover_photo_id: Optional[str] = None,
        thumbnail_data_url: Optional[str] = None,
        push_url: str = "/notifications",
        send_push: bool = True,
        background_tasks: Optional[BackgroundTasks] = None,
    ) -> Notification:
        """Crea una notificación persistente multidominio (producto, venta o envío) sin JSON."""
        notif = Notification(
            tenant_id=tenant_id,
            recipient_user_id=recipient_user_id,
            actor_user_id=actor_user_id,
            entity_type=entity_type,
            product_id=product_id,
            sale_id=sale_id,
            shipment_id=shipment_id,
            event_type=event_type,
            title=title[:200],
            message=message,
            reference_code=reference_code[:80] if reference_code else None,
            reference_title=reference_title[:200] if reference_title else None,
            reference_subtitle=reference_subtitle[:200] if reference_subtitle else None,
            product_code=reference_code[:64] if (entity_type == "product" and reference_code) else None,
            product_name=reference_title[:200] if (entity_type == "product" and reference_title) else None,
            actor_name=actor_name[:120] if actor_name else None,
            cover_photo_id=cover_photo_id,
            thumbnail_data_url=thumbnail_data_url,
            is_read=False,
        )
        self.repo.add(notif)
        self.db.flush()
        if send_push:
            if background_tasks is not None:
                NotificationDispatchBatch(
                    tenant_id=tenant_id,
                    created_count=1,
                    push_tasks=[
                        {
                            "user_id": recipient_user_id,
                            "title": title[:200],
                            "body": message,
                            "url": push_url,
                        }
                    ],
                ).enqueue(db=self.db, background_tasks=background_tasks)
            else:
                self._send_web_push(
                    tenant_id=tenant_id,
                    user_id=recipient_user_id,
                    title=title[:200],
                    body=message,
                    url=push_url,
                )
        return notif

    def list_notifications(
        self,
        ctx: AuthContext,
        only_unread: bool = False,
        limit: int = 30,
        offset: int = 0,
    ) -> NotificationListResponse:
        purged = self.repo.purge_old_for_user(ctx.tenant.id, ctx.user.id)
        if purged > 0:
            self.db.commit()

        rows, total, unread_count = self.repo.list_for_user(
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            only_unread=only_unread,
            limit=limit,
            offset=offset,
        )

        missing_product_ids = {
            r.product_id
            for r in rows
            if r.product_id and not r.thumbnail_data_url and not r.cover_photo_id
        }
        fallback_covers: dict[str, str] = {}
        if missing_product_ids:
            photo_rows = list(
                self.db.scalars(
                    select(Photo)
                    .where(
                        Photo.tenant_id == ctx.tenant.id,
                        Photo.product_id.in_(missing_product_ids),
                    )
                    .order_by(
                        Photo.deleted_at.is_(None).desc(),
                        Photo.position.asc(),
                        Photo.created_at.asc(),
                    )
                ).all()
            )
            for p in photo_rows:
                if p.product_id not in fallback_covers:
                    fallback_covers[p.product_id] = p.id

        items: list[NotificationRead] = []
        for r in rows:
            dto = NotificationRead.model_validate(r)
            if not dto.cover_photo_id and r.product_id and r.product_id in fallback_covers:
                dto.cover_photo_id = fallback_covers[r.product_id]
            items.append(dto)

        return NotificationListResponse(
            items=items,
            total=total,
            unread_count=unread_count,
            limit=limit,
            offset=offset,
            has_more=(offset + len(rows)) < total,
        )

    def get_unread_count(self, ctx: AuthContext) -> UnreadCountResponse:
        return UnreadCountResponse(
            unread_count=self.repo.count_unread(ctx.tenant.id, ctx.user.id)
        )

    def mark_read(self, ctx: AuthContext, notification_id: str) -> NotificationRead:
        notif = self.repo.get_by_id_for_user(ctx.tenant.id, ctx.user.id, notification_id)
        if notif is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Notificación no encontrada.",
            )
        if not notif.is_read:
            notif.is_read = True
            notif.read_at = datetime.now(timezone.utc)
            self.db.commit()
            self.db.refresh(notif)
        return NotificationRead.model_validate(notif)

    def mark_all_read(self, ctx: AuthContext) -> MarkAllReadResponse:
        count = self.repo.mark_all_read(ctx.tenant.id, ctx.user.id)
        self.db.commit()
        return MarkAllReadResponse(marked_count=count)

    def get_vapid_public_key(self) -> VapidPublicKeyResponse:
        key = (settings.VAPID_PUBLIC_KEY or "").strip() or None
        return VapidPublicKeyResponse(public_key=key)

    def save_push_subscription(
        self,
        ctx: AuthContext,
        payload: PushSubscriptionCreate,
    ) -> None:
        existing = (
            self.db.query(PushSubscription)
            .filter(
                PushSubscription.user_id == ctx.user.id,
                PushSubscription.endpoint == payload.endpoint,
            )
            .first()
        )
        if existing is not None:
            existing.tenant_id = ctx.tenant.id
            existing.p256dh = payload.keys.p256dh
            existing.auth = payload.keys.auth
        else:
            self.db.add(
                PushSubscription(
                    user_id=ctx.user.id,
                    tenant_id=ctx.tenant.id,
                    endpoint=payload.endpoint,
                    p256dh=payload.keys.p256dh,
                    auth=payload.keys.auth,
                )
            )
        self.db.commit()

    def send_test_push(self, ctx: AuthContext) -> dict[str, int]:
        """Envía una notificación Web Push real de prueba a todos los dispositivos del usuario."""
        sent = self._send_web_push(
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            title="SellFolder · Aviso de prueba",
            body="Las notificaciones en segundo plano están activas en este dispositivo.",
            url="/notifications",
            tag=f"sf-test-{ctx.user.id}",
        )
        self.db.commit()
        return {"sent_count": sent}

    def delete_push_subscription(self, ctx: AuthContext, endpoint: str) -> None:
        (
            self.db.query(PushSubscription)
            .filter(
                PushSubscription.user_id == ctx.user.id,
                PushSubscription.endpoint == endpoint,
            )
            .delete(synchronize_session=False)
        )
        self.db.commit()

    def _send_web_push(
        self,
        tenant_id: str,
        user_id: str,
        title: str,
        body: str,
        url: str = "/notifications",
        tag: Optional[str] = None,
    ) -> int:
        if webpush is None:
            logger.warning("pywebpush no está instalado; omitiendo envío Web Push.")
            return 0
        priv = (settings.VAPID_PRIVATE_KEY or "").strip().replace("\\n", "\n")
        if not priv:
            logger.warning("VAPID_PRIVATE_KEY no configurada; omitiendo envío Web Push.")
            return 0

        # Buscar todas las suscripciones activas del usuario (puede estar viendo otro espacio en ese momento)
        subs = (
            self.db.query(PushSubscription)
            .filter(PushSubscription.user_id == user_id)
            .all()
        )
        if not subs:
            return 0

        payload_json = json.dumps(
            {
                "title": title,
                "body": body,
                "url": url,
                "tag": tag or f"sf-{tenant_id}-{user_id}",
            }
        )
        claim = (settings.VAPID_CLAIM_EMAIL or "mailto:soporte@sellfolder.com").strip()
        sent_count = 0
        for sub in subs:
            try:
                webpush(
                    subscription_info={
                        "endpoint": sub.endpoint,
                        "keys": {
                            "p256dh": sub.p256dh,
                            "auth": sub.auth,
                        },
                    },
                    data=payload_json,
                    vapid_private_key=priv,
                    vapid_claims={"sub": claim},
                    ttl=86400,
                    headers={"Urgency": "high"},
                )
                sent_count += 1
            except WebPushException as exc:
                status_code = getattr(getattr(exc, "response", None), "status_code", None)
                if status_code in (404, 410):
                    self.db.delete(sub)
                else:
                    logger.warning("Error enviando Web Push a %s: %s", user_id, exc)
            except Exception as exc:
                logger.warning("Error inesperado enviando Web Push: %s", exc)
        return sent_count
