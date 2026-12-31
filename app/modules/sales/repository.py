from datetime import datetime
from typing import Optional

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.core.pagination import (
    compute_next_cursor,
    decode_keyset_cursor,
    keyset_predicate,
)
from app.modules.fulfillment.models import Shipment
from app.modules.sales.models import Sale, SaleAttachment, SaleItem


class SaleRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def get_by_id(
        self,
        tenant_id: str,
        sale_id: str,
        *,
        include_deleted: bool = False,
        with_attachments: bool = True,
    ) -> Optional[Sale]:
        stmt = select(Sale).where(
            Sale.id == sale_id,
            Sale.tenant_id == tenant_id,
        )
        if not include_deleted:
            stmt = stmt.where(Sale.deleted_at.is_(None))
        if with_attachments:
            stmt = stmt.options(
                selectinload(Sale.attachments),
                selectinload(Sale.items),
                selectinload(Sale.shipment),
            )
        else:
            stmt = stmt.options(
                selectinload(Sale.items),
                selectinload(Sale.shipment),
            )
        return self.db.scalar(stmt)

    def get_active_by_product_id(
        self,
        tenant_id: str,
        product_id: str,
        *,
        exclude_sale_id: Optional[str] = None,
    ) -> Optional[Sale]:
        stmt = (
            select(Sale)
            .outerjoin(Shipment, Shipment.sale_id == Sale.id)
            .where(
                Sale.tenant_id == tenant_id,
                or_(
                    Sale.product_id == product_id,
                    Sale.items.any(SaleItem.product_id == product_id),
                ),
                Sale.status != "cancelled",
                Sale.deleted_at.is_(None),
                or_(
                    Shipment.status.is_(None),
                    Shipment.status.notin_(("returned", "not_collected")),
                ),
            )
        )
        if exclude_sale_id is not None:
            stmt = stmt.where(Sale.id != exclude_sale_id)
        return self.db.scalar(stmt.limit(1))

    def get_by_code_and_marketplace(
        self,
        tenant_id: str,
        sale_code: str,
        marketplace_id: Optional[str],
        *,
        exclude_sale_id: Optional[str] = None,
    ) -> Optional[Sale]:
        stmt = select(Sale).where(
            Sale.tenant_id == tenant_id,
            Sale.sale_code == sale_code,
        )
        if marketplace_id is None:
            stmt = stmt.where(
                Sale.marketplace_id.is_(None),
                Sale.deleted_at.is_(None),
            )
        else:
            stmt = stmt.where(Sale.marketplace_id == marketplace_id)
        if exclude_sale_id is not None:
            stmt = stmt.where(Sale.id != exclude_sale_id)
        return self.db.scalar(stmt.limit(1))

    def list_for_tenant(
        self,
        *,
        tenant_id: str,
        q: Optional[str] = None,
        status_filter: Optional[str] = None,
        shipment_statuses: Optional[list[str]] = None,
        marketplace_id: Optional[str] = None,
        seller_user_id: Optional[str] = None,
        is_external_product: Optional[bool] = None,
        is_exported_excel: Optional[bool] = None,
        date_from: Optional[datetime] = None,
        date_to: Optional[datetime] = None,
        include_deleted: bool = False,
        limit: int = 50,
        offset: int = 0,
        cursor: Optional[str] = None,
    ) -> tuple[list[Sale], int, bool, Optional[str]]:
        conds = [Sale.tenant_id == tenant_id]
        if not include_deleted:
            conds.append(Sale.deleted_at.is_(None))
        if status_filter:
            conds.append(Sale.status == status_filter)
        if shipment_statuses:
            conds.append(Shipment.status.in_(shipment_statuses))
        if marketplace_id:
            conds.append(Sale.marketplace_id == marketplace_id)
        if seller_user_id:
            conds.append(Sale.seller_user_id == seller_user_id)
        if is_external_product is not None:
            conds.append(Sale.is_external_product.is_(is_external_product))
        if is_exported_excel is not None:
            conds.append(Sale.is_exported_excel.is_(is_exported_excel))
        if date_from is not None:
            conds.append(Sale.sold_at >= date_from)
        if date_to is not None:
            conds.append(Sale.sold_at <= date_to)
        if q:
            like_q = f"%{q.strip()}%"
            conds.append(
                or_(
                    Sale.sale_code.ilike(like_q),
                    Sale.product_code_snapshot.ilike(like_q),
                    Sale.product_title_snapshot.ilike(like_q),
                    Sale.marketplace_name_snapshot.ilike(like_q),
                    Sale.seller_name_snapshot.ilike(like_q),
                    Sale.items.any(
                        or_(
                            SaleItem.product_code_snapshot.ilike(like_q),
                            SaleItem.product_title_snapshot.ilike(like_q),
                        )
                    ),
                )
            )

        count_stmt = select(func.count(Sale.id))
        if shipment_statuses:
            count_stmt = count_stmt.join(Shipment, Shipment.sale_id == Sale.id)
        total = int(self.db.scalar(count_stmt.where(*conds)) or 0)
        page_conds = list(conds)
        if cursor:
            cursor_ts, cursor_id = decode_keyset_cursor(cursor)
            dialect = self.db.get_bind().dialect.name if self.db.get_bind() is not None else ""
            page_conds.append(
                keyset_predicate(
                    Sale.sold_at,
                    Sale.id,
                    cursor_ts,
                    cursor_id,
                    direction="desc",
                    naive_ts=(dialect == "sqlite"),
                )
            )

        stmt = select(Sale)
        if shipment_statuses:
            stmt = stmt.join(Shipment, Shipment.sale_id == Sale.id)
        stmt = (
            stmt.where(*page_conds)
            .options(
                selectinload(Sale.attachments),
                selectinload(Sale.items),
                selectinload(Sale.shipment),
            )
            .order_by(Sale.sold_at.desc(), Sale.id.desc())
            .limit(limit + 1)
        )
        if not cursor and offset > 0:
            stmt = stmt.offset(offset)
        raw_rows = list(self.db.scalars(stmt).all())
        rows, has_more, next_cursor = compute_next_cursor(
            raw_rows,
            limit,
            ts_getter=lambda r: r.sold_at,
            id_getter=lambda r: r.id,
        )
        return rows, total, has_more, next_cursor

    def get_attachment(
        self,
        tenant_id: str,
        sale_id: str,
        attachment_id: str,
    ) -> Optional[SaleAttachment]:
        stmt = select(SaleAttachment).where(
            SaleAttachment.id == attachment_id,
            SaleAttachment.sale_id == sale_id,
            SaleAttachment.tenant_id == tenant_id,
        )
        return self.db.scalar(stmt)
