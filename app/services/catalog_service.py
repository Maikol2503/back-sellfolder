from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

from fastapi import HTTPException, status
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.api.deps import AuthContext
from app.models.folder import Folder
from app.models.product import Product
from app.repositories.audit_repository import AuditRepository
from app.repositories.folder_repository import FolderRepository
from app.repositories.photo_repository import PhotoRepository
from app.repositories.product_repository import ProductRepository, ProductWithStats
from app.schemas.catalog import (
    CreateFolderRequest,
    CreateProductRequest,
    FolderListResponse,
    FolderRead,
    PhotoRead,
    ProductDetailRead,
    ProductListResponse,
    ProductSummaryRead,
    TakenByUserRead,
    TakeFolderRequest,
    UpdateFolderRequest,
    UpdateProductRequest,
)
from app.services.notification_service import NotificationService
from app.services.storage_service import storage_backend


class CatalogService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.products = ProductRepository(db)
        self.folders = FolderRepository(db)
        self.photos = PhotoRepository(db)
        self.audit = AuditRepository(db)

    @staticmethod
    def _to_folder_read(folder: Folder) -> FolderRead:
        taken_by = (
            TakenByUserRead.model_validate(folder.taken_by_user)
            if folder.taken_by_user is not None
            else None
        )
        active_photos = sorted(
            [p for p in (folder.photos or []) if p.deleted_at is None],
            key=lambda p: (p.position, p.created_at),
        )
        return FolderRead(
            id=folder.id,
            product_id=folder.product_id,
            folder_number=folder.folder_number,
            label=folder.label,
            title=folder.title,
            description=folder.description,
            price=folder.price,
            is_taken=folder.is_taken,
            taken_by=taken_by,
            taken_at=folder.taken_at,
            taken_note=folder.taken_note,
            times_taken=folder.times_taken,
            is_published=bool(folder.is_published),
            published_at=folder.published_at,
            photos_count=len(active_photos),
            photos=[PhotoRead.model_validate(p) for p in active_photos],
            deleted_at=folder.deleted_at,
            created_at=folder.created_at,
            updated_at=folder.updated_at,
        )

    @staticmethod
    def _to_product_summary_from_stats(entry: ProductWithStats) -> ProductSummaryRead:
        p = entry.product
        return ProductSummaryRead(
            id=p.id,
            code=p.code,
            name=p.name,
            size=p.size,
            brand=p.brand,
            base_price=p.base_price,
            status=p.status,  # type: ignore[arg-type]
            total_folders_count=entry.total_folders_count,
            available_folders_count=entry.available_folders_count,
            loose_photos_count=entry.loose_photos_count,
            cover_photo_id=entry.cover_photo_id,
            taken_by_names=entry.taken_by_names,
            deleted_at=p.deleted_at,
            created_at=p.created_at,
            updated_at=p.updated_at,
        )

    def _build_product_detail(
        self,
        tenant_id: str,
        product: Product,
        include_trashed_folders: bool = False,
        folders_limit: int = 20,
        folders_offset: int = 0,
    ) -> ProductDetailRead:
        total_folders, avail_folders, loose_count, cover_id = self.products.get_stats_for_product(
            tenant_id=tenant_id,
            product_id=product.id,
        )
        loose_rows = self.photos.list_loose_for_product(
            tenant_id=tenant_id,
            product_id=product.id,
            limit=100,
            offset=0,
        )
        page_folders, page_total = self.folders.list_for_product(
            tenant_id=tenant_id,
            product_id=product.id,
            include_trashed=include_trashed_folders,
            limit=folders_limit,
            offset=folders_offset,
        )
        return ProductDetailRead(
            id=product.id,
            code=product.code,
            name=product.name,
            size=product.size,
            brand=product.brand,
            base_price=product.base_price,
            status=product.status,  # type: ignore[arg-type]
            total_folders_count=total_folders,
            available_folders_count=avail_folders,
            loose_photos_count=loose_count,
            cover_photo_id=cover_id,
            deleted_at=product.deleted_at,
            created_at=product.created_at,
            updated_at=product.updated_at,
            description=product.description,
            notes=product.notes,
            loose_photos=[PhotoRead.model_validate(p) for p in loose_rows],
            folders=[self._to_folder_read(f) for f in page_folders],
            folders_total=page_total,
            folders_limit=folders_limit,
            folders_offset=folders_offset,
            folders_has_more=(folders_offset + len(page_folders)) < page_total,
        )

    # ---------------- PRODUCTOS (PRODUCTS) ----------------

    def create_product(
        self,
        ctx: AuthContext,
        payload: CreateProductRequest,
        ip_address: Optional[str] = None,
    ) -> ProductDetailRead:
        raw_code = (payload.code or "").strip()
        final_code: Optional[str] = None
        if raw_code:
            existing = self.products.get_by_code_any_status(ctx.tenant.id, raw_code)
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

        product = self.products.create(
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
            action="PRODUCT_CREATED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="product",
            entity_id=product.id,
            details={"code": product.code, "name": product.name},
            ip_address=ip_address,
        )
        self.db.commit()
        return self._build_product_detail(ctx.tenant.id, product)

    def list_products(
        self,
        ctx: AuthContext,
        q: Optional[str] = None,
        status_filter: Optional[str] = None,
        has_available_folders: Optional[bool] = None,
        taken_by_user_id: Optional[str] = None,
        is_published: Optional[bool] = None,
        only_trashed: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> ProductListResponse:
        items, total = self.products.list_for_tenant(
            tenant_id=ctx.tenant.id,
            q=q,
            status_filter=status_filter,
            has_available_folders=has_available_folders,
            taken_by_user_id=taken_by_user_id,
            is_published=is_published,
            only_trashed=only_trashed,
            limit=limit,
            offset=offset,
        )
        return ProductListResponse(
            items=[self._to_product_summary_from_stats(entry) for entry in items],
            total=total,
            limit=limit,
            offset=offset,
            has_more=(offset + len(items)) < total,
        )

    def get_product(
        self,
        ctx: AuthContext,
        product_id: str,
        include_trashed_folders: bool = False,
        folders_limit: int = 20,
        folders_offset: int = 0,
    ) -> ProductDetailRead:
        product = self.products.get_by_id(
            tenant_id=ctx.tenant.id,
            product_id=product_id,
            include_trashed=include_trashed_folders,
        )
        if product is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Producto no encontrado en este espacio.",
            )
        return self._build_product_detail(
            tenant_id=ctx.tenant.id,
            product=product,
            include_trashed_folders=include_trashed_folders,
            folders_limit=folders_limit,
            folders_offset=folders_offset,
        )

    def list_folders_for_product(
        self,
        ctx: AuthContext,
        product_id: str,
        is_taken: Optional[bool] = None,
        only_trashed: bool = False,
        limit: int = 20,
        offset: int = 0,
    ) -> FolderListResponse:
        product = self.products.get_by_id(
            ctx.tenant.id,
            product_id,
            include_trashed=only_trashed,
        )
        if product is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Producto no encontrado en este espacio.",
            )

        rows, total = self.folders.list_for_product(
            tenant_id=ctx.tenant.id,
            product_id=product.id,
            is_taken=is_taken,
            only_trashed=only_trashed,
            limit=limit,
            offset=offset,
        )
        return FolderListResponse(
            items=[self._to_folder_read(f) for f in rows],
            total=total,
            limit=limit,
            offset=offset,
            has_more=(offset + len(rows)) < total,
        )

    def update_product(
        self,
        ctx: AuthContext,
        product_id: str,
        payload: UpdateProductRequest,
        ip_address: Optional[str] = None,
    ) -> ProductDetailRead:
        product = self.products.get_by_id(ctx.tenant.id, product_id)
        if product is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Producto no encontrado en este espacio.",
            )

        fields_set = payload.model_fields_set

        if "code" in fields_set:
            new_code = (payload.code or "").strip() or None
            if new_code != product.code:
                if new_code is not None:
                    clash = self.products.get_by_code_any_status(ctx.tenant.id, new_code)
                    if clash is not None and clash.id != product.id:
                        raise HTTPException(
                            status_code=status.HTTP_409_CONFLICT,
                            detail=f"El código '{new_code}' ya está en uso en tu espacio.",
                        )
                product.code = new_code

        if "name" in fields_set:
            cleaned_name = (payload.name or "").strip()
            product.name = cleaned_name if cleaned_name else None

        if "description" in fields_set:
            product.description = payload.description.strip() if payload.description else None
        if "size" in fields_set:
            product.size = payload.size.strip() if payload.size else None
        if "brand" in fields_set:
            product.brand = payload.brand.strip() if payload.brand else None
        if "base_price" in fields_set:
            product.base_price = payload.base_price
        if "notes" in fields_set:
            product.notes = payload.notes.strip() if payload.notes else None
        if "status" in fields_set and payload.status is not None:
            previous_status = product.status
            product.status = payload.status
            if previous_status != "sold" and payload.status == "sold":
                NotificationService(self.db).notify_product_holders(
                    tenant_id=ctx.tenant.id,
                    product=product,
                    actor_user_id=ctx.user.id,
                    actor_name=ctx.user.full_name,
                    event_type="PRODUCT_SOLD",
                )

        self.audit.log(
            action="PRODUCT_UPDATED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="product",
            entity_id=product.id,
            details={"code": product.code, "status": product.status},
            ip_address=ip_address,
        )
        self.db.commit()
        return self._build_product_detail(ctx.tenant.id, product)

    def update_product_status(
        self,
        ctx: AuthContext,
        product_id: str,
        next_status: str,
        ip_address: Optional[str] = None,
    ) -> ProductDetailRead:
        if not (ctx.membership.is_owner or ctx.membership.can_take or ctx.membership.can_edit):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="No tienes permisos para cambiar el estado de venta.",
            )
        product = self.products.get_by_id(ctx.tenant.id, product_id)
        if product is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Producto no encontrado en este espacio.",
            )

        previous_status = product.status
        product.status = next_status
        if previous_status != "sold" and next_status == "sold":
            NotificationService(self.db).notify_product_holders(
                tenant_id=ctx.tenant.id,
                product=product,
                actor_user_id=ctx.user.id,
                actor_name=ctx.user.full_name,
                event_type="PRODUCT_SOLD",
            )

        self.audit.log(
            action="PRODUCT_STATUS_CHANGED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="product",
            entity_id=product.id,
            details={"from": previous_status, "to": next_status},
            ip_address=ip_address,
        )
        self.db.commit()
        return self._build_product_detail(ctx.tenant.id, product)

    def trash_product(
        self,
        ctx: AuthContext,
        product_id: str,
        ip_address: Optional[str] = None,
    ) -> None:
        product = self.products.get_by_id(ctx.tenant.id, product_id)
        if product is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Producto no encontrado en este espacio.",
            )
        if product.status != "sold":
            NotificationService(self.db).notify_product_holders(
                tenant_id=ctx.tenant.id,
                product=product,
                actor_user_id=ctx.user.id,
                actor_name=ctx.user.full_name,
                event_type="PRODUCT_DELETED",
            )
        now = datetime.now(timezone.utc)
        product.deleted_at = now
        self.db.execute(
            update(Folder)
            .where(
                Folder.tenant_id == ctx.tenant.id,
                Folder.product_id == product.id,
                Folder.deleted_at.is_(None),
            )
            .values(deleted_at=now)
        )
        self.photos.soft_delete_active_for_product(ctx.tenant.id, product.id, now)
        self.audit.log(
            action="PRODUCT_TRASHED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="product",
            entity_id=product.id,
            details={"code": product.code},
            ip_address=ip_address,
        )
        self.db.commit()

    def restore_product(
        self,
        ctx: AuthContext,
        product_id: str,
        ip_address: Optional[str] = None,
    ) -> ProductDetailRead:
        product = self.products.get_by_id(
            ctx.tenant.id,
            product_id,
            include_trashed=True,
        )
        if product is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Producto no encontrado en este espacio.",
            )
        product.deleted_at = None
        self.audit.log(
            action="PRODUCT_RESTORED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="product",
            entity_id=product.id,
            details={"code": product.code},
            ip_address=ip_address,
        )
        self.db.commit()
        return self._build_product_detail(ctx.tenant.id, product)

    def permanent_delete_product(
        self,
        ctx: AuthContext,
        product_id: str,
        ip_address: Optional[str] = None,
    ) -> None:
        product = self.products.get_with_all_files_for_delete(
            ctx.tenant.id,
            product_id,
        )
        if product is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Producto no encontrado en este espacio.",
            )
        if product.deleted_at is None and product.status != "sold":
            NotificationService(self.db).notify_product_holders(
                tenant_id=ctx.tenant.id,
                product=product,
                actor_user_id=ctx.user.id,
                actor_name=ctx.user.full_name,
                event_type="PRODUCT_DELETED",
            )
        code = product.code
        storage_keys = list({p.storage_key for p in (product.all_photos or [])})
        self.db.delete(product)
        self.audit.log(
            action="PRODUCT_PERMANENTLY_DELETED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="product",
            entity_id=product_id,
            details={"code": code},
            ip_address=ip_address,
        )
        self.db.commit()
        for key in storage_keys:
            storage_backend.delete_file(key)

    # ---------------- CARPETAS (FOLDERS) ----------------

    @staticmethod
    def _normalize_folder_text(text: Optional[str]) -> str:
        if not text:
            return ""
        return " ".join(text.strip().lower().split())

    def _ensure_unique_folder_texts_in_product(
        self,
        tenant_id: str,
        product_id: str,
        title: str,
        description: str,
        exclude_folder_id: Optional[str] = None,
    ) -> None:
        norm_title = self._normalize_folder_text(title)
        norm_desc = self._normalize_folder_text(description)
        if not norm_title and not norm_desc:
            return

        siblings, _ = self.folders.list_for_product(
            tenant_id=tenant_id,
            product_id=product_id,
            include_trashed=False,
            limit=100,
            offset=0,
        )
        for other in siblings:
            if exclude_folder_id and other.id == exclude_folder_id:
                continue
            if norm_title and norm_title == self._normalize_folder_text(other.title):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        f"El título es idéntico al de la Carpeta {other.folder_number}. "
                        "Cámbialo para evitar que las plataformas detecten contenido duplicado."
                    ),
                )
            if norm_desc and norm_desc == self._normalize_folder_text(other.description):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        f"La descripción es idéntica a la de la Carpeta {other.folder_number}. "
                        "Varía la redacción para evitar que las plataformas detecten contenido duplicado."
                    ),
                )

    def create_folder(
        self,
        ctx: AuthContext,
        product_id: str,
        payload: CreateFolderRequest,
        ip_address: Optional[str] = None,
    ) -> FolderRead:
        product = self.products.get_by_id(ctx.tenant.id, product_id)
        if product is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Producto no encontrado o en papelera.",
            )

        clean_title = (payload.title or "").strip()
        clean_desc = (payload.description or "").strip()
        self._ensure_unique_folder_texts_in_product(
            tenant_id=ctx.tenant.id,
            product_id=product.id,
            title=clean_title,
            description=clean_desc,
        )

        next_num = self.folders.next_folder_number(ctx.tenant.id, product.id)
        folder = self.folders.create(
            tenant_id=ctx.tenant.id,
            product_id=product.id,
            created_by_user_id=ctx.user.id,
            folder_number=next_num,
            title=clean_title,
            description=clean_desc,
            price=payload.price if payload.price is not None else Decimal("0.00"),
            label=payload.label,
        )

        self.audit.log(
            action="FOLDER_CREATED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="folder",
            entity_id=folder.id,
            details={"product_code": product.code, "folder_number": folder.folder_number},
            ip_address=ip_address,
        )
        self.db.commit()
        return self._to_folder_read(folder)

    def get_folder(self, ctx: AuthContext, folder_id: str) -> FolderRead:
        folder = self.folders.get_by_id(ctx.tenant.id, folder_id)
        if folder is None or folder.product is None or folder.product.deleted_at is not None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Carpeta no encontrada en este espacio.",
            )
        return self._to_folder_read(folder)

    def update_folder(
        self,
        ctx: AuthContext,
        folder_id: str,
        payload: UpdateFolderRequest,
        ip_address: Optional[str] = None,
    ) -> FolderRead:
        folder = self.folders.get_by_id(ctx.tenant.id, folder_id)
        if folder is None or folder.product is None or folder.product.deleted_at is not None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Carpeta no encontrada en este espacio.",
            )

        fields_set = payload.model_fields_set
        next_title = payload.title.strip() if ("title" in fields_set and payload.title is not None) else folder.title
        next_desc = (
            payload.description.strip()
            if ("description" in fields_set and payload.description is not None)
            else folder.description
        )
        if "title" in fields_set or "description" in fields_set:
            self._ensure_unique_folder_texts_in_product(
                tenant_id=ctx.tenant.id,
                product_id=folder.product_id,
                title=next_title,
                description=next_desc,
                exclude_folder_id=folder.id,
            )

        if "label" in fields_set:
            folder.label = payload.label.strip() if payload.label else None
        if "title" in fields_set and payload.title is not None:
            folder.title = next_title
        if "description" in fields_set and payload.description is not None:
            folder.description = next_desc
        if "price" in fields_set and payload.price is not None:
            folder.price = payload.price

        self.audit.log(
            action="FOLDER_UPDATED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="folder",
            entity_id=folder.id,
            ip_address=ip_address,
        )
        self.db.commit()
        return self._to_folder_read(folder)

    def take_folder(
        self,
        ctx: AuthContext,
        folder_id: str,
        payload: TakeFolderRequest,
        ip_address: Optional[str] = None,
    ) -> FolderRead:
        folder = self.folders.get_by_id(ctx.tenant.id, folder_id)
        if folder is None or folder.product is None or folder.product.deleted_at is not None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Carpeta no encontrada en este espacio.",
            )

        if folder.product.status == "sold":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Este producto ya está marcado como VENDIDO; no se debe volver a publicar.",
            )

        now = datetime.now(timezone.utc)
        won = self.folders.atomic_take(
            tenant_id=ctx.tenant.id,
            folder_id=folder.id,
            user_id=ctx.user.id,
            note=payload.note,
            now=now,
        )
        if not won:
            self.db.expire(folder)
            refreshed = self.folders.get_by_id(ctx.tenant.id, folder_id)
            who = (
                refreshed.taken_by_user.full_name
                if refreshed and refreshed.taken_by_user
                else "otro miembro"
            )
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Esta carpeta ya fue apartada por {who}. Elige otra carpeta disponible.",
            )

        self.audit.log(
            action="FOLDER_TAKEN",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="folder",
            entity_id=folder.id,
            details={
                "product_code": folder.product.code,
                "folder_number": folder.folder_number,
                "note": payload.note,
            },
            ip_address=ip_address,
        )
        self.db.commit()
        self.db.expire(folder)
        updated = self.folders.get_by_id(ctx.tenant.id, folder.id)
        return self._to_folder_read(updated or folder)

    def release_folder(
        self,
        ctx: AuthContext,
        folder_id: str,
        ip_address: Optional[str] = None,
    ) -> FolderRead:
        folder = self.folders.get_by_id(ctx.tenant.id, folder_id)
        if folder is None or folder.product is None or folder.product.deleted_at is not None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Carpeta no encontrada en este espacio.",
            )

        if folder.is_taken:
            is_holder = folder.taken_by_user_id == ctx.user.id
            is_manager = bool(ctx.membership.is_owner) or bool(ctx.membership.can_manage_team)
            if not is_holder and not is_manager:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Solo la persona que apartó esta carpeta (o el propietario) puede liberarla.",
                )

        folder.is_taken = False
        folder.taken_by_user_id = None
        folder.taken_at = None
        folder.taken_note = None
        folder.is_published = False
        folder.published_at = None

        self.audit.log(
            action="FOLDER_RELEASED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="folder",
            entity_id=folder.id,
            details={
                "product_code": folder.product.code,
                "folder_number": folder.folder_number,
            },
            ip_address=ip_address,
        )
        self.db.commit()
        self.db.expire(folder)
        updated = self.folders.get_by_id(ctx.tenant.id, folder.id)
        return self._to_folder_read(updated or folder)

    def set_folder_published(
        self,
        ctx: AuthContext,
        folder_id: str,
        is_published: bool,
        ip_address: Optional[str] = None,
    ) -> FolderRead:
        folder = self.folders.get_by_id(ctx.tenant.id, folder_id)
        if folder is None or folder.product is None or folder.product.deleted_at is not None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Carpeta no encontrada en este espacio.",
            )

        if not folder.is_taken:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Primero debes apartar esta carpeta antes de marcarla como publicada.",
            )

        is_holder = folder.taken_by_user_id == ctx.user.id
        is_manager = bool(ctx.membership.is_owner) or bool(ctx.membership.can_manage_team)
        if not is_holder and not is_manager:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Solo la persona que apartó esta carpeta (o el propietario) puede marcarla como publicada.",
            )

        if is_published and folder.product.status == "sold":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Este producto ya está marcado como VENDIDO.",
            )

        folder.is_published = is_published
        folder.published_at = datetime.now(timezone.utc) if is_published else None

        self.audit.log(
            action="FOLDER_PUBLISHED" if is_published else "FOLDER_UNPUBLISHED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="folder",
            entity_id=folder.id,
            details={
                "product_code": folder.product.code,
                "folder_number": folder.folder_number,
                "is_published": is_published,
            },
            ip_address=ip_address,
        )
        self.db.commit()
        self.db.expire(folder)
        updated = self.folders.get_by_id(ctx.tenant.id, folder.id)
        return self._to_folder_read(updated or folder)

    def trash_folder(
        self,
        ctx: AuthContext,
        folder_id: str,
        ip_address: Optional[str] = None,
    ) -> None:
        folder = self.folders.get_by_id(ctx.tenant.id, folder_id)
        if folder is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Carpeta no encontrada en este espacio.",
            )
        now = datetime.now(timezone.utc)
        folder.deleted_at = now
        self.photos.soft_delete_active_for_folder(ctx.tenant.id, folder.id, now)
        self.audit.log(
            action="FOLDER_TRASHED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="folder",
            entity_id=folder.id,
            ip_address=ip_address,
        )
        self.db.commit()

    def restore_folder(
        self,
        ctx: AuthContext,
        folder_id: str,
        ip_address: Optional[str] = None,
    ) -> FolderRead:
        folder = self.folders.get_by_id(ctx.tenant.id, folder_id, include_trashed=True)
        if folder is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Carpeta no encontrada en este espacio.",
            )
        folder.deleted_at = None
        self.audit.log(
            action="FOLDER_RESTORED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="folder",
            entity_id=folder.id,
            ip_address=ip_address,
        )
        self.db.commit()
        return self._to_folder_read(folder)

    def permanent_delete_folder(
        self,
        ctx: AuthContext,
        folder_id: str,
        ip_address: Optional[str] = None,
    ) -> None:
        folder = self.folders.get_by_id(ctx.tenant.id, folder_id, include_trashed=True)
        if folder is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Carpeta no encontrada en este espacio.",
            )
        storage_keys = [p.storage_key for p in (folder.photos or [])]
        self.db.delete(folder)
        self.audit.log(
            action="FOLDER_PERMANENTLY_DELETED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="folder",
            entity_id=folder_id,
            ip_address=ip_address,
        )
        self.db.commit()
        for key in storage_keys:
            storage_backend.delete_file(key)
