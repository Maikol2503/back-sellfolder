from dataclasses import dataclass, field
from decimal import Decimal
from typing import Optional

from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.models.garment import Garment
from app.models.photo import Photo
from app.models.photo_group import PhotoGroup
from app.models.user import User


def _escape_like(term: str) -> str:
    """Escapa comodines SQL (%, _, \\) para evitar búsquedas maliciosas."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@dataclass
class GarmentWithStats:
    garment: Garment
    total_groups_count: int
    available_groups_count: int
    loose_photos_count: int
    cover_photo_id: Optional[str]
    taken_by_names: list[str] = field(default_factory=list)


class GarmentRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def get_by_id(
        self,
        tenant_id: str,
        garment_id: str,
        include_trashed: bool = False,
    ) -> Optional[Garment]:
        stmt = select(Garment).where(
            Garment.id == garment_id,
            Garment.tenant_id == tenant_id,
        )
        if not include_trashed:
            stmt = stmt.where(Garment.deleted_at.is_(None))
        return self.db.scalar(stmt)

    def get_stats_for_garment(
        self,
        tenant_id: str,
        garment_id: str,
    ) -> tuple[int, int, int, Optional[str]]:
        total_stmt = select(func.count()).select_from(PhotoGroup).where(
            PhotoGroup.tenant_id == tenant_id,
            PhotoGroup.garment_id == garment_id,
            PhotoGroup.deleted_at.is_(None),
        )
        avail_stmt = select(func.count()).select_from(PhotoGroup).where(
            PhotoGroup.tenant_id == tenant_id,
            PhotoGroup.garment_id == garment_id,
            PhotoGroup.deleted_at.is_(None),
            PhotoGroup.is_taken.is_(False),
        )
        loose_stmt = select(func.count()).select_from(Photo).where(
            Photo.tenant_id == tenant_id,
            Photo.garment_id == garment_id,
            Photo.group_id.is_(None),
            Photo.deleted_at.is_(None),
        )
        cover_stmt = (
            select(Photo.id)
            .outerjoin(PhotoGroup, PhotoGroup.id == Photo.group_id)
            .where(
                Photo.tenant_id == tenant_id,
                Photo.garment_id == garment_id,
                Photo.deleted_at.is_(None),
                or_(Photo.group_id.is_(None), PhotoGroup.deleted_at.is_(None)),
            )
            .order_by(Photo.position.asc(), Photo.created_at.asc())
            .limit(1)
        )
        total = int(self.db.scalar(total_stmt) or 0)
        avail = int(self.db.scalar(avail_stmt) or 0)
        loose = int(self.db.scalar(loose_stmt) or 0)
        cover_id = self.db.scalar(cover_stmt)
        return total, avail, loose, cover_id

    def get_with_all_files_for_delete(
        self,
        tenant_id: str,
        garment_id: str,
    ) -> Optional[Garment]:
        stmt = (
            select(Garment)
            .options(
                selectinload(Garment.photo_groups).selectinload(PhotoGroup.photos),
                selectinload(Garment.all_photos),
            )
            .where(
                Garment.id == garment_id,
                Garment.tenant_id == tenant_id,
            )
        )
        return self.db.scalar(stmt)

    def get_by_code_any_status(self, tenant_id: str, code: str) -> Optional[Garment]:
        normalized_code = code.strip()
        stmt = select(Garment).where(
            Garment.tenant_id == tenant_id,
            Garment.code == normalized_code,
        )
        return self.db.scalar(stmt)

    def create(
        self,
        tenant_id: str,
        created_by_user_id: str,
        code: Optional[str],
        name: Optional[str] = None,
        description: Optional[str] = None,
        size: Optional[str] = None,
        brand: Optional[str] = None,
        base_price: Optional[Decimal] = None,
        notes: Optional[str] = None,
    ) -> Garment:
        cleaned_code = code.strip() if code and code.strip() else None
        cleaned_name = name.strip() if name and name.strip() else None
        garment = Garment(
            tenant_id=tenant_id,
            created_by_user_id=created_by_user_id,
            code=cleaned_code,
            name=cleaned_name,
            description=description.strip() if description else None,
            size=size.strip() if size else None,
            brand=brand.strip() if brand else None,
            base_price=base_price,
            notes=notes.strip() if notes else None,
            status="available",
        )
        self.db.add(garment)
        self.db.flush()
        return garment

    def list_for_tenant(
        self,
        tenant_id: str,
        q: Optional[str] = None,
        status_filter: Optional[str] = None,
        has_available_groups: Optional[bool] = None,
        taken_by_user_id: Optional[str] = None,
        is_published: Optional[bool] = None,
        only_trashed: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[GarmentWithStats], int]:
        filters = [Garment.tenant_id == tenant_id]

        if only_trashed:
            filters.append(Garment.deleted_at.is_not(None))
        else:
            filters.append(Garment.deleted_at.is_(None))

        if status_filter:
            filters.append(Garment.status == status_filter)

        if q and q.strip():
            escaped = _escape_like(q.strip())
            pattern = f"%{escaped}%"
            group_title_match = exists(
                select(1).where(
                    PhotoGroup.garment_id == Garment.id,
                    PhotoGroup.tenant_id == tenant_id,
                    PhotoGroup.deleted_at.is_(None),
                    PhotoGroup.title.ilike(pattern, escape="\\"),
                )
            )
            filters.append(
                or_(
                    Garment.code.ilike(pattern, escape="\\"),
                    Garment.name.ilike(pattern, escape="\\"),
                    Garment.brand.ilike(pattern, escape="\\"),
                    Garment.size.ilike(pattern, escape="\\"),
                    group_title_match,
                )
            )

        if has_available_groups is not None:
            available_subq = exists(
                select(1).where(
                    PhotoGroup.garment_id == Garment.id,
                    PhotoGroup.tenant_id == tenant_id,
                    PhotoGroup.deleted_at.is_(None),
                    PhotoGroup.is_taken.is_(False),
                )
            )
            filters.append(available_subq if has_available_groups else ~available_subq)

        if taken_by_user_id or is_published is not None:
            group_conds = [
                PhotoGroup.garment_id == Garment.id,
                PhotoGroup.tenant_id == tenant_id,
                PhotoGroup.deleted_at.is_(None),
                PhotoGroup.is_taken.is_(True),
            ]
            if taken_by_user_id:
                group_conds.append(PhotoGroup.taken_by_user_id == taken_by_user_id)
            if is_published is not None:
                group_conds.append(PhotoGroup.is_published.is_(is_published))
            filters.append(exists(select(1).where(*group_conds)))

        count_stmt = select(func.count()).select_from(Garment).where(*filters)
        total = int(self.db.scalar(count_stmt) or 0)

        total_groups_sq = (
            select(func.count())
            .select_from(PhotoGroup)
            .where(
                PhotoGroup.garment_id == Garment.id,
                PhotoGroup.tenant_id == tenant_id,
                PhotoGroup.deleted_at.is_(None),
            )
            .correlate(Garment)
            .scalar_subquery()
        )
        avail_groups_sq = (
            select(func.count())
            .select_from(PhotoGroup)
            .where(
                PhotoGroup.garment_id == Garment.id,
                PhotoGroup.tenant_id == tenant_id,
                PhotoGroup.deleted_at.is_(None),
                PhotoGroup.is_taken.is_(False),
            )
            .correlate(Garment)
            .scalar_subquery()
        )
        loose_photos_sq = (
            select(func.count())
            .select_from(Photo)
            .where(
                Photo.garment_id == Garment.id,
                Photo.tenant_id == tenant_id,
                Photo.group_id.is_(None),
                Photo.deleted_at.is_(None),
            )
            .correlate(Garment)
            .scalar_subquery()
        )
        cover_photo_sq = (
            select(Photo.id)
            .outerjoin(PhotoGroup, PhotoGroup.id == Photo.group_id)
            .where(
                Photo.garment_id == Garment.id,
                Photo.tenant_id == tenant_id,
                Photo.deleted_at.is_(None),
                or_(Photo.group_id.is_(None), PhotoGroup.deleted_at.is_(None)),
            )
            .order_by(Photo.position.asc(), Photo.created_at.asc())
            .limit(1)
            .correlate(Garment)
            .scalar_subquery()
        )

        items_stmt = (
            select(
                Garment,
                total_groups_sq.label("total_groups_count"),
                avail_groups_sq.label("available_groups_count"),
                loose_photos_sq.label("loose_photos_count"),
                cover_photo_sq.label("cover_photo_id"),
            )
            .where(*filters)
            .order_by(Garment.created_at.desc())
            .limit(limit)
            .offset(offset)
        )

        rows = self.db.execute(items_stmt).all()
        garment_ids = [row[0].id for row in rows]
        taken_names_by_garment: dict[str, list[str]] = {}
        if garment_ids:
            taken_stmt = (
                select(PhotoGroup.garment_id, User.full_name)
                .join(User, User.id == PhotoGroup.taken_by_user_id)
                .where(
                    PhotoGroup.tenant_id == tenant_id,
                    PhotoGroup.garment_id.in_(garment_ids),
                    PhotoGroup.deleted_at.is_(None),
                    PhotoGroup.is_taken.is_(True),
                    PhotoGroup.taken_by_user_id.is_not(None),
                )
                .order_by(PhotoGroup.taken_at.asc(), PhotoGroup.group_number.asc())
            )
            for g_id, full_name in self.db.execute(taken_stmt).all():
                if not full_name:
                    continue
                names_list = taken_names_by_garment.setdefault(g_id, [])
                if full_name not in names_list:
                    names_list.append(full_name)

        items = [
            GarmentWithStats(
                garment=row[0],
                total_groups_count=int(row[1] or 0),
                available_groups_count=int(row[2] or 0),
                loose_photos_count=int(row[3] or 0),
                cover_photo_id=row[4],
                taken_by_names=taken_names_by_garment.get(row[0].id, []),
            )
            for row in rows
        ]
        return items, total
