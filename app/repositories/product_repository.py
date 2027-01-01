from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy import and_, case, exists, false, func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.core.pagination import (
    decode_ranked_keyset_cursor,
    decode_taken_keyset_cursor,
    encode_ranked_keyset_cursor,
    encode_taken_keyset_cursor,
    keyset_predicate,
)

from app.models.attribute import AttributeDefinition, ProductAttributeValue
from app.models.folder import Folder
from app.models.photo import Photo
from app.models.product import Product
from app.models.user import User


def _escape_like(term: str) -> str:
    """Escapa comodines SQL (%, _, \\) para evitar búsquedas maliciosas."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@dataclass
class ProductWithStats:
    product: Product
    total_folders_count: int
    available_folders_count: int
    loose_photos_count: int
    cover_photo_id: Optional[str]
    taken_by_names: list[str] = field(default_factory=list)


class ProductRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def get_by_id(
        self,
        tenant_id: str,
        product_id: str,
        include_trashed: bool = False,
    ) -> Optional[Product]:
        stmt = select(Product).where(
            Product.id == product_id,
            Product.tenant_id == tenant_id,
        )
        if not include_trashed:
            stmt = stmt.where(Product.deleted_at.is_(None))
        return self.db.scalar(stmt)

    def get_stats_for_product(
        self,
        tenant_id: str,
        product_id: str,
    ) -> tuple[int, int, int, Optional[str]]:
        total_stmt = select(func.count()).select_from(Folder).where(
            Folder.tenant_id == tenant_id,
            Folder.product_id == product_id,
            Folder.deleted_at.is_(None),
        )
        avail_stmt = select(func.count()).select_from(Folder).where(
            Folder.tenant_id == tenant_id,
            Folder.product_id == product_id,
            Folder.deleted_at.is_(None),
            Folder.is_taken.is_(False),
        )
        loose_stmt = select(func.count()).select_from(Photo).where(
            Photo.tenant_id == tenant_id,
            Photo.product_id == product_id,
            Photo.folder_id.is_(None),
            Photo.deleted_at.is_(None),
        )
        cover_stmt = (
            select(Photo.id)
            .outerjoin(Folder, Folder.id == Photo.folder_id)
            .where(
                Photo.tenant_id == tenant_id,
                Photo.product_id == product_id,
                Photo.deleted_at.is_(None),
                or_(Photo.folder_id.is_(None), Folder.deleted_at.is_(None)),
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
        product_id: str,
    ) -> Optional[Product]:
        stmt = (
            select(Product)
            .options(
                selectinload(Product.folders).selectinload(Folder.photos),
                selectinload(Product.all_photos),
            )
            .where(
                Product.id == product_id,
                Product.tenant_id == tenant_id,
            )
        )
        return self.db.scalar(stmt)

    def get_by_code_any_status(self, tenant_id: str, code: str) -> Optional[Product]:
        normalized_code = code.strip()
        stmt = select(Product).where(
            Product.tenant_id == tenant_id,
            Product.code == normalized_code,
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
    ) -> Product:
        cleaned_code = code.strip() if code and code.strip() else None
        cleaned_name = name.strip() if name and name.strip() else None
        product = Product(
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
        self.db.add(product)
        self.db.flush()
        return product

    def list_for_tenant(
        self,
        tenant_id: str,
        q: Optional[str] = None,
        status_filter: Optional[str] = None,
        has_available_folders: Optional[bool] = None,
        taken_by_user_id: Optional[str] = None,
        is_published: Optional[bool] = None,
        only_trashed: bool = False,
        attr_filters: Optional[list[tuple[Optional[AttributeDefinition], str, Any]]] = None,
        limit: int = 50,
        offset: int = 0,
        cursor: Optional[str] = None,
    ) -> tuple[list[ProductWithStats], int, bool, Optional[str]]:
        filters = [Product.tenant_id == tenant_id]

        if only_trashed:
            filters.append(Product.deleted_at.is_not(None))
        else:
            filters.append(Product.deleted_at.is_(None))

        if status_filter:
            filters.append(Product.status == status_filter)

        if q and q.strip():
            escaped = _escape_like(q.strip())
            pattern = f"%{escaped}%"
            folder_title_match = exists(
                select(1).where(
                    Folder.product_id == Product.id,
                    Folder.tenant_id == tenant_id,
                    Folder.deleted_at.is_(None),
                    Folder.title.ilike(pattern, escape="\\"),
                )
            )
            filters.append(
                or_(
                    Product.code.ilike(pattern, escape="\\"),
                    Product.name.ilike(pattern, escape="\\"),
                    Product.brand.ilike(pattern, escape="\\"),
                    Product.size.ilike(pattern, escape="\\"),
                    folder_title_match,
                )
            )

        if has_available_folders is not None:
            available_subq = exists(
                select(1).where(
                    Folder.product_id == Product.id,
                    Folder.tenant_id == tenant_id,
                    Folder.deleted_at.is_(None),
                    Folder.is_taken.is_(False),
                )
            )
            filters.append(available_subq if has_available_folders else ~available_subq)

        if taken_by_user_id or is_published is not None:
            folder_conds = [
                Folder.product_id == Product.id,
                Folder.tenant_id == tenant_id,
                Folder.deleted_at.is_(None),
                Folder.is_taken.is_(True),
            ]
            if taken_by_user_id:
                folder_conds.append(Folder.taken_by_user_id == taken_by_user_id)
            if is_published is not None:
                folder_conds.append(Folder.is_published.is_(is_published))
            filters.append(exists(select(1).where(*folder_conds)))

        if attr_filters:
            for defn, op_name, typed_value in attr_filters:
                if defn is None or typed_value is None:
                    filters.append(false())
                    continue

                pav_conds = [
                    ProductAttributeValue.tenant_id == tenant_id,
                    ProductAttributeValue.product_id == Product.id,
                    ProductAttributeValue.attribute_id == defn.id,
                ]
                if defn.data_type == "select":
                    pav_conds.append(ProductAttributeValue.option_id == typed_value)
                elif defn.data_type == "number":
                    col = ProductAttributeValue.value_number
                    if op_name == "eq":
                        pav_conds.append(col == typed_value)
                    elif op_name == "gte":
                        pav_conds.append(col >= typed_value)
                    elif op_name == "lte":
                        pav_conds.append(col <= typed_value)
                    elif op_name == "gt":
                        pav_conds.append(col > typed_value)
                    elif op_name == "lt":
                        pav_conds.append(col < typed_value)
                elif defn.data_type == "boolean":
                    pav_conds.append(ProductAttributeValue.value_bool.is_(bool(typed_value)))
                elif defn.data_type == "date":
                    col_d = ProductAttributeValue.value_date
                    if op_name == "eq":
                        pav_conds.append(col_d == typed_value)
                    elif op_name == "gte":
                        pav_conds.append(col_d >= typed_value)
                    elif op_name == "lte":
                        pav_conds.append(col_d <= typed_value)
                    elif op_name == "gt":
                        pav_conds.append(col_d > typed_value)
                    elif op_name == "lt":
                        pav_conds.append(col_d < typed_value)
                else:  # 'text'
                    pav_conds.append(ProductAttributeValue.value_text == str(typed_value))

                filters.append(exists(select(1).where(*pav_conds)))

        count_stmt = select(func.count()).select_from(Product).where(*filters)
        total = int(self.db.scalar(count_stmt) or 0)

        total_folders_sq = (
            select(func.count())
            .select_from(Folder)
            .where(
                Folder.product_id == Product.id,
                Folder.tenant_id == tenant_id,
                Folder.deleted_at.is_(None),
            )
            .correlate(Product)
            .scalar_subquery()
        )
        avail_folders_sq = (
            select(func.count())
            .select_from(Folder)
            .where(
                Folder.product_id == Product.id,
                Folder.tenant_id == tenant_id,
                Folder.deleted_at.is_(None),
                Folder.is_taken.is_(False),
            )
            .correlate(Product)
            .scalar_subquery()
        )
        loose_photos_sq = (
            select(func.count())
            .select_from(Photo)
            .where(
                Photo.product_id == Product.id,
                Photo.tenant_id == tenant_id,
                Photo.folder_id.is_(None),
                Photo.deleted_at.is_(None),
            )
            .correlate(Product)
            .scalar_subquery()
        )
        cover_photo_sq = (
            select(Photo.id)
            .outerjoin(Folder, Folder.id == Photo.folder_id)
            .where(
                Photo.product_id == Product.id,
                Photo.tenant_id == tenant_id,
                Photo.deleted_at.is_(None),
                or_(Photo.folder_id.is_(None), Folder.deleted_at.is_(None)),
            )
            .order_by(Photo.position.asc(), Photo.created_at.asc())
            .limit(1)
            .correlate(Product)
            .scalar_subquery()
        )

        has_any_taken_sq = exists(
            select(1).where(
                Folder.product_id == Product.id,
                Folder.tenant_id == tenant_id,
                Folder.deleted_at.is_(None),
                Folder.is_taken.is_(True),
            )
        )
        has_any_free_sq = exists(
            select(1).where(
                Folder.product_id == Product.id,
                Folder.tenant_id == tenant_id,
                Folder.deleted_at.is_(None),
                Folder.is_taken.is_(False),
            )
        )
        # Prioridad de listado:
        # 0 = ninguna carpeta apartada por nadie (arriba)
        # 1 = tiene carpetas apartadas y también disponibles (abajo)
        # 2 = todas sus carpetas están apartadas sin disponibles (al final en "Todos")
        taken_rank_expr = case(
            (and_(has_any_taken_sq, has_any_free_sq), 1),
            (has_any_taken_sq, 2),
            else_=0,
        )

        # Al filtrar por apartados de una persona, se ordena por la última vez
        # que esa persona apartó una carpeta del producto (más reciente arriba).
        latest_taken_at_sq = None
        if taken_by_user_id:
            latest_taken_at_sq = (
                select(func.max(Folder.taken_at))
                .where(
                    Folder.product_id == Product.id,
                    Folder.tenant_id == tenant_id,
                    Folder.deleted_at.is_(None),
                    Folder.is_taken.is_(True),
                    Folder.taken_by_user_id == taken_by_user_id,
                )
                .correlate(Product)
                .scalar_subquery()
            )

        page_filters = list(filters)
        if cursor:
            dialect = self.db.get_bind().dialect.name if self.db.get_bind() is not None else ""
            if taken_by_user_id:
                cursor_taken_at, cursor_created_at, cursor_id = decode_taken_keyset_cursor(cursor)
                ts_id_pred = keyset_predicate(
                    Product.created_at,
                    Product.id,
                    cursor_created_at,
                    cursor_id,
                    direction="desc",
                    naive_ts=(dialect == "sqlite"),
                )
                taken_ts = cursor_taken_at.replace(tzinfo=None) if dialect == "sqlite" else cursor_taken_at
                page_filters.append(
                    or_(
                        latest_taken_at_sq < taken_ts,
                        and_(latest_taken_at_sq == taken_ts, ts_id_pred),
                    )
                )
            else:
                cursor_rank, cursor_ts, cursor_id = decode_ranked_keyset_cursor(cursor)
                ts_id_pred = keyset_predicate(
                    Product.created_at,
                    Product.id,
                    cursor_ts,
                    cursor_id,
                    direction="desc",
                    naive_ts=(dialect == "sqlite"),
                )
                page_filters.append(
                    or_(
                        taken_rank_expr > cursor_rank,
                        and_(taken_rank_expr == cursor_rank, ts_id_pred),
                    )
                )

        stat_cols = [
            total_folders_sq.label("total_folders_count"),
            avail_folders_sq.label("available_folders_count"),
            loose_photos_sq.label("loose_photos_count"),
            cover_photo_sq.label("cover_photo_id"),
            taken_rank_expr.label("taken_rank"),
        ]
        latest_taken_at_idx: Optional[int] = None
        if latest_taken_at_sq is not None:
            stat_cols.append(latest_taken_at_sq.label("latest_taken_at"))
            # En la fila: índice 0 = Product, luego los 6 stat_cols -> índice 6
            latest_taken_at_idx = len(stat_cols)

        items_stmt = (
            select(
                Product,
                *stat_cols,
            )
            .where(*page_filters)
            .limit(limit + 1)
        )
        if latest_taken_at_sq is not None:
            items_stmt = items_stmt.order_by(
                latest_taken_at_sq.desc(), Product.created_at.desc(), Product.id.desc()
            )
        else:
            items_stmt = items_stmt.order_by(
                taken_rank_expr.asc(), Product.created_at.desc(), Product.id.desc()
            )
        if not cursor and offset > 0:
            items_stmt = items_stmt.offset(offset)

        raw_rows = list(self.db.execute(items_stmt).all())
        has_more = len(raw_rows) > limit
        rows = raw_rows[:limit]
        if has_more and rows:
            if latest_taken_at_idx is not None:
                next_cursor = encode_taken_keyset_cursor(
                    rows[-1][latest_taken_at_idx], rows[-1][0].created_at, rows[-1][0].id
                )
            else:
                next_cursor = encode_ranked_keyset_cursor(
                    int(rows[-1][5] or 0), rows[-1][0].created_at, rows[-1][0].id
                )
        else:
            next_cursor = None
        product_ids = [row[0].id for row in rows]
        taken_names_by_product: dict[str, list[str]] = {}
        if product_ids:
            taken_stmt = (
                select(Folder.product_id, User.full_name)
                .join(User, User.id == Folder.taken_by_user_id)
                .where(
                    Folder.tenant_id == tenant_id,
                    Folder.product_id.in_(product_ids),
                    Folder.deleted_at.is_(None),
                    Folder.is_taken.is_(True),
                    Folder.taken_by_user_id.is_not(None),
                )
                .order_by(Folder.taken_at.asc(), Folder.folder_number.asc())
            )
            for p_id, full_name in self.db.execute(taken_stmt).all():
                if not full_name:
                    continue
                names_list = taken_names_by_product.setdefault(p_id, [])
                if full_name not in names_list:
                    names_list.append(full_name)

        items = [
            ProductWithStats(
                product=row[0],
                total_folders_count=int(row[1] or 0),
                available_folders_count=int(row[2] or 0),
                loose_photos_count=int(row[3] or 0),
                cover_photo_id=row[4],
                taken_by_names=taken_names_by_product.get(row[0].id, []),
            )
            for row in rows
        ]
        return items, total, has_more, next_cursor
