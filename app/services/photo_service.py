from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import io
from typing import Optional
import uuid
import zipfile

from fastapi import HTTPException, UploadFile, status
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app.api.deps import AuthContext
from app.core.config import settings
from app.core.image_security import (
    ImageOptimizationOptions,
    sanitize_and_strip_exif,
    sanitize_display_filename,
)
from app.core.security import slugify_text
from app.models.garment import Garment
from app.models.photo import Photo
from app.models.photo_group import PhotoGroup
from app.repositories.audit_repository import AuditRepository
from app.repositories.garment_repository import GarmentRepository
from app.repositories.photo_group_repository import PhotoGroupRepository
from app.repositories.photo_repository import PhotoRepository
from app.repositories.tenant_settings_repository import TenantSettingsRepository
from app.schemas.catalog import (
    BulkPhotosActionResponse,
    MovePhotosRequest,
    PhotoListResponse,
    PhotoRead,
    ReorderPhotosRequest,
)
from app.services.storage_service import (
    StorageBackend,
    build_tenant_photo_key,
    storage_backend,
    verify_key_belongs_to_tenant,
)

MAX_PHOTOS_PER_GROUP = 60
MAX_LOOSE_BATCH = 60
READ_CHUNK_SIZE = 256 * 1024  # 256 KB


@dataclass
class PhotoDownloadPayload:
    content: bytes
    mime_type: str
    download_filename: str


class PhotoService:
    def __init__(self, db: Session, storage: Optional[StorageBackend] = None) -> None:
        self.db = db
        self.storage = storage or storage_backend
        self.garments = GarmentRepository(db)
        self.groups = PhotoGroupRepository(db)
        self.photos = PhotoRepository(db)
        self.tenant_settings = TenantSettingsRepository(db)
        self.audit = AuditRepository(db)

    def _load_optimization_options(self, tenant_id: str) -> ImageOptimizationOptions:
        cfg = self.tenant_settings.get_by_tenant_id(tenant_id)
        if cfg is None:
            return ImageOptimizationOptions()
        return ImageOptimizationOptions(
            enabled=cfg.image_optimization_enabled,
            max_dimension_px=cfg.image_max_dimension_px,
            quality=cfg.image_quality,
            output_format=cfg.image_output_format,
        )

    @staticmethod
    async def _read_bounded_upload(upload: UploadFile, max_bytes: int) -> bytes:
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = await upload.read(READ_CHUNK_SIZE)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise HTTPException(
                    status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                    detail=f"Una de las fotos supera el límite máximo de {settings.MAX_UPLOAD_SIZE_MB} MB.",
                )
            chunks.append(chunk)

        if total == 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No se permiten archivos vacíos.",
            )
        return b"".join(chunks)

    async def _store_photo_batch(
        self,
        ctx: AuthContext,
        garment_id: str,
        group_id: Optional[str],
        files: list[UploadFile],
        next_pos: int,
    ) -> list[PhotoRead]:
        max_bytes = settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024
        opt_options = self._load_optimization_options(ctx.tenant.id)
        saved_keys: list[str] = []
        created_records = []

        try:
            for idx, upload in enumerate(files):
                raw_bytes = await self._read_bounded_upload(upload, max_bytes)
                sanitized = sanitize_and_strip_exif(raw_bytes, options=opt_options)
                display_name = sanitize_display_filename(
                    upload.filename or f"foto_{idx + 1}.{sanitized.extension}"
                )

                file_uuid = str(uuid.uuid4())
                storage_key = build_tenant_photo_key(
                    tenant_id=ctx.tenant.id,
                    garment_id=garment_id,
                    group_id=group_id,
                    file_uuid=file_uuid,
                    extension=sanitized.extension,
                )

                self.storage.save_bytes(
                    storage_key,
                    sanitized.content,
                    content_type=sanitized.mime_type,
                )
                saved_keys.append(storage_key)

                photo = self.photos.create(
                    tenant_id=ctx.tenant.id,
                    garment_id=garment_id,
                    group_id=group_id,
                    uploaded_by_user_id=ctx.user.id,
                    storage_key=storage_key,
                    original_filename=display_name,
                    mime_type=sanitized.mime_type,
                    file_size_bytes=len(sanitized.content),
                    width=sanitized.width,
                    height=sanitized.height,
                    position=next_pos + idx,
                    sha256_hash=sanitized.sha256_hash,
                )
                created_records.append(photo)

            return [PhotoRead.model_validate(p) for p in created_records]
        except Exception:
            self.db.rollback()
            for key in saved_keys:
                self.storage.delete_file(key)
            raise

    async def upload_loose_photos(
        self,
        ctx: AuthContext,
        garment_id: str,
        files: list[UploadFile],
        ip_address: Optional[str] = None,
    ) -> list[PhotoRead]:
        """Sube fotos directamente a la carpeta de la prenda como 'fotos sueltas' (group_id=None)."""
        if not files:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Debes enviar al menos una foto.",
            )
        if len(files) > MAX_LOOSE_BATCH:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Puedes subir hasta {MAX_LOOSE_BATCH} fotos por tanda.",
            )

        garment = self.garments.get_by_id(ctx.tenant.id, garment_id)
        if garment is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Carpeta de producto no encontrada en este espacio.",
            )

        next_pos = self.photos.next_position_for_loose(ctx.tenant.id, garment.id)
        result = await self._store_photo_batch(
            ctx=ctx,
            garment_id=garment.id,
            group_id=None,
            files=files,
            next_pos=next_pos,
        )

        self.audit.log(
            action="PHOTOS_UPLOADED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="garment",
            entity_id=garment.id,
            details={"uploaded_count": len(result), "target": "loose"},
            ip_address=ip_address,
        )
        self.db.commit()
        return result

    async def upload_photos(
        self,
        ctx: AuthContext,
        group_id: str,
        files: list[UploadFile],
        ip_address: Optional[str] = None,
    ) -> list[PhotoRead]:
        if not files:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Debes enviar al menos una foto.",
            )

        group = self.groups.get_by_id(ctx.tenant.id, group_id)
        if group is None or group.garment is None or group.garment.deleted_at is not None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Subcarpeta de grupo no encontrada en este espacio.",
            )

        existing_count = self.photos.count_active_for_group(ctx.tenant.id, group.id)
        if existing_count + len(files) > MAX_PHOTOS_PER_GROUP:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Un grupo admite máximo {MAX_PHOTOS_PER_GROUP} fotos (actualmente tiene {existing_count}).",
            )

        next_pos = self.photos.next_position_for_group(ctx.tenant.id, group.id)
        result = await self._store_photo_batch(
            ctx=ctx,
            garment_id=group.garment_id,
            group_id=group.id,
            files=files,
            next_pos=next_pos,
        )

        self.audit.log(
            action="PHOTOS_UPLOADED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="photo_group",
            entity_id=group.id,
            details={"uploaded_count": len(result)},
            ip_address=ip_address,
        )
        self.db.commit()
        return result

    def move_photos(
        self,
        ctx: AuthContext,
        payload: MovePhotosRequest,
        ip_address: Optional[str] = None,
    ) -> list[PhotoRead]:
        """Mueve fotos al instante entre 'fotos sueltas' (None) y subcarpetas (grupos) de la misma prenda."""
        garment = self.garments.get_by_id(ctx.tenant.id, payload.garment_id)
        if garment is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Carpeta de prenda no encontrada.",
            )

        photos_to_move = self.photos.list_by_ids_in_garment(
            tenant_id=ctx.tenant.id,
            garment_id=garment.id,
            photo_ids=payload.photo_ids,
        )
        if len(photos_to_move) != len(set(payload.photo_ids)):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Alguna de las fotos seleccionadas no pertenece a esta carpeta.",
            )

        if payload.target_group_id is not None:
            target_group = self.groups.get_by_id(ctx.tenant.id, payload.target_group_id)
            if target_group is None or target_group.garment_id != garment.id:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="La subcarpeta destino no existe en esta prenda.",
                )

            already_in_target = sum(1 for p in photos_to_move if p.group_id == target_group.id)
            existing_count = self.photos.count_active_for_group(ctx.tenant.id, target_group.id)
            incoming_new = len(photos_to_move) - already_in_target

            if existing_count + incoming_new > MAX_PHOTOS_PER_GROUP:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"La subcarpeta Grupo #{target_group.group_number} admite máximo {MAX_PHOTOS_PER_GROUP} fotos.",
                )
            next_pos = self.photos.next_position_for_group(ctx.tenant.id, target_group.id)
        else:
            next_pos = self.photos.next_position_for_loose(ctx.tenant.id, garment.id)

        # Respeta el orden en que se pidieron en photo_ids
        by_id = {p.id: p for p in photos_to_move}
        ordered = [by_id[pid] for pid in dict.fromkeys(payload.photo_ids)]
        for offset, photo in enumerate(ordered):
            photo.group_id = payload.target_group_id
            photo.position = next_pos + offset

        self.audit.log(
            action="PHOTOS_MOVED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="garment",
            entity_id=garment.id,
            details={
                "count": len(ordered),
                "target_group_id": payload.target_group_id,
            },
            ip_address=ip_address,
        )
        self.db.commit()
        return [PhotoRead.model_validate(p) for p in ordered]

    def reorder_photos(
        self,
        ctx: AuthContext,
        group_id: str,
        payload: ReorderPhotosRequest,
        ip_address: Optional[str] = None,
    ) -> list[PhotoRead]:
        group = self.groups.get_by_id(ctx.tenant.id, group_id)
        if group is None or group.garment is None or group.garment.deleted_at is not None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Grupo de fotos no encontrado en este espacio.",
            )

        active_photos = self.photos.list_active_for_group(ctx.tenant.id, group.id)
        by_id = {p.id: p for p in active_photos}

        if len(payload.photo_ids) != len(by_id) or set(payload.photo_ids) != set(by_id.keys()):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="La lista photo_ids debe incluir exactamente todas las fotos activas del grupo.",
            )

        for index, pid in enumerate(payload.photo_ids, start=1):
            by_id[pid].position = index

        self.audit.log(
            action="PHOTOS_REORDERED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="photo_group",
            entity_id=group.id,
            ip_address=ip_address,
        )
        self.db.commit()
        ordered = [by_id[pid] for pid in payload.photo_ids]
        return [PhotoRead.model_validate(p) for p in ordered]

    def get_photo_file(self, ctx: AuthContext, photo_id: str) -> PhotoDownloadPayload:
        photo = self.photos.get_by_id(ctx.tenant.id, photo_id, include_trashed=True)
        if photo is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Foto no encontrada en este espacio.",
            )

        if photo.group_id is not None and photo.group is not None and photo.group.garment is not None:
            garment = photo.group.garment
            folder_tag = f"grupo{photo.group.group_number}"
        else:
            garment_opt = self.photos.get_garment_for_photo(ctx.tenant.id, photo.garment_id)
            if garment_opt is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Foto no encontrada en este espacio.",
                )
            garment = garment_opt
            folder_tag = "suelta"

        verify_key_belongs_to_tenant(photo.storage_key, ctx.tenant.id)
        try:
            content = self.storage.read_bytes(photo.storage_key)
        except FileNotFoundError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="El archivo de imagen no se encuentra en el almacenamiento.",
            ) from exc

        ext = photo.storage_key.rsplit(".", 1)[-1] if "." in photo.storage_key else "jpg"
        code_slug = slugify_text(garment.code or garment.name or "prenda")
        filename = f"{code_slug}_{folder_tag}_foto{photo.position:02d}.{ext}"

        return PhotoDownloadPayload(
            content=content,
            mime_type=photo.mime_type,
            download_filename=filename,
        )

    def build_group_zip(
        self,
        ctx: AuthContext,
        group_id: str,
        include_text: bool = True,
        ip_address: Optional[str] = None,
    ) -> tuple[bytes, str]:
        group = self.groups.get_by_id(ctx.tenant.id, group_id)
        if group is None or group.garment is None or group.garment.deleted_at is not None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Grupo de fotos no encontrado en este espacio.",
            )

        active_photos = self.photos.list_active_for_group(ctx.tenant.id, group.id)
        if not active_photos:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Esta subcarpeta todavía no tiene fotos para descargar.",
            )

        code_slug = slugify_text(group.garment.code or group.garment.name or "prenda")
        zip_buffer = io.BytesIO()

        with zipfile.ZipFile(zip_buffer, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            for index, photo in enumerate(active_photos, start=1):
                verify_key_belongs_to_tenant(photo.storage_key, ctx.tenant.id)
                try:
                    img_bytes = self.storage.read_bytes(photo.storage_key)
                except FileNotFoundError:
                    continue
                ext = photo.storage_key.rsplit(".", 1)[-1] if "." in photo.storage_key else "jpg"
                arc_name = f"{index:02d}_{code_slug}_g{group.group_number}.{ext}"
                zf.writestr(arc_name, img_bytes)

            if include_text and (group.title or group.description):
                ficha = (
                    f"CÓDIGO PRENDA: {group.garment.code or 'Sin SKU'}\n"
                    f"PRENDA: {group.garment.name}\n"
                    f"TALLA: {group.garment.size or '-'}\n"
                    f"MARCA: {group.garment.brand or '-'}\n"
                    f"GRUPO: #{group.group_number} ({group.label or 'Sin etiqueta'})\n"
                    f"{'-' * 45}\n"
                    f"TÍTULO VINTED:\n{group.title}\n\n"
                    f"PRECIO VINTED:\n{group.price} EUR\n\n"
                    f"DESCRIPCIÓN VINTED:\n{group.description}\n"
                )
                zf.writestr("info_vinted.txt", ficha.encode("utf-8"))

        self.audit.log(
            action="PHOTO_GROUP_ZIP_DOWNLOADED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="photo_group",
            entity_id=group.id,
            details={"photos_count": len(active_photos)},
            ip_address=ip_address,
        )
        self.db.commit()

        zip_filename = f"{code_slug}_grupo{group.group_number}.zip"
        return zip_buffer.getvalue(), zip_filename

    def build_garment_loose_zip(
        self,
        ctx: AuthContext,
        garment_id: str,
        ip_address: Optional[str] = None,
    ) -> tuple[bytes, str]:
        garment = self.garments.get_by_id(ctx.tenant.id, garment_id)
        if garment is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Carpeta de prenda no encontrada.",
            )

        loose_photos = self.photos.list_loose_for_garment(ctx.tenant.id, garment.id, limit=200)
        if not loose_photos:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No hay fotos sueltas en esta carpeta para descargar.",
            )

        code_slug = slugify_text(garment.code or garment.name or "prenda")
        zip_buffer = io.BytesIO()
        with zipfile.ZipFile(zip_buffer, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            for index, photo in enumerate(loose_photos, start=1):
                verify_key_belongs_to_tenant(photo.storage_key, ctx.tenant.id)
                try:
                    img_bytes = self.storage.read_bytes(photo.storage_key)
                except FileNotFoundError:
                    continue
                ext = photo.storage_key.rsplit(".", 1)[-1] if "." in photo.storage_key else "jpg"
                zf.writestr(f"{index:02d}_{code_slug}.{ext}", img_bytes)

            if garment.description or garment.base_price or garment.size:
                ficha = (
                    f"SKU: {garment.code or 'Sin SKU'}\n"
                    f"TÍTULO: {garment.name}\n"
                    f"TALLA: {garment.size or '-'}\n"
                    f"PRECIO: {garment.base_price or '-'} EUR\n\n"
                    f"DESCRIPCIÓN:\n{garment.description or ''}\n"
                )
                zf.writestr("info_vinted.txt", ficha.encode("utf-8"))

        self.audit.log(
            action="GARMENT_ZIP_DOWNLOADED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="garment",
            entity_id=garment.id,
            details={"photos_count": len(loose_photos)},
            ip_address=ip_address,
        )
        self.db.commit()
        return zip_buffer.getvalue(), f"{code_slug}_fotos.zip"

    def list_photos(
        self,
        ctx: AuthContext,
        garment_id: Optional[str] = None,
        group_id: Optional[str] = None,
        loose_only: bool = False,
        only_trashed: bool = False,
        limit: int = 24,
        offset: int = 0,
    ) -> PhotoListResponse:
        if only_trashed and not (ctx.membership.is_owner or ctx.membership.can_delete):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="No tienes permisos de eliminación para ver la papelera.",
            )
        if group_id is not None:
            group = self.groups.get_by_id(ctx.tenant.id, group_id, include_trashed=True)
            if group is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Grupo de fotos no encontrado en este espacio.",
                )

        rows, total = self.photos.list_paginated(
            tenant_id=ctx.tenant.id,
            garment_id=garment_id,
            group_id=group_id,
            loose_only=loose_only,
            only_trashed=only_trashed,
            limit=limit,
            offset=offset,
        )
        items: list[PhotoRead] = []
        for photo, g_code, grp_num, eff_deleted in rows:
            dto = PhotoRead.model_validate(photo)
            dto.garment_code = g_code
            dto.group_number = grp_num
            if only_trashed and dto.deleted_at is None and eff_deleted is not None:
                dto.deleted_at = eff_deleted  # type: ignore[assignment]
            items.append(dto)

        return PhotoListResponse(
            items=items,
            total=total,
            limit=limit,
            offset=offset,
            has_more=(offset + len(items)) < total,
        )

    def trash_photo(
        self,
        ctx: AuthContext,
        photo_id: str,
        ip_address: Optional[str] = None,
    ) -> None:
        photo = self.photos.get_by_id(ctx.tenant.id, photo_id)
        if photo is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Foto no encontrada en este espacio.",
            )
        photo.deleted_at = datetime.now(timezone.utc)
        self.audit.log(
            action="PHOTO_TRASHED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="photo",
            entity_id=photo.id,
            ip_address=ip_address,
        )
        self.db.commit()

    def _restore_single_photo_in_tx(self, ctx: AuthContext, photo: Photo) -> bool:
        garment = self.garments.get_by_id(ctx.tenant.id, photo.garment_id, include_trashed=True)
        if garment is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="El producto asociado a esta foto ya no existe.",
            )

        was_trashed = (
            photo.deleted_at is not None
            or garment.deleted_at is not None
            or (photo.group is not None and photo.group.deleted_at is not None)
        )
        if not was_trashed:
            return False

        # Si el producto estaba en papelera, estampa fotos/grupos hermanos heredados para revivir solo lo elegido
        if garment.deleted_at is not None:
            fallback_dt = garment.deleted_at
            self.db.execute(
                update(Photo)
                .where(
                    Photo.tenant_id == ctx.tenant.id,
                    Photo.garment_id == garment.id,
                    Photo.id != photo.id,
                    Photo.deleted_at.is_(None),
                )
                .values(deleted_at=fallback_dt)
            )
            self.db.execute(
                update(PhotoGroup)
                .where(
                    PhotoGroup.tenant_id == ctx.tenant.id,
                    PhotoGroup.garment_id == garment.id,
                    PhotoGroup.deleted_at.is_(None),
                )
                .values(deleted_at=fallback_dt)
            )
            garment.deleted_at = None

        target_group: Optional[PhotoGroup] = None
        if photo.group_id is not None:
            target_group = self.groups.get_by_id(
                ctx.tenant.id,
                photo.group_id,
                include_trashed=True,
            )
            if target_group is not None and target_group.deleted_at is not None:
                grp_dt = target_group.deleted_at
                self.db.execute(
                    update(Photo)
                    .where(
                        Photo.tenant_id == ctx.tenant.id,
                        Photo.group_id == target_group.id,
                        Photo.id != photo.id,
                        Photo.deleted_at.is_(None),
                    )
                    .values(deleted_at=grp_dt)
                )
                target_group.deleted_at = None

        if target_group is None:
            active_groups, _ = self.groups.list_for_garment(
                tenant_id=ctx.tenant.id,
                garment_id=garment.id,
                limit=1,
                offset=0,
            )
            if active_groups:
                target_group = active_groups[0]
            else:
                next_num = self.groups.next_group_number(ctx.tenant.id, garment.id)
                target_group = self.groups.create(
                    tenant_id=ctx.tenant.id,
                    garment_id=garment.id,
                    created_by_user_id=ctx.user.id,
                    group_number=next_num,
                    title="",
                    description="",
                    price=Decimal("0.00"),
                )
            photo.group_id = target_group.id

        active_count = self.photos.count_active_for_group(ctx.tenant.id, target_group.id)
        if active_count >= MAX_PHOTOS_PER_GROUP:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"El grupo destino ya alcanzó el máximo de {MAX_PHOTOS_PER_GROUP} fotos activas.",
            )

        photo.position = self.photos.next_position_for_group(ctx.tenant.id, target_group.id)
        photo.deleted_at = None
        self.db.flush()
        return True

    def _cleanup_empty_trashed_containers(
        self,
        tenant_id: str,
        group_ids: set[str],
        garment_ids: set[str],
    ) -> None:
        for gid in group_ids:
            grp = self.groups.get_by_id(tenant_id, gid, include_trashed=True)
            if grp is not None and grp.deleted_at is not None:
                if self.photos.count_any_for_group(tenant_id, gid) == 0:
                    self.db.delete(grp)
                    self.db.flush()

        for gar_id in garment_ids:
            gar = self.garments.get_by_id(tenant_id, gar_id, include_trashed=True)
            if gar is not None and gar.deleted_at is not None:
                if self.photos.count_any_for_garment(tenant_id, gar_id) == 0:
                    self.db.delete(gar)
                    self.db.flush()

    def restore_photo(
        self,
        ctx: AuthContext,
        photo_id: str,
        ip_address: Optional[str] = None,
    ) -> PhotoRead:
        photo = self.photos.get_by_id(ctx.tenant.id, photo_id, include_trashed=True)
        if photo is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Foto no encontrada en este espacio.",
            )
        if self._restore_single_photo_in_tx(ctx, photo):
            self.audit.log(
                action="PHOTO_RESTORED",
                tenant_id=ctx.tenant.id,
                user_id=ctx.user.id,
                entity_type="photo",
                entity_id=photo.id,
                ip_address=ip_address,
            )
            self.db.commit()
        return PhotoRead.model_validate(photo)

    def bulk_restore_photos(
        self,
        ctx: AuthContext,
        photo_ids: list[str],
        ip_address: Optional[str] = None,
    ) -> BulkPhotosActionResponse:
        unique_ids = list(dict.fromkeys(photo_ids))
        restored = 0
        for pid in unique_ids:
            photo = self.photos.get_by_id(ctx.tenant.id, pid, include_trashed=True)
            if photo is None:
                continue
            if self._restore_single_photo_in_tx(ctx, photo):
                restored += 1

        if restored > 0:
            self.audit.log(
                action="PHOTO_RESTORED",
                tenant_id=ctx.tenant.id,
                user_id=ctx.user.id,
                entity_type="photo",
                details={"photos_count": restored},
                ip_address=ip_address,
            )
            self.db.commit()
        return BulkPhotosActionResponse(processed_count=restored)

    def permanent_delete_photo(
        self,
        ctx: AuthContext,
        photo_id: str,
        ip_address: Optional[str] = None,
    ) -> None:
        photo = self.photos.get_by_id(ctx.tenant.id, photo_id, include_trashed=True)
        if photo is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Foto no encontrada en este espacio.",
            )
        storage_key = photo.storage_key
        verify_key_belongs_to_tenant(storage_key, ctx.tenant.id)
        group_ids = {photo.group_id} if photo.group_id else set()
        garment_ids = {photo.garment_id}

        self.db.delete(photo)
        self.db.flush()
        self._cleanup_empty_trashed_containers(ctx.tenant.id, group_ids, garment_ids)

        self.audit.log(
            action="PHOTO_PERMANENTLY_DELETED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="photo",
            entity_id=photo_id,
            ip_address=ip_address,
        )
        self.db.commit()
        self.storage.delete_file(storage_key)

    def bulk_permanent_delete_photos(
        self,
        ctx: AuthContext,
        photo_ids: list[str],
        ip_address: Optional[str] = None,
    ) -> BulkPhotosActionResponse:
        unique_ids = list(dict.fromkeys(photo_ids))
        storage_keys: list[str] = []
        group_ids: set[str] = set()
        garment_ids: set[str] = set()

        for pid in unique_ids:
            photo = self.photos.get_by_id(ctx.tenant.id, pid, include_trashed=True)
            if photo is None:
                continue
            verify_key_belongs_to_tenant(photo.storage_key, ctx.tenant.id)
            storage_keys.append(photo.storage_key)
            if photo.group_id:
                group_ids.add(photo.group_id)
            garment_ids.add(photo.garment_id)
            self.db.delete(photo)

        if storage_keys:
            self.db.flush()
            self._cleanup_empty_trashed_containers(ctx.tenant.id, group_ids, garment_ids)
            self.audit.log(
                action="PHOTO_PERMANENTLY_DELETED",
                tenant_id=ctx.tenant.id,
                user_id=ctx.user.id,
                entity_type="photo",
                details={"photos_count": len(storage_keys)},
                ip_address=ip_address,
            )
            self.db.commit()
            for key in set(storage_keys):
                self.storage.delete_file(key)

        return BulkPhotosActionResponse(processed_count=len(storage_keys))

    def empty_trash(
        self,
        ctx: AuthContext,
        ip_address: Optional[str] = None,
    ) -> BulkPhotosActionResponse:
        stmt = (
            select(Photo)
            .join(Garment, Garment.id == Photo.garment_id)
            .outerjoin(PhotoGroup, PhotoGroup.id == Photo.group_id)
            .where(
                Photo.tenant_id == ctx.tenant.id,
                or_(
                    Photo.deleted_at.is_not(None),
                    Garment.deleted_at.is_not(None),
                    PhotoGroup.deleted_at.is_not(None),
                ),
            )
        )
        trashed_photos = list(self.db.scalars(stmt).all())
        storage_keys: list[str] = []
        for photo in trashed_photos:
            verify_key_belongs_to_tenant(photo.storage_key, ctx.tenant.id)
            storage_keys.append(photo.storage_key)
            self.db.delete(photo)

        self.db.flush()

        # Limpia también cualquier grupo o producto en papelera que haya quedado sin fotos
        empty_groups = list(
            self.db.scalars(
                select(PhotoGroup).where(
                    PhotoGroup.tenant_id == ctx.tenant.id,
                    PhotoGroup.deleted_at.is_not(None),
                )
            ).all()
        )
        for grp in empty_groups:
            if self.photos.count_any_for_group(ctx.tenant.id, grp.id) == 0:
                self.db.delete(grp)

        self.db.flush()

        empty_garments = list(
            self.db.scalars(
                select(Garment).where(
                    Garment.tenant_id == ctx.tenant.id,
                    Garment.deleted_at.is_not(None),
                )
            ).all()
        )
        for gar in empty_garments:
            if self.photos.count_any_for_garment(ctx.tenant.id, gar.id) == 0:
                self.db.delete(gar)

        if storage_keys or empty_groups or empty_garments:
            self.audit.log(
                action="PHOTO_PERMANENTLY_DELETED",
                tenant_id=ctx.tenant.id,
                user_id=ctx.user.id,
                entity_type="photo",
                details={"photos_count": len(storage_keys)},
                ip_address=ip_address,
            )
            self.db.commit()
            for key in set(storage_keys):
                self.storage.delete_file(key)

        return BulkPhotosActionResponse(processed_count=len(storage_keys))
