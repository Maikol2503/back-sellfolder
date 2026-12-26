import base64
from datetime import datetime, timezone
import io
from typing import Literal, Optional

from fastapi import HTTPException, status
from PIL import Image, ImageOps
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext
from app.models.garment import Garment
from app.models.notification import Notification
from app.models.photo import Photo
from app.models.photo_group import PhotoGroup
from app.repositories.notification_repository import NotificationRepository
from app.schemas.notification import (
    MarkAllReadResponse,
    NotificationListResponse,
    NotificationRead,
    UnreadCountResponse,
)
from app.services import storage_service

EventKind = Literal["GARMENT_SOLD", "GARMENT_DELETED"]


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
    def _garment_label(garment: Garment) -> str:
        ignored = {"Prenda sin título", "Producto sin título", ""}
        clean_name = (garment.name or "").strip()
        if garment.code and clean_name not in ignored:
            return f"#{garment.code} · {clean_name}"
        if garment.code:
            return f"Producto #{garment.code}"
        if clean_name not in ignored:
            return clean_name
        return "Producto sin código"

    def _find_cover_photo_for_garment_or_groups(
        self,
        tenant_id: str,
        garment_id: str,
        preferred_group_ids: list[str],
    ) -> Optional[Photo]:
        """Busca primero la portada del grupo apartado; si no tiene, usa la portada general del producto."""
        if preferred_group_ids:
            stmt_grp = (
                select(Photo)
                .where(
                    Photo.tenant_id == tenant_id,
                    Photo.garment_id == garment_id,
                    Photo.group_id.in_(preferred_group_ids),
                    Photo.deleted_at.is_(None),
                )
                .order_by(Photo.position.asc(), Photo.created_at.asc())
                .limit(1)
            )
            found = self.db.scalar(stmt_grp)
            if found is not None:
                return found

        stmt_any = (
            select(Photo)
            .where(
                Photo.tenant_id == tenant_id,
                Photo.garment_id == garment_id,
                Photo.deleted_at.is_(None),
            )
            .order_by(Photo.position.asc(), Photo.created_at.asc())
            .limit(1)
        )
        return self.db.scalar(stmt_any)

    def notify_garment_holders(
        self,
        tenant_id: str,
        garment: Garment,
        actor_user_id: str,
        actor_name: str,
        event_type: EventKind,
    ) -> int:
        """
        Genera una notificación persistente para cada miembro (distinto de quien ejecuta la acción)
        que tenga algún grupo de fotos apartado en este producto.
        """
        stmt = (
            select(PhotoGroup)
            .where(
                PhotoGroup.tenant_id == tenant_id,
                PhotoGroup.garment_id == garment.id,
                PhotoGroup.deleted_at.is_(None),
                PhotoGroup.is_taken.is_(True),
                PhotoGroup.taken_by_user_id.is_not(None),
                PhotoGroup.taken_by_user_id != actor_user_id,
            )
            .order_by(PhotoGroup.group_number.asc())
        )
        taken_groups = list(self.db.scalars(stmt).all())
        if not taken_groups:
            return 0

        label = self._garment_label(garment)
        groups_by_user: dict[str, list[PhotoGroup]] = {}
        for grp in taken_groups:
            uid = grp.taken_by_user_id
            if uid:
                groups_by_user.setdefault(uid, []).append(grp)

        # Caché local por photo_id para no regenerar la misma miniatura varias veces
        thumb_cache: dict[str, Optional[str]] = {}
        created_count = 0

        for recipient_id, user_groups in groups_by_user.items():
            group_nums = ", ".join(f"Grupo {g.group_number}" for g in user_groups)
            first_group_num = user_groups[0].group_number

            cover_photo = self._find_cover_photo_for_garment_or_groups(
                tenant_id=tenant_id,
                garment_id=garment.id,
                preferred_group_ids=[g.id for g in user_groups],
            )
            cover_photo_id: Optional[str] = None
            thumb_data_url: Optional[str] = None
            if cover_photo is not None:
                cover_photo_id = cover_photo.id
                if cover_photo.id not in thumb_cache:
                    thumb_cache[cover_photo.id] = _build_thumbnail_data_url(cover_photo.storage_key)
                thumb_data_url = thumb_cache[cover_photo.id]

            if event_type == "GARMENT_SOLD":
                title = f"Vendido: {label}"
                message = (
                    f"{actor_name} marcó como vendido {label} ({group_nums} que tenías apartado). "
                    f"Retíralo de Vinted o de otras plataformas si aún lo tienes publicado."
                )
            else:
                title = f"Producto eliminado: {label}"
                message = (
                    f"{actor_name} eliminó {label} ({group_nums} que tenías apartado). "
                    f"Revísalo y bórralo de tus anuncios si ya no está disponible."
                )

            self.repo.add(
                Notification(
                    tenant_id=tenant_id,
                    recipient_user_id=recipient_id,
                    actor_user_id=actor_user_id,
                    garment_id=garment.id,
                    event_type=event_type,
                    title=title[:200],
                    message=message,
                    garment_code=garment.code,
                    garment_name=garment.name,
                    group_number=first_group_num,
                    actor_name=actor_name,
                    cover_photo_id=cover_photo_id,
                    thumbnail_data_url=thumb_data_url,
                    is_read=False,
                )
            )
            created_count += 1

        if created_count > 0:
            self.db.flush()
        return created_count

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

        # Respaldo para notificaciones antiguas (incluye fotos en papelera cuya portada sigue conservada)
        missing_garment_ids = {
            r.garment_id
            for r in rows
            if r.garment_id and not r.thumbnail_data_url and not r.cover_photo_id
        }
        fallback_covers: dict[str, str] = {}
        if missing_garment_ids:
            photo_rows = list(
                self.db.scalars(
                    select(Photo)
                    .where(
                        Photo.tenant_id == ctx.tenant.id,
                        Photo.garment_id.in_(missing_garment_ids),
                    )
                    .order_by(
                        Photo.deleted_at.is_(None).desc(),
                        Photo.position.asc(),
                        Photo.created_at.asc(),
                    )
                ).all()
            )
            for p in photo_rows:
                if p.garment_id not in fallback_covers:
                    fallback_covers[p.garment_id] = p.id

        items: list[NotificationRead] = []
        for r in rows:
            dto = NotificationRead.model_validate(r)
            if not dto.cover_photo_id and r.garment_id and r.garment_id in fallback_covers:
                dto.cover_photo_id = fallback_covers[r.garment_id]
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
