from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

from fastapi import HTTPException, status
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.api.deps import AuthContext
from app.models.garment import Garment
from app.models.photo_group import PhotoGroup
from app.repositories.audit_repository import AuditRepository
from app.repositories.garment_repository import GarmentRepository, GarmentWithStats
from app.repositories.photo_group_repository import PhotoGroupRepository
from app.repositories.photo_repository import PhotoRepository
from app.schemas.catalog import (
    CreateGarmentRequest,
    CreatePhotoGroupRequest,
    GarmentDetailRead,
    GarmentListResponse,
    GarmentSummaryRead,
    PhotoGroupListResponse,
    PhotoGroupRead,
    PhotoRead,
    TakenByUserRead,
    TakePhotoGroupRequest,
    UpdateGarmentRequest,
    UpdatePhotoGroupRequest,
)
from app.services.notification_service import NotificationService
from app.services.storage_service import storage_backend


class CatalogService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.garments = GarmentRepository(db)
        self.groups = PhotoGroupRepository(db)
        self.photos = PhotoRepository(db)
        self.audit = AuditRepository(db)

    @staticmethod
    def _to_group_read(group: PhotoGroup) -> PhotoGroupRead:
        taken_by = (
            TakenByUserRead.model_validate(group.taken_by_user)
            if group.taken_by_user is not None
            else None
        )
        active_photos = sorted(
            [p for p in (group.photos or []) if p.deleted_at is None],
            key=lambda p: (p.position, p.created_at),
        )
        return PhotoGroupRead(
            id=group.id,
            garment_id=group.garment_id,
            group_number=group.group_number,
            label=group.label,
            title=group.title,
            description=group.description,
            price=group.price,
            is_taken=group.is_taken,
            taken_by=taken_by,
            taken_at=group.taken_at,
            taken_note=group.taken_note,
            times_taken=group.times_taken,
            is_published=bool(group.is_published),
            published_at=group.published_at,
            photos_count=len(active_photos),
            photos=[PhotoRead.model_validate(p) for p in active_photos],
            deleted_at=group.deleted_at,
            created_at=group.created_at,
            updated_at=group.updated_at,
        )

    @staticmethod
    def _to_garment_summary_from_stats(entry: GarmentWithStats) -> GarmentSummaryRead:
        g = entry.garment
        return GarmentSummaryRead(
            id=g.id,
            code=g.code,
            name=g.name,
            size=g.size,
            brand=g.brand,
            base_price=g.base_price,
            status=g.status,  # type: ignore[arg-type]
            total_groups_count=entry.total_groups_count,
            available_groups_count=entry.available_groups_count,
            loose_photos_count=entry.loose_photos_count,
            cover_photo_id=entry.cover_photo_id,
            taken_by_names=entry.taken_by_names,
            deleted_at=g.deleted_at,
            created_at=g.created_at,
            updated_at=g.updated_at,
        )

    def _build_garment_detail(
        self,
        tenant_id: str,
        garment: Garment,
        include_trashed_groups: bool = False,
        groups_limit: int = 20,
        groups_offset: int = 0,
    ) -> GarmentDetailRead:
        total_groups, avail_groups, loose_count, cover_id = self.garments.get_stats_for_garment(
            tenant_id=tenant_id,
            garment_id=garment.id,
        )
        loose_rows = self.photos.list_loose_for_garment(
            tenant_id=tenant_id,
            garment_id=garment.id,
            limit=100,
            offset=0,
        )
        page_groups, page_total = self.groups.list_for_garment(
            tenant_id=tenant_id,
            garment_id=garment.id,
            include_trashed=include_trashed_groups,
            limit=groups_limit,
            offset=groups_offset,
        )
        return GarmentDetailRead(
            id=garment.id,
            code=garment.code,
            name=garment.name,
            size=garment.size,
            brand=garment.brand,
            base_price=garment.base_price,
            status=garment.status,  # type: ignore[arg-type]
            total_groups_count=total_groups,
            available_groups_count=avail_groups,
            loose_photos_count=loose_count,
            cover_photo_id=cover_id,
            deleted_at=garment.deleted_at,
            created_at=garment.created_at,
            updated_at=garment.updated_at,
            description=garment.description,
            notes=garment.notes,
            loose_photos=[PhotoRead.model_validate(p) for p in loose_rows],
            groups=[self._to_group_read(g) for g in page_groups],
            groups_total=page_total,
            groups_limit=groups_limit,
            groups_offset=groups_offset,
            groups_has_more=(groups_offset + len(page_groups)) < page_total,
        )

    # ---------------- PRENDAS (GARMENTS) ----------------

    def create_garment(
        self,
        ctx: AuthContext,
        payload: CreateGarmentRequest,
        ip_address: Optional[str] = None,
    ) -> GarmentDetailRead:
        raw_code = (payload.code or "").strip()
        final_code: Optional[str] = None
        if raw_code:
            existing = self.garments.get_by_code_any_status(ctx.tenant.id, raw_code)
            if existing is not None:
                if existing.deleted_at is not None:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=f"El código '{raw_code}' ya existe en la papelera. Restáuralo o elimínalo definitivamente.",
                    )
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Ya existe un producto con el código '{raw_code}' en tu espacio.",
                )
            final_code = raw_code

        raw_name = (payload.name or "").strip()
        final_name: Optional[str] = raw_name if raw_name else None

        garment = self.garments.create(
            tenant_id=ctx.tenant.id,
            created_by_user_id=ctx.user.id,
            code=final_code,
            name=final_name,
            description=payload.description,
            size=payload.size,
            brand=payload.brand,
            base_price=payload.base_price,
            notes=payload.notes,
        )
        self.audit.log(
            action="GARMENT_CREATED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="garment",
            entity_id=garment.id,
            details={"code": garment.code, "name": garment.name},
            ip_address=ip_address,
        )
        self.db.commit()
        return self._build_garment_detail(ctx.tenant.id, garment)

    def list_garments(
        self,
        ctx: AuthContext,
        q: Optional[str] = None,
        status_filter: Optional[str] = None,
        has_available_groups: Optional[bool] = None,
        taken_by_user_id: Optional[str] = None,
        is_published: Optional[bool] = None,
        only_trashed: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> GarmentListResponse:
        items, total = self.garments.list_for_tenant(
            tenant_id=ctx.tenant.id,
            q=q,
            status_filter=status_filter,
            has_available_groups=has_available_groups,
            taken_by_user_id=taken_by_user_id,
            is_published=is_published,
            only_trashed=only_trashed,
            limit=limit,
            offset=offset,
        )
        return GarmentListResponse(
            items=[self._to_garment_summary_from_stats(entry) for entry in items],
            total=total,
            limit=limit,
            offset=offset,
            has_more=(offset + len(items)) < total,
        )

    def get_garment(
        self,
        ctx: AuthContext,
        garment_id: str,
        include_trashed_groups: bool = False,
        groups_limit: int = 20,
        groups_offset: int = 0,
    ) -> GarmentDetailRead:
        garment = self.garments.get_by_id(
            tenant_id=ctx.tenant.id,
            garment_id=garment_id,
            include_trashed=include_trashed_groups,
        )
        if garment is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Producto no encontrado en este espacio.",
            )
        return self._build_garment_detail(
            tenant_id=ctx.tenant.id,
            garment=garment,
            include_trashed_groups=include_trashed_groups,
            groups_limit=groups_limit,
            groups_offset=groups_offset,
        )

    def list_photo_groups_for_garment(
        self,
        ctx: AuthContext,
        garment_id: str,
        is_taken: Optional[bool] = None,
        only_trashed: bool = False,
        limit: int = 20,
        offset: int = 0,
    ) -> PhotoGroupListResponse:
        garment = self.garments.get_by_id(
            ctx.tenant.id,
            garment_id,
            include_trashed=only_trashed,
        )
        if garment is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Producto no encontrado en este espacio.",
            )

        rows, total = self.groups.list_for_garment(
            tenant_id=ctx.tenant.id,
            garment_id=garment.id,
            is_taken=is_taken,
            only_trashed=only_trashed,
            limit=limit,
            offset=offset,
        )
        return PhotoGroupListResponse(
            items=[self._to_group_read(g) for g in rows],
            total=total,
            limit=limit,
            offset=offset,
            has_more=(offset + len(rows)) < total,
        )

    def update_garment(
        self,
        ctx: AuthContext,
        garment_id: str,
        payload: UpdateGarmentRequest,
        ip_address: Optional[str] = None,
    ) -> GarmentDetailRead:
        garment = self.garments.get_by_id(ctx.tenant.id, garment_id)
        if garment is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Producto no encontrado en este espacio.",
            )

        fields_set = payload.model_fields_set

        if "code" in fields_set:
            new_code = (payload.code or "").strip() or None
            if new_code != garment.code:
                if new_code is not None:
                    clash = self.garments.get_by_code_any_status(ctx.tenant.id, new_code)
                    if clash is not None and clash.id != garment.id:
                        raise HTTPException(
                            status_code=status.HTTP_409_CONFLICT,
                            detail=f"El código '{new_code}' ya está en uso en tu espacio.",
                        )
                garment.code = new_code

        if "name" in fields_set:
            cleaned_name = (payload.name or "").strip()
            garment.name = cleaned_name if cleaned_name else None

        if "description" in fields_set:
            garment.description = payload.description.strip() if payload.description else None
        if "size" in fields_set:
            garment.size = payload.size.strip() if payload.size else None
        if "brand" in fields_set:
            garment.brand = payload.brand.strip() if payload.brand else None
        if "base_price" in fields_set:
            garment.base_price = payload.base_price
        if "notes" in fields_set:
            garment.notes = payload.notes.strip() if payload.notes else None
        if "status" in fields_set and payload.status is not None:
            previous_status = garment.status
            garment.status = payload.status
            if previous_status != "sold" and payload.status == "sold":
                NotificationService(self.db).notify_garment_holders(
                    tenant_id=ctx.tenant.id,
                    garment=garment,
                    actor_user_id=ctx.user.id,
                    actor_name=ctx.user.full_name,
                    event_type="GARMENT_SOLD",
                )

        self.audit.log(
            action="GARMENT_UPDATED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="garment",
            entity_id=garment.id,
            details={"code": garment.code, "status": garment.status},
            ip_address=ip_address,
        )
        self.db.commit()
        return self._build_garment_detail(ctx.tenant.id, garment)

    def update_garment_status(
        self,
        ctx: AuthContext,
        garment_id: str,
        next_status: str,
        ip_address: Optional[str] = None,
    ) -> GarmentDetailRead:
        if not (ctx.membership.is_owner or ctx.membership.can_take or ctx.membership.can_edit):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="No tienes permisos para cambiar el estado de venta.",
            )
        garment = self.garments.get_by_id(ctx.tenant.id, garment_id)
        if garment is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Producto no encontrado en este espacio.",
            )

        previous_status = garment.status
        garment.status = next_status
        if previous_status != "sold" and next_status == "sold":
            NotificationService(self.db).notify_garment_holders(
                tenant_id=ctx.tenant.id,
                garment=garment,
                actor_user_id=ctx.user.id,
                actor_name=ctx.user.full_name,
                event_type="GARMENT_SOLD",
            )

        self.audit.log(
            action="GARMENT_STATUS_CHANGED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="garment",
            entity_id=garment.id,
            details={"from": previous_status, "to": next_status},
            ip_address=ip_address,
        )
        self.db.commit()
        return self._build_garment_detail(ctx.tenant.id, garment)

    def trash_garment(
        self,
        ctx: AuthContext,
        garment_id: str,
        ip_address: Optional[str] = None,
    ) -> None:
        garment = self.garments.get_by_id(ctx.tenant.id, garment_id)
        if garment is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Producto no encontrado en este espacio.",
            )
        if garment.status != "sold":
            NotificationService(self.db).notify_garment_holders(
                tenant_id=ctx.tenant.id,
                garment=garment,
                actor_user_id=ctx.user.id,
                actor_name=ctx.user.full_name,
                event_type="GARMENT_DELETED",
            )
        now = datetime.now(timezone.utc)
        garment.deleted_at = now
        # Marca también sus grupos y fotos activas como eliminadas para que salgan individuales en Papelera
        self.db.execute(
            update(PhotoGroup)
            .where(
                PhotoGroup.tenant_id == ctx.tenant.id,
                PhotoGroup.garment_id == garment.id,
                PhotoGroup.deleted_at.is_(None),
            )
            .values(deleted_at=now)
        )
        self.photos.soft_delete_active_for_garment(ctx.tenant.id, garment.id, now)
        self.audit.log(
            action="GARMENT_TRASHED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="garment",
            entity_id=garment.id,
            details={"code": garment.code},
            ip_address=ip_address,
        )
        self.db.commit()

    def restore_garment(
        self,
        ctx: AuthContext,
        garment_id: str,
        ip_address: Optional[str] = None,
    ) -> GarmentDetailRead:
        garment = self.garments.get_by_id(
            ctx.tenant.id,
            garment_id,
            include_trashed=True,
        )
        if garment is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Producto no encontrado en este espacio.",
            )
        garment.deleted_at = None
        self.audit.log(
            action="GARMENT_RESTORED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="garment",
            entity_id=garment.id,
            details={"code": garment.code},
            ip_address=ip_address,
        )
        self.db.commit()
        return self._build_garment_detail(ctx.tenant.id, garment)

    def permanent_delete_garment(
        self,
        ctx: AuthContext,
        garment_id: str,
        ip_address: Optional[str] = None,
    ) -> None:
        garment = self.garments.get_with_all_files_for_delete(
            ctx.tenant.id,
            garment_id,
        )
        if garment is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Producto no encontrado en este espacio.",
            )
        if garment.deleted_at is None and garment.status != "sold":
            NotificationService(self.db).notify_garment_holders(
                tenant_id=ctx.tenant.id,
                garment=garment,
                actor_user_id=ctx.user.id,
                actor_name=ctx.user.full_name,
                event_type="GARMENT_DELETED",
            )
        code = garment.code
        storage_keys = list({p.storage_key for p in (garment.all_photos or [])})
        self.db.delete(garment)
        self.audit.log(
            action="GARMENT_PERMANENTLY_DELETED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="garment",
            entity_id=garment_id,
            details={"code": code},
            ip_address=ip_address,
        )
        self.db.commit()
        for key in storage_keys:
            storage_backend.delete_file(key)

    # ---------------- GRUPOS DE FOTOS (PHOTO GROUPS) ----------------

    @staticmethod
    def _normalize_group_text(text: Optional[str]) -> str:
        if not text:
            return ""
        return " ".join(text.strip().lower().split())

    def _ensure_unique_group_texts_in_garment(
        self,
        tenant_id: str,
        garment_id: str,
        title: str,
        description: str,
        exclude_group_id: Optional[str] = None,
    ) -> None:
        norm_title = self._normalize_group_text(title)
        norm_desc = self._normalize_group_text(description)
        if not norm_title and not norm_desc:
            return

        siblings, _ = self.groups.list_for_garment(
            tenant_id=tenant_id,
            garment_id=garment_id,
            include_trashed=False,
            limit=100,
            offset=0,
        )
        for other in siblings:
            if exclude_group_id and other.id == exclude_group_id:
                continue
            if norm_title and norm_title == self._normalize_group_text(other.title):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        f"El título es idéntico al del Grupo {other.group_number}. "
                        "Cámbialo para que Vinted no detecte que es el mismo producto."
                    ),
                )
            if norm_desc and norm_desc == self._normalize_group_text(other.description):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        f"La descripción es idéntica a la del Grupo {other.group_number}. "
                        "Varía la redacción para que Vinted no detecte que es el mismo producto."
                    ),
                )

    def create_photo_group(
        self,
        ctx: AuthContext,
        garment_id: str,
        payload: CreatePhotoGroupRequest,
        ip_address: Optional[str] = None,
    ) -> PhotoGroupRead:
        garment = self.garments.get_by_id(ctx.tenant.id, garment_id)
        if garment is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Prenda no encontrada o en papelera.",
            )

        clean_title = (payload.title or "").strip()
        clean_desc = (payload.description or "").strip()
        self._ensure_unique_group_texts_in_garment(
            tenant_id=ctx.tenant.id,
            garment_id=garment.id,
            title=clean_title,
            description=clean_desc,
        )

        next_num = self.groups.next_group_number(ctx.tenant.id, garment.id)
        group = self.groups.create(
            tenant_id=ctx.tenant.id,
            garment_id=garment.id,
            created_by_user_id=ctx.user.id,
            group_number=next_num,
            title=clean_title,
            description=clean_desc,
            price=payload.price if payload.price is not None else Decimal("0.00"),
            label=payload.label,
        )

        self.audit.log(
            action="PHOTO_GROUP_CREATED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="photo_group",
            entity_id=group.id,
            details={"garment_code": garment.code, "group_number": group.group_number},
            ip_address=ip_address,
        )
        self.db.commit()
        return self._to_group_read(group)

    def get_photo_group(self, ctx: AuthContext, group_id: str) -> PhotoGroupRead:
        group = self.groups.get_by_id(ctx.tenant.id, group_id)
        if group is None or group.garment is None or group.garment.deleted_at is not None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Grupo de fotos no encontrado en este espacio.",
            )
        return self._to_group_read(group)

    def update_photo_group(
        self,
        ctx: AuthContext,
        group_id: str,
        payload: UpdatePhotoGroupRequest,
        ip_address: Optional[str] = None,
    ) -> PhotoGroupRead:
        group = self.groups.get_by_id(ctx.tenant.id, group_id)
        if group is None or group.garment is None or group.garment.deleted_at is not None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Grupo de fotos no encontrado en este espacio.",
            )

        fields_set = payload.model_fields_set
        next_title = payload.title.strip() if ("title" in fields_set and payload.title is not None) else group.title
        next_desc = (
            payload.description.strip()
            if ("description" in fields_set and payload.description is not None)
            else group.description
        )
        if "title" in fields_set or "description" in fields_set:
            self._ensure_unique_group_texts_in_garment(
                tenant_id=ctx.tenant.id,
                garment_id=group.garment_id,
                title=next_title,
                description=next_desc,
                exclude_group_id=group.id,
            )

        if "label" in fields_set:
            group.label = payload.label.strip() if payload.label else None
        if "title" in fields_set and payload.title is not None:
            group.title = next_title
        if "description" in fields_set and payload.description is not None:
            group.description = next_desc
        if "price" in fields_set and payload.price is not None:
            group.price = payload.price

        self.audit.log(
            action="PHOTO_GROUP_UPDATED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="photo_group",
            entity_id=group.id,
            ip_address=ip_address,
        )
        self.db.commit()
        return self._to_group_read(group)

    def take_photo_group(
        self,
        ctx: AuthContext,
        group_id: str,
        payload: TakePhotoGroupRequest,
        ip_address: Optional[str] = None,
    ) -> PhotoGroupRead:
        group = self.groups.get_by_id(ctx.tenant.id, group_id)
        if group is None or group.garment is None or group.garment.deleted_at is not None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Grupo de fotos no encontrado en este espacio.",
            )

        if group.garment.status == "sold":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Esta prenda ya está marcada como VENDIDA; no se debe volver a subir a Vinted.",
            )

        now = datetime.now(timezone.utc)
        won = self.groups.atomic_take(
            tenant_id=ctx.tenant.id,
            group_id=group.id,
            user_id=ctx.user.id,
            note=payload.note,
            now=now,
        )
        if not won:
            self.db.expire(group)
            refreshed = self.groups.get_by_id(ctx.tenant.id, group_id)
            who = (
                refreshed.taken_by_user.full_name
                if refreshed and refreshed.taken_by_user
                else "otro miembro"
            )
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Este grupo de fotos ya fue cogido por {who}. Elige otro grupo disponible.",
            )

        self.audit.log(
            action="PHOTO_GROUP_TAKEN",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="photo_group",
            entity_id=group.id,
            details={
                "garment_code": group.garment.code,
                "group_number": group.group_number,
                "note": payload.note,
            },
            ip_address=ip_address,
        )
        self.db.commit()
        self.db.expire(group)
        updated = self.groups.get_by_id(ctx.tenant.id, group.id)
        return self._to_group_read(updated or group)

    def release_photo_group(
        self,
        ctx: AuthContext,
        group_id: str,
        ip_address: Optional[str] = None,
    ) -> PhotoGroupRead:
        group = self.groups.get_by_id(ctx.tenant.id, group_id)
        if group is None or group.garment is None or group.garment.deleted_at is not None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Grupo de fotos no encontrado en este espacio.",
            )

        if group.is_taken:
            is_holder = group.taken_by_user_id == ctx.user.id
            is_manager = bool(ctx.membership.is_owner) or bool(ctx.membership.can_manage_team)
            if not is_holder and not is_manager:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Solo la persona que apartó este grupo (o el propietario) puede liberarlo.",
                )

        group.is_taken = False
        group.taken_by_user_id = None
        group.taken_at = None
        group.taken_note = None
        group.is_published = False
        group.published_at = None

        self.audit.log(
            action="PHOTO_GROUP_RELEASED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="photo_group",
            entity_id=group.id,
            details={
                "garment_code": group.garment.code,
                "group_number": group.group_number,
            },
            ip_address=ip_address,
        )
        self.db.commit()
        self.db.expire(group)
        updated = self.groups.get_by_id(ctx.tenant.id, group.id)
        return self._to_group_read(updated or group)

    def set_photo_group_published(
        self,
        ctx: AuthContext,
        group_id: str,
        is_published: bool,
        ip_address: Optional[str] = None,
    ) -> PhotoGroupRead:
        group = self.groups.get_by_id(ctx.tenant.id, group_id)
        if group is None or group.garment is None or group.garment.deleted_at is not None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Grupo de fotos no encontrado en este espacio.",
            )

        if not group.is_taken:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Primero debes apartar este grupo antes de marcarlo como publicado.",
            )

        is_holder = group.taken_by_user_id == ctx.user.id
        is_manager = bool(ctx.membership.is_owner) or bool(ctx.membership.can_manage_team)
        if not is_holder and not is_manager:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Solo la persona que apartó este grupo (o el propietario) puede marcarlo como publicado.",
            )

        if is_published and group.garment.status == "sold":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Este producto ya está marcado como VENDIDO.",
            )

        group.is_published = is_published
        group.published_at = datetime.now(timezone.utc) if is_published else None

        self.audit.log(
            action="PHOTO_GROUP_PUBLISHED" if is_published else "PHOTO_GROUP_UNPUBLISHED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="photo_group",
            entity_id=group.id,
            details={
                "garment_code": group.garment.code,
                "group_number": group.group_number,
                "is_published": is_published,
            },
            ip_address=ip_address,
        )
        self.db.commit()
        self.db.expire(group)
        updated = self.groups.get_by_id(ctx.tenant.id, group.id)
        return self._to_group_read(updated or group)

    def trash_photo_group(
        self,
        ctx: AuthContext,
        group_id: str,
        ip_address: Optional[str] = None,
    ) -> None:
        group = self.groups.get_by_id(ctx.tenant.id, group_id)
        if group is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Grupo de fotos no encontrado en este espacio.",
            )
        now = datetime.now(timezone.utc)
        group.deleted_at = now
        self.photos.soft_delete_active_for_group(ctx.tenant.id, group.id, now)
        self.audit.log(
            action="PHOTO_GROUP_TRASHED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="photo_group",
            entity_id=group.id,
            ip_address=ip_address,
        )
        self.db.commit()

    def restore_photo_group(
        self,
        ctx: AuthContext,
        group_id: str,
        ip_address: Optional[str] = None,
    ) -> PhotoGroupRead:
        group = self.groups.get_by_id(ctx.tenant.id, group_id, include_trashed=True)
        if group is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Grupo de fotos no encontrado en este espacio.",
            )
        group.deleted_at = None
        self.audit.log(
            action="PHOTO_GROUP_RESTORED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="photo_group",
            entity_id=group.id,
            ip_address=ip_address,
        )
        self.db.commit()
        return self._to_group_read(group)

    def permanent_delete_photo_group(
        self,
        ctx: AuthContext,
        group_id: str,
        ip_address: Optional[str] = None,
    ) -> None:
        group = self.groups.get_by_id(ctx.tenant.id, group_id, include_trashed=True)
        if group is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Grupo de fotos no encontrado en este espacio.",
            )
        storage_keys = [p.storage_key for p in (group.photos or [])]
        self.db.delete(group)
        self.audit.log(
            action="PHOTO_GROUP_PERMANENTLY_DELETED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="photo_group",
            entity_id=group_id,
            ip_address=ip_address,
        )
        self.db.commit()
        for key in storage_keys:
            storage_backend.delete_file(key)
