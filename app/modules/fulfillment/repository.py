from typing import Optional

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.core.pagination import (
    compute_next_cursor,
    decode_keyset_cursor,
    keyset_predicate,
)
from app.modules.sales.models import Sale, SaleItem
from app.modules.fulfillment.models import Shipment


class ShipmentRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    @staticmethod
    def _base_options():
        return (
            joinedload(Shipment.sale).selectinload(Sale.attachments),
            joinedload(Shipment.sale).selectinload(Sale.items),
            joinedload(Shipment.carrier),
            joinedload(Shipment.assigned_packer),
            joinedload(Shipment.packed_by),
            joinedload(Shipment.shipped_by),
        )

    def get_by_id(
        self,
        tenant_id: str,
        shipment_id: str,
    ) -> Optional[Shipment]:
        stmt = (
            select(Shipment)
            .where(
                Shipment.id == shipment_id,
                Shipment.tenant_id == tenant_id,
            )
            .options(*self._base_options())
            .execution_options(populate_existing=True)
        )
        return self.db.scalar(stmt)

    def get_by_sale_id(
        self,
        tenant_id: str,
        sale_id: str,
    ) -> Optional[Shipment]:
        stmt = (
            select(Shipment)
            .where(
                Shipment.sale_id == sale_id,
                Shipment.tenant_id == tenant_id,
            )
            .options(*self._base_options())
            .execution_options(populate_existing=True)
        )
        return self.db.scalar(stmt)

    def counts_by_status(self, tenant_id: str) -> dict[str, int]:
        stmt = (
            select(Shipment.status, func.count(Shipment.id))
            .join(Sale, Shipment.sale_id == Sale.id)
            .where(
                Shipment.tenant_id == tenant_id,
                Sale.deleted_at.is_(None),
            )
            .group_by(Shipment.status)
        )
        counts = {
            "awaiting_label": 0,
            "pending_pack": 0,
            "packed": 0,
            "shipped": 0,
            "delivered": 0,
            "completed": 0,
            "returning": 0,
            "returned": 0,
            "not_collected": 0,
            "lost": 0,
            "issue": 0,
            "cancelled": 0,
        }
        for st, cnt in self.db.execute(stmt).all():
            counts[str(st)] = int(cnt)
        return counts

    def list_queue(
        self,
        *,
        tenant_id: str,
        status_filter: Optional[str] = None,
        carrier_id: Optional[str] = None,
        assigned_packer_user_id: Optional[str] = None,
        q: Optional[str] = None,
        include_cancelled: bool = False,
        limit: int = 50,
        offset: int = 0,
        cursor: Optional[str] = None,
    ) -> tuple[list[Shipment], int, bool, Optional[str]]:
        conds = [
            Shipment.tenant_id == tenant_id,
            Sale.deleted_at.is_(None),
        ]
        if status_filter:
            conds.append(Shipment.status == status_filter)
        elif not include_cancelled:
            conds.append(Shipment.status.notin_(("cancelled", "awaiting_label")))
        if carrier_id:
            conds.append(Shipment.carrier_id == carrier_id)
        if assigned_packer_user_id:
            conds.append(Shipment.assigned_packer_user_id == assigned_packer_user_id)
        if q:
            like_q = f"%{q.strip()}%"
            conds.append(
                or_(
                    Sale.sale_code.ilike(like_q),
                    Sale.product_code_snapshot.ilike(like_q),
                    Sale.product_title_snapshot.ilike(like_q),
                    Sale.marketplace_name_snapshot.ilike(like_q),
                    Shipment.tracking_number.ilike(like_q),
                    Shipment.packer_notes.ilike(like_q),
                    Sale.items.any(
                        or_(
                            SaleItem.product_code_snapshot.ilike(like_q),
                            SaleItem.product_title_snapshot.ilike(like_q),
                        )
                    ),
                )
            )

        page_conds = list(conds)
        if cursor:
            cursor_ts, cursor_id = decode_keyset_cursor(cursor)
            dialect = self.db.get_bind().dialect.name if self.db.get_bind() is not None else ""
            page_conds.append(
                keyset_predicate(
                    Shipment.created_at,
                    Shipment.id,
                    cursor_ts,
                    cursor_id,
                    direction="desc",
                    naive_ts=(dialect == "sqlite"),
                )
            )

        # Más recientes primero (DESC)
        stmt = (
            select(Shipment)
            .join(Sale, Shipment.sale_id == Sale.id)
            .where(*page_conds)
            .options(*self._base_options())
            .order_by(Shipment.created_at.desc(), Shipment.id.desc())
            .limit(limit + 1)
        )
        if not cursor and offset > 0:
            stmt = stmt.offset(offset)
        raw_rows = list(self.db.scalars(stmt).unique().all())
        rows, has_more, next_cursor = compute_next_cursor(
            raw_rows,
            limit,
            ts_getter=lambda r: r.created_at,
            id_getter=lambda r: r.id,
        )

        # Ahorra una consulta COUNT(*) extra a TiDB cuando todos los resultados caben en la primera página
        if not cursor and offset == 0 and not has_more:
            total = len(rows)
        else:
            total = int(
                self.db.scalar(
                    select(func.count(Shipment.id))
                    .join(Sale, Shipment.sale_id == Sale.id)
                    .where(*conds)
                )
                or 0
            )
        return rows, total, has_more, next_cursor
