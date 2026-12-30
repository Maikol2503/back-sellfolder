from typing import Optional

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session, joinedload

from app.models.folder import Folder
from app.models.photo import Photo
from app.models.product import Product


class PhotoRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def get_by_id(
        self,
        tenant_id: str,
        photo_id: str,
        include_trashed: bool = False,
    ) -> Optional[Photo]:
        stmt = (
            select(Photo)
            .options(joinedload(Photo.folder).joinedload(Folder.product))
            .where(
                Photo.id == photo_id,
                Photo.tenant_id == tenant_id,
            )
        )
        if not include_trashed:
            stmt = stmt.where(Photo.deleted_at.is_(None))
        return self.db.scalar(stmt)

    def get_light_for_url(
        self,
        tenant_id: str,
        photo_id: str,
    ) -> Optional[tuple[str, str, Optional[str], str, int, Optional[int], Optional[str], Optional[str]]]:
        """Consulta ligera solo con los campos mínimos necesarios para firmar una URL R2."""
        stmt = (
            select(
                Photo.id,
                Photo.storage_key,
                Photo.thumb_storage_key,
                Photo.mime_type,
                Photo.position,
                Folder.folder_number,
                Product.code,
                Product.name,
            )
            .join(Product, Product.id == Photo.product_id)
            .outerjoin(Folder, Folder.id == Photo.folder_id)
            .where(
                Photo.id == photo_id,
                Photo.tenant_id == tenant_id,
            )
        )
        row = self.db.execute(stmt).first()
        if row is None:
            return None
        return (row[0], row[1], row[2], row[3], row[4], row[5], row[6], row[7])

    def get_product_for_photo(self, tenant_id: str, product_id: str) -> Optional[Product]:
        stmt = select(Product).where(
            Product.id == product_id,
            Product.tenant_id == tenant_id,
        )
        return self.db.scalar(stmt)

    def list_by_ids_in_product(
        self,
        tenant_id: str,
        product_id: str,
        photo_ids: list[str],
    ) -> list[Photo]:
        stmt = select(Photo).where(
            Photo.tenant_id == tenant_id,
            Photo.product_id == product_id,
            Photo.id.in_(photo_ids),
            Photo.deleted_at.is_(None),
        )
        return list(self.db.scalars(stmt).all())

    def list_active_for_folder(self, tenant_id: str, folder_id: str) -> list[Photo]:
        stmt = (
            select(Photo)
            .where(
                Photo.tenant_id == tenant_id,
                Photo.folder_id == folder_id,
                Photo.deleted_at.is_(None),
            )
            .order_by(Photo.position.asc(), Photo.created_at.asc())
        )
        return list(self.db.scalars(stmt).all())

    def list_loose_for_product(
        self,
        tenant_id: str,
        product_id: str,
        limit: int = 100,
        offset: int = 0,
    ) -> list[Photo]:
        stmt = (
            select(Photo)
            .where(
                Photo.tenant_id == tenant_id,
                Photo.product_id == product_id,
                Photo.folder_id.is_(None),
                Photo.deleted_at.is_(None),
            )
            .order_by(Photo.position.asc(), Photo.created_at.asc())
            .limit(limit)
            .offset(offset)
        )
        return list(self.db.scalars(stmt).all())

    def list_paginated(
        self,
        tenant_id: str,
        product_id: Optional[str] = None,
        folder_id: Optional[str] = None,
        loose_only: bool = False,
        only_trashed: bool = False,
        limit: int = 24,
        offset: int = 0,
    ) -> tuple[list[tuple[Photo, Optional[str], Optional[int], Optional[object]]], int]:
        filters = [Photo.tenant_id == tenant_id]
        if product_id:
            filters.append(Photo.product_id == product_id)
        if loose_only:
            filters.append(Photo.folder_id.is_(None))
        elif folder_id:
            filters.append(Photo.folder_id == folder_id)

        if only_trashed:
            filters.append(
                or_(
                    Photo.deleted_at.is_not(None),
                    Product.deleted_at.is_not(None),
                    Folder.deleted_at.is_not(None),
                )
            )
        else:
            filters.append(Photo.deleted_at.is_(None))
            filters.append(Product.deleted_at.is_(None))
            filters.append(or_(Photo.folder_id.is_(None), Folder.deleted_at.is_(None)))

        total_stmt = (
            select(func.count(Photo.id))
            .select_from(Photo)
            .join(Product, Product.id == Photo.product_id)
            .outerjoin(Folder, Folder.id == Photo.folder_id)
            .where(*filters)
        )
        total = int(self.db.scalar(total_stmt) or 0)

        effective_deleted = func.coalesce(
            Photo.deleted_at,
            Folder.deleted_at,
            Product.deleted_at,
        )
        order_cols = (
            (effective_deleted.desc(), Photo.created_at.desc())
            if only_trashed
            else (Photo.position.asc(), Photo.created_at.desc())
        )
        items_stmt = (
            select(Photo, Product.code, Folder.folder_number, effective_deleted)
            .join(Product, Product.id == Photo.product_id)
            .outerjoin(Folder, Folder.id == Photo.folder_id)
            .where(*filters)
            .order_by(*order_cols)
            .limit(limit)
            .offset(offset)
        )
        rows = list(self.db.execute(items_stmt).all())
        return [(r[0], r[1], r[2], r[3]) for r in rows], total

    def count_any_for_product(self, tenant_id: str, product_id: str) -> int:
        stmt = select(func.count()).select_from(Photo).where(
            Photo.tenant_id == tenant_id,
            Photo.product_id == product_id,
        )
        return int(self.db.scalar(stmt) or 0)

    def count_any_for_folder(self, tenant_id: str, folder_id: str) -> int:
        stmt = select(func.count()).select_from(Photo).where(
            Photo.tenant_id == tenant_id,
            Photo.folder_id == folder_id,
        )
        return int(self.db.scalar(stmt) or 0)

    def soft_delete_active_for_product(self, tenant_id: str, product_id: str, now_dt: object) -> None:
        self.db.execute(
            update(Photo)
            .where(
                Photo.tenant_id == tenant_id,
                Photo.product_id == product_id,
                Photo.deleted_at.is_(None),
            )
            .values(deleted_at=now_dt)
        )

    def soft_delete_active_for_folder(self, tenant_id: str, folder_id: str, now_dt: object) -> None:
        self.db.execute(
            update(Photo)
            .where(
                Photo.tenant_id == tenant_id,
                Photo.folder_id == folder_id,
                Photo.deleted_at.is_(None),
            )
            .values(deleted_at=now_dt)
        )

    def count_active_for_folder(self, tenant_id: str, folder_id: str) -> int:
        stmt = select(func.count()).select_from(Photo).where(
            Photo.tenant_id == tenant_id,
            Photo.folder_id == folder_id,
            Photo.deleted_at.is_(None),
        )
        return int(self.db.scalar(stmt) or 0)

    def next_position_for_folder(self, tenant_id: str, folder_id: str) -> int:
        stmt = select(func.coalesce(func.max(Photo.position), 0)).where(
            Photo.tenant_id == tenant_id,
            Photo.folder_id == folder_id,
            Photo.deleted_at.is_(None),
        )
        return int(self.db.scalar(stmt) or 0) + 1

    def next_position_for_loose(self, tenant_id: str, product_id: str) -> int:
        stmt = select(func.coalesce(func.max(Photo.position), 0)).where(
            Photo.tenant_id == tenant_id,
            Photo.product_id == product_id,
            Photo.folder_id.is_(None),
            Photo.deleted_at.is_(None),
        )
        return int(self.db.scalar(stmt) or 0) + 1

    def create(
        self,
        tenant_id: str,
        product_id: str,
        folder_id: Optional[str],
        uploaded_by_user_id: str,
        storage_key: str,
        original_filename: str,
        mime_type: str,
        file_size_bytes: int,
        width: int,
        height: int,
        position: int,
        sha256_hash: str,
        thumb_storage_key: Optional[str] = None,
    ) -> Photo:
        photo = Photo(
            tenant_id=tenant_id,
            product_id=product_id,
            folder_id=folder_id,
            uploaded_by_user_id=uploaded_by_user_id,
            storage_key=storage_key,
            thumb_storage_key=thumb_storage_key,
            original_filename=original_filename,
            mime_type=mime_type,
            file_size_bytes=file_size_bytes,
            width=width,
            height=height,
            position=position,
            sha256_hash=sha256_hash,
        )
        self.db.add(photo)
        self.db.flush()
        return photo

    def create_many(self, photos: list[Photo]) -> list[Photo]:
        if not photos:
            return []
        self.db.add_all(photos)
        self.db.flush()
        return photos
