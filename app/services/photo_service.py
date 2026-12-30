import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import io
from typing import Optional
import uuid
import zipfile

from fastapi import BackgroundTasks, HTTPException, UploadFile, status
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app.api.deps import AuthContext
from app.core.config import settings
from app.core.events import resolve_task_queue, run_delete_storage_keys_job
from app.core.image_security import (
    ImageOptimizationOptions,
    SanitizedImage,
    SanitizedThumbnail,
    generate_webp_thumbnail,
    sanitize_and_create_thumbnail,
    sanitize_and_strip_exif,
    sanitize_display_filename,
)
from app.core.security import slugify_text
from app.models.folder import Folder
from app.models.photo import Photo
from app.models.product import Product
from app.repositories.audit_repository import AuditRepository
from app.repositories.folder_repository import FolderRepository
from app.repositories.photo_repository import PhotoRepository
from app.repositories.product_repository import ProductRepository
from app.repositories.tenant_settings_repository import TenantSettingsRepository
from app.schemas.catalog import (
    BulkPhotosActionResponse,
    MovePhotosRequest,
    PhotoListResponse,
    PhotoRead,
    PhotoSignedUrlResponse,
    ReorderPhotosRequest,
)
from app.services.retention_service import RetentionService
from app.services.storage_service import (
    StorageBackend,
    build_tenant_photo_key,
    build_tenant_thumb_key,
    storage_backend,
    verify_key_belongs_to_tenant,
)

MAX_PHOTOS_PER_FOLDER = 60
MAX_LOOSE_BATCH = 60
READ_CHUNK_SIZE = 256 * 1024  # 256 KB
PRESIGNED_URL_TTL_SECONDS = 360  # 6 minutos (TTL corto recomendado 5-10 min)
IMAGE_CPU_CONCURRENCY = 4
STORAGE_UPLOAD_CONCURRENCY = 8


@dataclass
class _PreparedPhotoItem:
    idx: int
    display_name: str
    storage_key: str
    thumb_storage_key: str
    sanitized: SanitizedImage
    thumb: SanitizedThumbnail


@dataclass
class PhotoDownloadPayload:
    content: bytes
    mime_type: str
    download_filename: str


class PhotoService:
    def __init__(self, db: Session, storage: Optional[StorageBackend] = None) -> None:
        self.db = db
        self.storage = storage or storage_backend
        self.products = ProductRepository(db)
        self.folders = FolderRepository(db)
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
        product_id: str,
        folder_id: Optional[str],
        files: list[UploadFile],
        next_pos: int,
    ) -> list[PhotoRead]:
        max_bytes = settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024
        tenant_id = ctx.tenant.id
        user_id = ctx.user.id
        opt_options = self._load_optimization_options(tenant_id)

        # 1. Leer payloads de subida de forma asíncrona aplicando límite estricto por archivo
        raw_inputs: list[tuple[int, Optional[str], bytes]] = []
        for idx, upload in enumerate(files):
            raw_bytes = await self._read_bounded_upload(upload, max_bytes)
            raw_inputs.append((idx, upload.filename, raw_bytes))

        # 2. Procesar Pillow (EXIF + optimización + miniatura WebP en una sola pasada) en paralelo
        #    fuera del event loop. Si algún archivo es inválido, falla antes de subir nada a R2.
        cpu_sem = asyncio.Semaphore(IMAGE_CPU_CONCURRENCY)

        async def _prepare_single(
            idx: int, orig_filename: Optional[str], payload: bytes
        ) -> _PreparedPhotoItem:
            async with cpu_sem:
                sanitized, thumb = await asyncio.to_thread(
                    sanitize_and_create_thumbnail,
                    payload,
                    opt_options,
                )
            display_name = sanitize_display_filename(
                orig_filename or f"foto_{idx + 1}.{sanitized.extension}"
            )
            file_uuid = str(uuid.uuid4())
            storage_key = build_tenant_photo_key(
                tenant_id=tenant_id,
                product_id=product_id,
                folder_id=folder_id,
                file_uuid=file_uuid,
                extension=sanitized.extension,
            )
            thumb_storage_key = build_tenant_thumb_key(
                tenant_id=tenant_id,
                product_id=product_id,
                folder_id=folder_id,
                file_uuid=file_uuid,
                extension=thumb.extension,
            )
            return _PreparedPhotoItem(
                idx=idx,
                display_name=display_name,
                storage_key=storage_key,
                thumb_storage_key=thumb_storage_key,
                sanitized=sanitized,
                thumb=thumb,
            )

        prepared_items: list[_PreparedPhotoItem] = list(
            await asyncio.gather(
                *(_prepare_single(idx, fname, data) for idx, fname, data in raw_inputs)
            )
        )
        prepared_items.sort(key=lambda item: item.idx)

        # 3. Subir en paralelo a Cloudflare R2 / disco tanto la foto principal como su miniatura
        saved_keys: list[str] = []
        io_sem = asyncio.Semaphore(STORAGE_UPLOAD_CONCURRENCY)

        async def _upload_object(key: str, content: bytes, mime_type: str) -> None:
            async with io_sem:
                await asyncio.to_thread(
                    self.storage.save_bytes,
                    key,
                    content,
                    mime_type,
                )
                saved_keys.append(key)

        upload_tasks = []
        for item in prepared_items:
            upload_tasks.append(
                _upload_object(
                    item.storage_key,
                    item.sanitized.content,
                    item.sanitized.mime_type,
                )
            )
            upload_tasks.append(
                _upload_object(
                    item.thumb_storage_key,
                    item.thumb.content,
                    item.thumb.mime_type,
                )
            )

        upload_results = await asyncio.gather(*upload_tasks, return_exceptions=True)
        first_upload_error = next(
            (res for res in upload_results if isinstance(res, BaseException)),
            None,
        )
        if first_upload_error is not None:
            self.db.rollback()
            if saved_keys:
                await asyncio.gather(
                    *(asyncio.to_thread(self.storage.delete_file, key) for key in saved_keys),
                    return_exceptions=True,
                )
            raise first_upload_error

        # 4. Insertar todas las filas de fotos en un único flush contra MySQL/TiDB
        try:
            photo_models = [
                Photo(
                    tenant_id=tenant_id,
                    product_id=product_id,
                    folder_id=folder_id,
                    uploaded_by_user_id=user_id,
                    storage_key=item.storage_key,
                    thumb_storage_key=item.thumb_storage_key,
                    original_filename=item.display_name,
                    mime_type=item.sanitized.mime_type,
                    file_size_bytes=len(item.sanitized.content),
                    width=item.sanitized.width,
                    height=item.sanitized.height,
                    position=next_pos + item.idx,
                    sha256_hash=item.sanitized.sha256_hash,
                )
                for item in prepared_items
            ]
            created_records = self.photos.create_many(photo_models)
            return [PhotoRead.model_validate(p) for p in created_records]
        except Exception:
            self.db.rollback()
            if saved_keys:
                await asyncio.gather(
                    *(asyncio.to_thread(self.storage.delete_file, key) for key in saved_keys),
                    return_exceptions=True,
                )
            raise

    async def upload_loose_photos(
        self,
        ctx: AuthContext,
        product_id: str,
        files: list[UploadFile],
        ip_address: Optional[str] = None,
    ) -> list[PhotoRead]:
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

        product = self.products.get_by_id(ctx.tenant.id, product_id)
        if product is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Producto no encontrado en este espacio.",
            )

        next_pos = self.photos.next_position_for_loose(ctx.tenant.id, product.id)
        result = await self._store_photo_batch(
            ctx=ctx,
            product_id=product.id,
            folder_id=None,
            files=files,
            next_pos=next_pos,
        )

        self.audit.log(
            action="PHOTOS_UPLOADED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="product",
            entity_id=product.id,
            details={"uploaded_count": len(result), "target": "loose"},
            ip_address=ip_address,
        )
        self.db.commit()
        return result

    async def upload_photos(
        self,
        ctx: AuthContext,
        folder_id: str,
        files: list[UploadFile],
        ip_address: Optional[str] = None,
    ) -> list[PhotoRead]:
        if not files:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Debes enviar al menos una foto.",
            )

        folder = self.folders.get_by_id(ctx.tenant.id, folder_id)
        if folder is None or folder.product is None or folder.product.deleted_at is not None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Carpeta no encontrada en este espacio.",
            )

        existing_count = self.photos.count_active_for_folder(ctx.tenant.id, folder.id)
        if existing_count + len(files) > MAX_PHOTOS_PER_FOLDER:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Una carpeta admite máximo {MAX_PHOTOS_PER_FOLDER} fotos (actualmente tiene {existing_count}).",
            )

        next_pos = self.photos.next_position_for_folder(ctx.tenant.id, folder.id)
        result = await self._store_photo_batch(
            ctx=ctx,
            product_id=folder.product_id,
            folder_id=folder.id,
            files=files,
            next_pos=next_pos,
        )

        self.audit.log(
            action="PHOTOS_UPLOADED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="folder",
            entity_id=folder.id,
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
        product = self.products.get_by_id(ctx.tenant.id, payload.product_id)
        if product is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Producto no encontrado.",
            )

        photos_to_move = self.photos.list_by_ids_in_product(
            tenant_id=ctx.tenant.id,
            product_id=product.id,
            photo_ids=payload.photo_ids,
        )
        if len(photos_to_move) != len(set(payload.photo_ids)):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Alguna de las fotos seleccionadas no pertenece a este producto.",
            )

        if payload.target_folder_id is not None:
            target_folder = self.folders.get_by_id(ctx.tenant.id, payload.target_folder_id)
            if target_folder is None or target_folder.product_id != product.id:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="La carpeta destino no existe en este producto.",
                )

            already_in_target = sum(1 for p in photos_to_move if p.folder_id == target_folder.id)
            existing_count = self.photos.count_active_for_folder(ctx.tenant.id, target_folder.id)
            incoming_new = len(photos_to_move) - already_in_target

            if existing_count + incoming_new > MAX_PHOTOS_PER_FOLDER:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"La Carpeta {target_folder.folder_number} admite máximo {MAX_PHOTOS_PER_FOLDER} fotos.",
                )
            next_pos = self.photos.next_position_for_folder(ctx.tenant.id, target_folder.id)
        else:
            next_pos = self.photos.next_position_for_loose(ctx.tenant.id, product.id)

        by_id = {p.id: p for p in photos_to_move}
        ordered = [by_id[pid] for pid in dict.fromkeys(payload.photo_ids)]
        for offset, photo in enumerate(ordered):
            photo.folder_id = payload.target_folder_id
            photo.position = next_pos + offset

        self.audit.log(
            action="PHOTOS_MOVED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="product",
            entity_id=product.id,
            details={
                "count": len(ordered),
                "target_folder_id": payload.target_folder_id,
            },
            ip_address=ip_address,
        )
        self.db.commit()
        return [PhotoRead.model_validate(p) for p in ordered]

    def reorder_photos(
        self,
        ctx: AuthContext,
        folder_id: str,
        payload: ReorderPhotosRequest,
        ip_address: Optional[str] = None,
    ) -> list[PhotoRead]:
        folder = self.folders.get_by_id(ctx.tenant.id, folder_id)
        if folder is None or folder.product is None or folder.product.deleted_at is not None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Carpeta no encontrada en este espacio.",
            )

        active_photos = self.photos.list_active_for_folder(ctx.tenant.id, folder.id)
        by_id = {p.id: p for p in active_photos}

        if len(payload.photo_ids) != len(by_id) or set(payload.photo_ids) != set(by_id.keys()):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="La lista photo_ids debe incluir exactamente todas las fotos activas de la carpeta.",
            )

        for index, pid in enumerate(payload.photo_ids, start=1):
            by_id[pid].position = index

        self.audit.log(
            action="PHOTOS_REORDERED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="folder",
            entity_id=folder.id,
            ip_address=ip_address,
        )
        self.db.commit()
        ordered = [by_id[pid] for pid in payload.photo_ids]
        return [PhotoRead.model_validate(p) for p in ordered]

    def get_photo_file(
        self,
        ctx: AuthContext,
        photo_id: str,
        variant: str = "full",
    ) -> PhotoDownloadPayload:
        photo = self.photos.get_by_id(ctx.tenant.id, photo_id, include_trashed=True)
        if photo is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Foto no encontrada en este espacio.",
            )

        if photo.folder_id is not None and photo.folder is not None and photo.folder.product is not None:
            product = photo.folder.product
            folder_tag = f"carpeta{photo.folder.folder_number}"
        else:
            product_opt = self.photos.get_product_for_photo(ctx.tenant.id, photo.product_id)
            if product_opt is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Foto no encontrada en este espacio.",
                )
            product = product_opt
            folder_tag = "suelta"

        use_thumb = variant == "thumb" and bool(photo.thumb_storage_key)
        target_key = photo.thumb_storage_key if use_thumb and photo.thumb_storage_key else photo.storage_key
        verify_key_belongs_to_tenant(target_key, ctx.tenant.id)
        try:
            content = self.storage.read_bytes(target_key)
            resolved_mime = "image/webp" if use_thumb else photo.mime_type
        except FileNotFoundError as exc:
            if use_thumb:
                verify_key_belongs_to_tenant(photo.storage_key, ctx.tenant.id)
                try:
                    content = self.storage.read_bytes(photo.storage_key)
                    resolved_mime = photo.mime_type
                    target_key = photo.storage_key
                except FileNotFoundError as exc2:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail="El archivo de imagen no se encuentra en el almacenamiento.",
                    ) from exc2
            else:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="El archivo de imagen no se encuentra en el almacenamiento.",
                ) from exc

        ext = target_key.rsplit(".", 1)[-1] if "." in target_key else "jpg"
        code_slug = slugify_text(product.code or product.name or "producto")
        filename = f"{code_slug}_{folder_tag}_foto{photo.position:02d}.{ext}"

        return PhotoDownloadPayload(
            content=content,
            mime_type=resolved_mime,
            download_filename=filename,
        )

    def get_photo_signed_url(
        self,
        ctx: AuthContext,
        photo_id: str,
        variant: str = "thumb",
        download: bool = False,
    ) -> PhotoSignedUrlResponse:
        """
        Valida AuthContext + tenant_id y genera una Presigned URL de corta vida (TTL 6 min)
        para servir directamente `thumb` (WebP) o `full` desde Cloudflare R2 sin proxiar bytes.
        """
        photo = self.photos.get_by_id(ctx.tenant.id, photo_id, include_trashed=True)
        if photo is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Foto no encontrada en este espacio.",
            )

        if photo.folder_id is not None and photo.folder is not None and photo.folder.product is not None:
            product = photo.folder.product
            folder_tag = f"carpeta{photo.folder.folder_number}"
        else:
            product_opt = self.photos.get_product_for_photo(ctx.tenant.id, photo.product_id)
            if product_opt is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Foto no encontrada en este espacio.",
                )
            product = product_opt
            folder_tag = "suelta"

        use_thumb = variant == "thumb" and bool(photo.thumb_storage_key)
        resolved_variant = "thumb" if use_thumb else "full"
        target_key = photo.thumb_storage_key if use_thumb and photo.thumb_storage_key else photo.storage_key
        resolved_mime = "image/webp" if use_thumb else photo.mime_type

        verify_key_belongs_to_tenant(target_key, ctx.tenant.id)

        ext = target_key.rsplit(".", 1)[-1] if "." in target_key else "jpg"
        code_slug = slugify_text(product.code or product.name or "producto")
        filename = f"{code_slug}_{folder_tag}_foto{photo.position:02d}.{ext}"
        disposition = f'attachment; filename="{filename}"' if download else f'inline; filename="{filename}"'

        signed_url = self.storage.generate_presigned_get_url(
            target_key,
            expires_in_seconds=PRESIGNED_URL_TTL_SECONDS,
            response_content_type=resolved_mime,
            response_content_disposition=disposition,
        )
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=PRESIGNED_URL_TTL_SECONDS)

        return PhotoSignedUrlResponse(
            photo_id=photo.id,
            variant=resolved_variant,  # type: ignore[arg-type]
            delivery="presigned" if signed_url else "proxy",
            url=signed_url,
            expires_in=PRESIGNED_URL_TTL_SECONDS,
            expires_at=expires_at,
            mime_type=resolved_mime,
        )

    def build_folder_zip(
        self,
        ctx: AuthContext,
        folder_id: str,
        include_text: bool = True,
        ip_address: Optional[str] = None,
    ) -> tuple[bytes, str]:
        folder = self.folders.get_by_id(ctx.tenant.id, folder_id)
        if folder is None or folder.product is None or folder.product.deleted_at is not None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Carpeta no encontrada en este espacio.",
            )

        active_photos = self.photos.list_active_for_folder(ctx.tenant.id, folder.id)
        if not active_photos:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Esta carpeta todavía no tiene fotos para descargar.",
            )

        code_slug = slugify_text(folder.product.code or folder.product.name or "producto")
        zip_buffer = io.BytesIO()

        with zipfile.ZipFile(zip_buffer, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            for index, photo in enumerate(active_photos, start=1):
                verify_key_belongs_to_tenant(photo.storage_key, ctx.tenant.id)
                try:
                    img_bytes = self.storage.read_bytes(photo.storage_key)
                except FileNotFoundError:
                    continue
                ext = photo.storage_key.rsplit(".", 1)[-1] if "." in photo.storage_key else "jpg"
                arc_name = f"{index:02d}_{code_slug}_c{folder.folder_number}.{ext}"
                zf.writestr(arc_name, img_bytes)

            if include_text and (folder.title or folder.description):
                ficha = (
                    f"CÓDIGO PRODUCTO: {folder.product.code or 'Sin código'}\n"
                    f"PRODUCTO: {folder.product.name or '-'}\n"
                    f"TALLA: {folder.product.size or '-'}\n"
                    f"MARCA: {folder.product.brand or '-'}\n"
                    f"CARPETA: #{folder.folder_number} ({folder.label or 'Sin etiqueta'})\n"
                    f"{'-' * 45}\n"
                    f"TÍTULO:\n{folder.title}\n\n"
                    f"PRECIO:\n{folder.price} EUR\n\n"
                    f"DESCRIPCIÓN:\n{folder.description}\n"
                )
                zf.writestr("info_producto.txt", ficha.encode("utf-8"))

        self.audit.log(
            action="FOLDER_ZIP_DOWNLOADED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="folder",
            entity_id=folder.id,
            details={"photos_count": len(active_photos)},
            ip_address=ip_address,
        )
        self.db.commit()

        zip_filename = f"{code_slug}_carpeta{folder.folder_number}.zip"
        return zip_buffer.getvalue(), zip_filename

    def build_product_loose_zip(
        self,
        ctx: AuthContext,
        product_id: str,
        ip_address: Optional[str] = None,
    ) -> tuple[bytes, str]:
        product = self.products.get_by_id(ctx.tenant.id, product_id)
        if product is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Producto no encontrado.",
            )

        loose_photos = self.photos.list_loose_for_product(ctx.tenant.id, product.id, limit=200)
        if not loose_photos:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No hay fotos sueltas en este producto para descargar.",
            )

        code_slug = slugify_text(product.code or product.name or "producto")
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

            if product.description or product.base_price or product.size:
                ficha = (
                    f"CÓDIGO: {product.code or 'Sin código'}\n"
                    f"PRODUCTO: {product.name or '-'}\n"
                    f"TALLA: {product.size or '-'}\n"
                    f"PRECIO: {product.base_price or '-'} EUR\n\n"
                    f"DESCRIPCIÓN:\n{product.description or ''}\n"
                )
                zf.writestr("info_producto.txt", ficha.encode("utf-8"))

        self.audit.log(
            action="PRODUCT_ZIP_DOWNLOADED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="product",
            entity_id=product.id,
            details={"photos_count": len(loose_photos)},
            ip_address=ip_address,
        )
        self.db.commit()
        return zip_buffer.getvalue(), f"{code_slug}_fotos.zip"

    def list_photos(
        self,
        ctx: AuthContext,
        product_id: Optional[str] = None,
        folder_id: Optional[str] = None,
        loose_only: bool = False,
        only_trashed: bool = False,
        limit: int = 24,
        offset: int = 0,
    ) -> PhotoListResponse:
        if only_trashed and not ctx.has_scope("catalog:delete"):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="No tienes permisos de eliminación para ver la papelera.",
            )
        if folder_id is not None:
            folder = self.folders.get_by_id(ctx.tenant.id, folder_id, include_trashed=True)
            if folder is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Carpeta no encontrada en este espacio.",
                )

        rows, total = self.photos.list_paginated(
            tenant_id=ctx.tenant.id,
            product_id=product_id,
            folder_id=folder_id,
            loose_only=loose_only,
            only_trashed=only_trashed,
            limit=limit,
            offset=offset,
        )
        items: list[PhotoRead] = []
        for photo, p_code, fld_num, eff_deleted in rows:
            dto = PhotoRead.model_validate(photo)
            dto.product_code = p_code
            dto.folder_number = fld_num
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
        product = self.products.get_by_id(ctx.tenant.id, photo.product_id, include_trashed=True)
        if product is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="El producto asociado a esta foto ya no existe.",
            )

        was_trashed = (
            photo.deleted_at is not None
            or product.deleted_at is not None
            or (photo.folder is not None and photo.folder.deleted_at is not None)
        )
        if not was_trashed:
            return False

        if product.deleted_at is not None:
            fallback_dt = product.deleted_at
            self.db.execute(
                update(Photo)
                .where(
                    Photo.tenant_id == ctx.tenant.id,
                    Photo.product_id == product.id,
                    Photo.id != photo.id,
                    Photo.deleted_at.is_(None),
                )
                .values(deleted_at=fallback_dt)
            )
            self.db.execute(
                update(Folder)
                .where(
                    Folder.tenant_id == ctx.tenant.id,
                    Folder.product_id == product.id,
                    Folder.deleted_at.is_(None),
                )
                .values(deleted_at=fallback_dt)
            )
            product.deleted_at = None

        target_folder: Optional[Folder] = None
        if photo.folder_id is not None:
            target_folder = self.folders.get_by_id(
                ctx.tenant.id,
                photo.folder_id,
                include_trashed=True,
            )
            if target_folder is not None and target_folder.deleted_at is not None:
                fld_dt = target_folder.deleted_at
                self.db.execute(
                    update(Photo)
                    .where(
                        Photo.tenant_id == ctx.tenant.id,
                        Photo.folder_id == target_folder.id,
                        Photo.id != photo.id,
                        Photo.deleted_at.is_(None),
                    )
                    .values(deleted_at=fld_dt)
                )
                target_folder.deleted_at = None

        if target_folder is None:
            active_folders, _ = self.folders.list_for_product(
                tenant_id=ctx.tenant.id,
                product_id=product.id,
                limit=1,
                offset=0,
            )
            if active_folders:
                target_folder = active_folders[0]
            else:
                target_folder = self.folders.create_with_next_number(
                    tenant_id=ctx.tenant.id,
                    product_id=product.id,
                    created_by_user_id=ctx.user.id,
                    title="",
                    description="",
                    price=Decimal("0.00"),
                )
            photo.folder_id = target_folder.id

        active_count = self.photos.count_active_for_folder(ctx.tenant.id, target_folder.id)
        if active_count >= MAX_PHOTOS_PER_FOLDER:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"La carpeta destino ya alcanzó el máximo de {MAX_PHOTOS_PER_FOLDER} fotos activas.",
            )

        photo.position = self.photos.next_position_for_folder(ctx.tenant.id, target_folder.id)
        photo.deleted_at = None
        self.db.flush()
        return True

    def _cleanup_empty_trashed_containers(
        self,
        tenant_id: str,
        folder_ids: set[str],
        product_ids: set[str],
    ) -> None:
        for fid in folder_ids:
            fld = self.folders.get_by_id(tenant_id, fid, include_trashed=True)
            if fld is not None and fld.deleted_at is not None:
                if self.photos.count_any_for_folder(tenant_id, fid) == 0:
                    self.db.delete(fld)
                    self.db.flush()

        for prod_id in product_ids:
            prod = self.products.get_by_id(tenant_id, prod_id, include_trashed=True)
            if prod is not None and prod.deleted_at is not None:
                if self.photos.count_any_for_product(tenant_id, prod_id) == 0:
                    self.db.delete(prod)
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
        background_tasks: Optional[BackgroundTasks] = None,
    ) -> None:
        photo = self.photos.get_by_id(ctx.tenant.id, photo_id, include_trashed=True)
        if photo is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Foto no encontrada en este espacio.",
            )
        keys_to_delete = [photo.storage_key]
        verify_key_belongs_to_tenant(photo.storage_key, ctx.tenant.id)
        if photo.thumb_storage_key:
            verify_key_belongs_to_tenant(photo.thumb_storage_key, ctx.tenant.id)
            keys_to_delete.append(photo.thumb_storage_key)
        folder_ids = {photo.folder_id} if photo.folder_id else set()
        product_ids = {photo.product_id}

        archived_keys = RetentionService(self.db, storage=self.storage).archive_sale_cover_photos_before_permanent_delete(
            ctx.tenant.id,
            photo_ids={photo_id},
        )
        try:
            self.db.delete(photo)
            self.db.flush()
            self._cleanup_empty_trashed_containers(ctx.tenant.id, folder_ids, product_ids)

            self.audit.log(
                action="PHOTO_PERMANENTLY_DELETED",
                tenant_id=ctx.tenant.id,
                user_id=ctx.user.id,
                entity_type="photo",
                entity_id=photo_id,
                ip_address=ip_address,
            )
            self.db.commit()
        except Exception:
            self.db.rollback()
            for key in archived_keys:
                try:
                    self.storage.delete_file(key)
                except Exception:
                    pass
            raise
        resolve_task_queue(background_tasks=background_tasks).enqueue(
            run_delete_storage_keys_job,
            tenant_id=ctx.tenant.id,
            storage_keys=keys_to_delete,
            delete_fn=self.storage.delete_file,
        )

    def bulk_permanent_delete_photos(
        self,
        ctx: AuthContext,
        photo_ids: list[str],
        ip_address: Optional[str] = None,
        background_tasks: Optional[BackgroundTasks] = None,
    ) -> BulkPhotosActionResponse:
        unique_ids = list(dict.fromkeys(photo_ids))
        deleted_photos_count = 0
        storage_keys: list[str] = []
        folder_ids: set[str] = set()
        product_ids: set[str] = set()

        archived_keys = RetentionService(self.db, storage=self.storage).archive_sale_cover_photos_before_permanent_delete(
            ctx.tenant.id,
            photo_ids=set(unique_ids),
        )
        try:
            for pid in unique_ids:
                photo = self.photos.get_by_id(ctx.tenant.id, pid, include_trashed=True)
                if photo is None:
                    continue
                verify_key_belongs_to_tenant(photo.storage_key, ctx.tenant.id)
                storage_keys.append(photo.storage_key)
                if photo.thumb_storage_key:
                    verify_key_belongs_to_tenant(photo.thumb_storage_key, ctx.tenant.id)
                    storage_keys.append(photo.thumb_storage_key)
                deleted_photos_count += 1
                if photo.folder_id:
                    folder_ids.add(photo.folder_id)
                product_ids.add(photo.product_id)
                self.db.delete(photo)

            if deleted_photos_count:
                self.db.flush()
                self._cleanup_empty_trashed_containers(ctx.tenant.id, folder_ids, product_ids)
                self.audit.log(
                    action="PHOTO_PERMANENTLY_DELETED",
                    tenant_id=ctx.tenant.id,
                    user_id=ctx.user.id,
                    entity_type="photo",
                    details={"photos_count": deleted_photos_count},
                    ip_address=ip_address,
                )
                self.db.commit()
        except Exception:
            self.db.rollback()
            for key in archived_keys:
                try:
                    self.storage.delete_file(key)
                except Exception:
                    pass
            raise

        if deleted_photos_count:
            resolve_task_queue(background_tasks=background_tasks).enqueue(
                run_delete_storage_keys_job,
                tenant_id=ctx.tenant.id,
                storage_keys=storage_keys,
                delete_fn=self.storage.delete_file,
            )

        return BulkPhotosActionResponse(processed_count=deleted_photos_count)

    def empty_trash(
        self,
        ctx: AuthContext,
        ip_address: Optional[str] = None,
        background_tasks: Optional[BackgroundTasks] = None,
    ) -> BulkPhotosActionResponse:
        stmt = (
            select(Photo)
            .join(Product, Product.id == Photo.product_id)
            .outerjoin(Folder, Folder.id == Photo.folder_id)
            .where(
                Photo.tenant_id == ctx.tenant.id,
                or_(
                    Photo.deleted_at.is_not(None),
                    Product.deleted_at.is_not(None),
                    Folder.deleted_at.is_not(None),
                ),
            )
        )
        trashed_photos = list(self.db.scalars(stmt).all())
        deleted_photos_count = len(trashed_photos)
        storage_keys: list[str] = []

        archived_keys = RetentionService(self.db, storage=self.storage).archive_sale_cover_photos_before_permanent_delete(
            ctx.tenant.id,
            photo_ids={p.id for p in trashed_photos},
        )
        try:
            for photo in trashed_photos:
                verify_key_belongs_to_tenant(photo.storage_key, ctx.tenant.id)
                storage_keys.append(photo.storage_key)
                if photo.thumb_storage_key:
                    verify_key_belongs_to_tenant(photo.thumb_storage_key, ctx.tenant.id)
                    storage_keys.append(photo.thumb_storage_key)
                self.db.delete(photo)

            self.db.flush()

            empty_folders = list(
                self.db.scalars(
                    select(Folder).where(
                        Folder.tenant_id == ctx.tenant.id,
                        Folder.deleted_at.is_not(None),
                    )
                ).all()
            )
            for fld in empty_folders:
                if self.photos.count_any_for_folder(ctx.tenant.id, fld.id) == 0:
                    self.db.delete(fld)

            self.db.flush()

            empty_products = list(
                self.db.scalars(
                    select(Product).where(
                        Product.tenant_id == ctx.tenant.id,
                        Product.deleted_at.is_not(None),
                    )
                ).all()
            )
            for prod in empty_products:
                if self.photos.count_any_for_product(ctx.tenant.id, prod.id) == 0:
                    self.db.delete(prod)

            if deleted_photos_count or empty_folders or empty_products:
                self.audit.log(
                    action="PHOTO_PERMANENTLY_DELETED",
                    tenant_id=ctx.tenant.id,
                    user_id=ctx.user.id,
                    entity_type="photo",
                    details={"photos_count": deleted_photos_count},
                    ip_address=ip_address,
                )
                self.db.commit()
        except Exception:
            self.db.rollback()
            for key in archived_keys:
                try:
                    self.storage.delete_file(key)
                except Exception:
                    pass
            raise

        if (deleted_photos_count or empty_folders or empty_products) and storage_keys:
            resolve_task_queue(background_tasks=background_tasks).enqueue(
                run_delete_storage_keys_job,
                tenant_id=ctx.tenant.id,
                storage_keys=storage_keys,
                delete_fn=self.storage.delete_file,
            )

        return BulkPhotosActionResponse(processed_count=deleted_photos_count)
