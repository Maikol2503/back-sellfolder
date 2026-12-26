from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, joinedload, selectinload

from app.models.photo_group import PhotoGroup


class PhotoGroupRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def get_by_id(
        self,
        tenant_id: str,
        group_id: str,
        include_trashed: bool = False,
    ) -> Optional[PhotoGroup]:
        stmt = (
            select(PhotoGroup)
            .options(
                joinedload(PhotoGroup.garment),
                joinedload(PhotoGroup.taken_by_user),
                selectinload(PhotoGroup.photos),
            )
            .where(
                PhotoGroup.id == group_id,
                PhotoGroup.tenant_id == tenant_id,
            )
        )
        if not include_trashed:
            stmt = stmt.where(PhotoGroup.deleted_at.is_(None))
        return self.db.scalar(stmt)

    def list_for_garment(
        self,
        tenant_id: str,
        garment_id: str,
        is_taken: Optional[bool] = None,
        only_trashed: bool = False,
        include_trashed: bool = False,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[PhotoGroup], int]:
        filters = [
            PhotoGroup.tenant_id == tenant_id,
            PhotoGroup.garment_id == garment_id,
        ]
        if only_trashed:
            filters.append(PhotoGroup.deleted_at.is_not(None))
        elif not include_trashed:
            filters.append(PhotoGroup.deleted_at.is_(None))

        if is_taken is not None:
            filters.append(PhotoGroup.is_taken.is_(is_taken))

        total_stmt = select(func.count()).select_from(PhotoGroup).where(*filters)
        total = int(self.db.scalar(total_stmt) or 0)

        items_stmt = (
            select(PhotoGroup)
            .options(
                joinedload(PhotoGroup.taken_by_user),
                selectinload(PhotoGroup.photos),
            )
            .where(*filters)
            .order_by(PhotoGroup.group_number.asc())
            .limit(limit)
            .offset(offset)
        )
        items = list(self.db.scalars(items_stmt).all())
        return items, total

    def next_group_number(self, tenant_id: str, garment_id: str) -> int:
        stmt = select(func.coalesce(func.max(PhotoGroup.group_number), 0)).where(
            PhotoGroup.tenant_id == tenant_id,
            PhotoGroup.garment_id == garment_id,
        )
        current_max = int(self.db.scalar(stmt) or 0)
        return current_max + 1

    def create(
        self,
        tenant_id: str,
        garment_id: str,
        created_by_user_id: str,
        group_number: int,
        title: str,
        description: str,
        price: Decimal,
        label: Optional[str] = None,
    ) -> PhotoGroup:
        group = PhotoGroup(
            tenant_id=tenant_id,
            garment_id=garment_id,
            created_by_user_id=created_by_user_id,
            group_number=group_number,
            label=label.strip() if label else None,
            title=title.strip(),
            description=description.strip(),
            price=price,
        )
        self.db.add(group)
        self.db.flush()
        return group

    def atomic_take(
        self,
        tenant_id: str,
        group_id: str,
        user_id: str,
        note: Optional[str],
        now: datetime,
    ) -> bool:
        """Actualización atómica SQL: impide que dos personas cojan el mismo grupo simultáneamente."""
        stmt = (
            update(PhotoGroup)
            .where(
                PhotoGroup.id == group_id,
                PhotoGroup.tenant_id == tenant_id,
                PhotoGroup.deleted_at.is_(None),
                PhotoGroup.is_taken.is_(False),
            )
            .values(
                is_taken=True,
                taken_by_user_id=user_id,
                taken_at=now,
                taken_note=note.strip() if note else None,
                times_taken=PhotoGroup.times_taken + 1,
                is_published=False,
                published_at=None,
                updated_at=now,
            )
            .execution_options(synchronize_session="fetch")
        )
        result = self.db.execute(stmt)
        return bool(result.rowcount and result.rowcount == 1)
