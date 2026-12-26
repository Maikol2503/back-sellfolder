from typing import Optional

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session, joinedload

from app.models.garment import Garment
from app.models.photo import Photo
from app.models.photo_group import PhotoGroup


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
            .options(joinedload(Photo.group).joinedload(PhotoGroup.garment))
            .where(
                Photo.id == photo_id,
                Photo.tenant_id == tenant_id,
            )
        )
        if not include_trashed:
            stmt = stmt.where(Photo.deleted_at.is_(None))
        return self.db.scalar(stmt)

    def get_garment_for_photo(self, tenant_id: str, garment_id: str) -> Optional[Garment]:
        stmt = select(Garment).where(
            Garment.id == garment_id,
            Garment.tenant_id == tenant_id,
        )
        return self.db.scalar(stmt)

    def list_by_ids_in_garment(
        self,
        tenant_id: str,
        garment_id: str,
        photo_ids: list[str],
    ) -> list[Photo]:
        stmt = select(Photo).where(
            Photo.tenant_id == tenant_id,
            Photo.garment_id == garment_id,
            Photo.id.in_(photo_ids),
            Photo.deleted_at.is_(None),
        )
        return list(self.db.scalars(stmt).all())

    def list_active_for_group(self, tenant_id: str, group_id: str) -> list[Photo]:
        stmt = (
            select(Photo)
            .where(
                Photo.tenant_id == tenant_id,
                Photo.group_id == group_id,
                Photo.deleted_at.is_(None),
            )
            .order_by(Photo.position.asc(), Photo.created_at.asc())
        )
        return list(self.db.scalars(stmt).all())

    def list_loose_for_garment(
        self,
        tenant_id: str,
        garment_id: str,
        limit: int = 100,
        offset: int = 0,
    ) -> list[Photo]:
        stmt = (
            select(Photo)
            .where(
                Photo.tenant_id == tenant_id,
                Photo.garment_id == garment_id,
                Photo.group_id.is_(None),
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
        garment_id: Optional[str] = None,
        group_id: Optional[str] = None,
        loose_only: bool = False,
        only_trashed: bool = False,
        limit: int = 24,
        offset: int = 0,
    ) -> tuple[list[tuple[Photo, Optional[str], Optional[int], Optional[object]]], int]:
        filters = [Photo.tenant_id == tenant_id]
        if garment_id:
            filters.append(Photo.garment_id == garment_id)
        if loose_only:
            filters.append(Photo.group_id.is_(None))
        elif group_id:
            filters.append(Photo.group_id == group_id)

        if only_trashed:
            filters.append(
                or_(
                    Photo.deleted_at.is_not(None),
                    Garment.deleted_at.is_not(None),
                    PhotoGroup.deleted_at.is_not(None),
                )
            )
        else:
            filters.append(Photo.deleted_at.is_(None))
            filters.append(Garment.deleted_at.is_(None))
            filters.append(or_(Photo.group_id.is_(None), PhotoGroup.deleted_at.is_(None)))

        total_stmt = (
            select(func.count(Photo.id))
            .select_from(Photo)
            .join(Garment, Garment.id == Photo.garment_id)
            .outerjoin(PhotoGroup, PhotoGroup.id == Photo.group_id)
            .where(*filters)
        )
        total = int(self.db.scalar(total_stmt) or 0)

        effective_deleted = func.coalesce(
            Photo.deleted_at,
            PhotoGroup.deleted_at,
            Garment.deleted_at,
        )
        order_cols = (
            (effective_deleted.desc(), Photo.created_at.desc())
            if only_trashed
            else (Photo.position.asc(), Photo.created_at.desc())
        )
        items_stmt = (
            select(Photo, Garment.code, PhotoGroup.group_number, effective_deleted)
            .join(Garment, Garment.id == Photo.garment_id)
            .outerjoin(PhotoGroup, PhotoGroup.id == Photo.group_id)
            .where(*filters)
            .order_by(*order_cols)
            .limit(limit)
            .offset(offset)
        )
        rows = list(self.db.execute(items_stmt).all())
        return [(r[0], r[1], r[2], r[3]) for r in rows], total

    def count_any_for_garment(self, tenant_id: str, garment_id: str) -> int:
        stmt = select(func.count()).select_from(Photo).where(
            Photo.tenant_id == tenant_id,
            Photo.garment_id == garment_id,
        )
        return int(self.db.scalar(stmt) or 0)

    def count_any_for_group(self, tenant_id: str, group_id: str) -> int:
        stmt = select(func.count()).select_from(Photo).where(
            Photo.tenant_id == tenant_id,
            Photo.group_id == group_id,
        )
        return int(self.db.scalar(stmt) or 0)

    def soft_delete_active_for_garment(self, tenant_id: str, garment_id: str, now_dt: object) -> None:
        self.db.execute(
            update(Photo)
            .where(
                Photo.tenant_id == tenant_id,
                Photo.garment_id == garment_id,
                Photo.deleted_at.is_(None),
            )
            .values(deleted_at=now_dt)
        )

    def soft_delete_active_for_group(self, tenant_id: str, group_id: str, now_dt: object) -> None:
        self.db.execute(
            update(Photo)
            .where(
                Photo.tenant_id == tenant_id,
                Photo.group_id == group_id,
                Photo.deleted_at.is_(None),
            )
            .values(deleted_at=now_dt)
        )

    def count_active_for_group(self, tenant_id: str, group_id: str) -> int:
        stmt = select(func.count()).select_from(Photo).where(
            Photo.tenant_id == tenant_id,
            Photo.group_id == group_id,
            Photo.deleted_at.is_(None),
        )
        return int(self.db.scalar(stmt) or 0)

    def next_position_for_group(self, tenant_id: str, group_id: str) -> int:
        stmt = select(func.coalesce(func.max(Photo.position), 0)).where(
            Photo.tenant_id == tenant_id,
            Photo.group_id == group_id,
            Photo.deleted_at.is_(None),
        )
        return int(self.db.scalar(stmt) or 0) + 1

    def next_position_for_loose(self, tenant_id: str, garment_id: str) -> int:
        stmt = select(func.coalesce(func.max(Photo.position), 0)).where(
            Photo.tenant_id == tenant_id,
            Photo.garment_id == garment_id,
            Photo.group_id.is_(None),
            Photo.deleted_at.is_(None),
        )
        return int(self.db.scalar(stmt) or 0) + 1

    def create(
        self,
        tenant_id: str,
        garment_id: str,
        group_id: Optional[str],
        uploaded_by_user_id: str,
        storage_key: str,
        original_filename: str,
        mime_type: str,
        file_size_bytes: int,
        width: int,
        height: int,
        position: int,
        sha256_hash: str,
    ) -> Photo:
        photo = Photo(
            tenant_id=tenant_id,
            garment_id=garment_id,
            group_id=group_id,
            uploaded_by_user_id=uploaded_by_user_id,
            storage_key=storage_key,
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
