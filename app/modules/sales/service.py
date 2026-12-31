from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Optional
import uuid

from fastapi import BackgroundTasks, HTTPException, UploadFile, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import AuthContext
from app.core.config import settings
from app.core.events import (
    ProductMarkedSold,
    SaleRegistered,
    event_bus,
    resolve_task_queue,
    run_delete_storage_keys_job,
)
from app.core.image_security import (
    ImageOptimizationOptions,
    sanitize_and_strip_exif,
    sanitize_display_filename,
)
from app.models.photo import Photo
from app.models.product import Product
from app.modules.sales.models import Sale, SaleAttachment
from app.modules.fulfillment.models import Shipment
from app.modules.fulfillment.sse import fulfillment_stream_broker
from app.modules.audit.repository import AuditRepository
from app.modules.sales.masters_repository import TenantMarketplaceRepository
from app.repositories.folder_repository import FolderRepository
from app.modules.sales.repository import SaleRepository
from app.repositories.tenant_repository import TenantRepository
from app.repositories.tenant_settings_repository import TenantSettingsRepository
from app.modules.sales.schemas import (
    SaleAttachmentKind,
    SaleAttachmentRead,
    SaleAttachmentSignedUrlResponse,
    SaleCreate,
    SaleDetailRead,
    SaleListResponse,
    SaleSkuLookupResponse,
    SaleSummaryRead,
    SaleUpdate,
)
from app.core.events import resolve_task_queue, run_delete_storage_keys_job
from app.services.retention_service import is_sale_photo_expired
from app.shared.storage import backend as storage_service
from app.modules.notifications.service import (
    NotificationDispatchBatch,
    NotificationService,
)
from app.shared.storage.backend import (
    build_tenant_sale_attachment_key,
    verify_key_belongs_to_tenant,
)

READ_CHUNK_SIZE = 256 * 1024
PRESIGNED_URL_TTL_SECONDS = 360
_PDF_MAGIC = b"%PDF-"
_VALID_SHIPMENT_STATUSES = frozenset(
    {
        "awaiting_label",
        "pending_pack",
        "packed",
        "shipped",
        "delivered",
        "completed",
        "returning",
        "returned",
        "not_collected",
        "lost",
        "issue",
        "cancelled",
    }
)
_POST_SHIPPING_STATUSES = frozenset(
    {
        "shipped",
        "delivered",
        "completed",
        "returning",
        "returned",
        "not_collected",
        "lost",
    }
)


class SaleService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.sales = SaleRepository(db)
        self.marketplaces = TenantMarketplaceRepository(db)
        self.folders = FolderRepository(db)
        self.tenants = TenantRepository(db)
        self.audit = AuditRepository(db)

    def _resolve_cover_photo_map(
        self,
        tenant_id: str,
        rows: list[Sale],
    ) -> dict[str, Optional[str]]:
        """Obtiene la foto de portada (photo_id) en lote para ventas activas (< 90 días)."""
        now = datetime.now(timezone.utc)
        eligible_rows = [
            r
            for r in rows
            if r.product_id is not None and not is_sale_photo_expired(r.sold_at, now=now)
        ]
        product_ids = {r.product_id for r in eligible_rows if r.product_id is not None}
        if not product_ids:
            return {}

        stmt = (
            select(Photo.id, Photo.product_id, Photo.folder_id)
            .where(
                Photo.tenant_id == tenant_id,
                Photo.product_id.in_(product_ids),
            )
            .order_by(
                Photo.deleted_at.is_not(None).asc(),
                Photo.position.asc(),
                Photo.created_at.asc(),
            )
        )
        folder_cover: dict[str, str] = {}
        product_cover: dict[str, str] = {}
        for photo_id, pid, fid in self.db.execute(stmt).all():
            if fid and fid not in folder_cover:
                folder_cover[fid] = photo_id
            if pid not in product_cover:
                product_cover[pid] = photo_id

        result: dict[str, Optional[str]] = {}
        for r in eligible_rows:
            if r.product_id is None:
                continue
            if r.folder_id and r.folder_id in folder_cover:
                result[r.id] = folder_cover[r.folder_id]
            else:
                result[r.id] = product_cover.get(r.product_id)
        return result

    @staticmethod
    def _to_summary(row: Sale, cover_photo_id: Optional[str] = None) -> SaleSummaryRead:
        attachments = [
            SaleAttachmentRead.model_validate(a) for a in (row.attachments or [])
        ]
        return SaleSummaryRead(
            id=row.id,
            tenant_id=row.tenant_id,
            sale_code=row.sale_code,
            is_external_product=row.is_external_product,
            product_id=row.product_id,
            folder_id=row.folder_id,
            product_code_snapshot=row.product_code_snapshot,
            product_title_snapshot=row.product_title_snapshot,
            marketplace_id=row.marketplace_id,
            marketplace_name_snapshot=row.marketplace_name_snapshot,
            seller_user_id=row.seller_user_id,
            seller_name_snapshot=row.seller_name_snapshot,
            sale_price=row.sale_price,
            currency=row.currency,
            sold_at=row.sold_at,
            shipping_label_url=row.shipping_label_url,
            notes=row.notes,
            status=row.status,
            is_exported_excel=bool(row.is_exported_excel),
            created_by_user_id=row.created_by_user_id,
            deleted_at=row.deleted_at,
            shipment_id=row.shipment.id if row.shipment is not None else None,
            shipment_status=row.shipment.status if row.shipment is not None else None,
            product_cover_photo_id=cover_photo_id,
            attachments_count=len(attachments),
            attachments=attachments,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    @staticmethod
    def _to_detail(row: Sale, cover_photo_id: Optional[str] = None) -> SaleDetailRead:
        summary = SaleService._to_summary(row, cover_photo_id=cover_photo_id)
        return SaleDetailRead(**summary.model_dump())

    def _lock_product_for_sale(self, tenant_id: str, product_id: str) -> Optional[Product]:
        stmt = select(Product).where(
            Product.id == product_id,
            Product.tenant_id == tenant_id,
            Product.deleted_at.is_(None),
        )
        dialect = self.db.get_bind().dialect.name if self.db.get_bind() is not None else ""
        if dialect != "sqlite":
            stmt = stmt.with_for_update()
        return self.db.scalar(stmt)

    def _lock_product_by_sku(self, tenant_id: str, sku: str) -> Optional[Product]:
        cleaned = sku.strip()
        if not cleaned:
            return None
        stmt = select(Product).where(
            Product.tenant_id == tenant_id,
            Product.code == cleaned,
            Product.deleted_at.is_(None),
        )
        dialect = self.db.get_bind().dialect.name if self.db.get_bind() is not None else ""
        if dialect != "sqlite":
            stmt = stmt.with_for_update()
        return self.db.scalar(stmt)

    def _generate_sale_code(self, sold_at: datetime) -> str:
        stamp = sold_at.strftime("%Y%m%d")
        suffix = uuid.uuid4().hex[:6].upper()
        return f"VTA-{stamp}-{suffix}"

    def _resolve_marketplace(
        self,
        tenant_id: str,
        marketplace_id: Optional[str],
        marketplace_name: Optional[str],
    ) -> tuple[Optional[str], str]:
        if marketplace_id:
            mp = self.marketplaces.get_by_id(tenant_id, marketplace_id)
            if mp is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Marketplace no encontrado en este espacio.",
                )
            return mp.id, mp.name
        if marketplace_name:
            return None, marketplace_name
        # Por defecto: Vinted (enlazado al maestro de la tienda si existe)
        default_mp = self.marketplaces.get_by_code(tenant_id, "vinted")
        if default_mp is not None and default_mp.is_active:
            return default_mp.id, default_mp.name
        return None, "Vinted"

    def _resolve_seller(
        self,
        ctx: AuthContext,
        seller_user_id: Optional[str],
        seller_name: Optional[str] = None,
    ) -> tuple[Optional[str], str]:
        if seller_user_id:
            if seller_user_id == ctx.user.id:
                return ctx.user.id, seller_name or ctx.user.full_name
            membership = self.tenants.get_active_membership(
                tenant_id=ctx.tenant.id,
                user_id=seller_user_id,
            )
            if membership is None or membership.user is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="El vendedor indicado no es un miembro activo de este espacio.",
                )
            return membership.user.id, seller_name or membership.user.full_name
        if seller_name:
            return ctx.user.id, seller_name
        return ctx.user.id, ctx.user.full_name

    def lookup_sku(self, ctx: AuthContext, sku: str) -> SaleSkuLookupResponse:
        cleaned = sku.strip()
        if not cleaned:
            return SaleSkuLookupResponse(found=False, sku="")
        product = self.db.scalar(
            select(Product).where(
                Product.tenant_id == ctx.tenant.id,
                Product.code == cleaned,
                Product.deleted_at.is_(None),
            )
        )
        if product is None:
            return SaleSkuLookupResponse(found=False, sku=cleaned)

        cover_id = self.db.scalar(
            select(Photo.id)
            .where(
                Photo.tenant_id == ctx.tenant.id,
                Photo.product_id == product.id,
                Photo.deleted_at.is_(None),
            )
            .order_by(Photo.position.asc(), Photo.created_at.asc())
            .limit(1)
        )
        has_active_sale = (
            self.sales.get_active_by_product_id(ctx.tenant.id, product.id) is not None
        )
        return SaleSkuLookupResponse(
            found=True,
            sku=cleaned,
            product_id=product.id,
            product_code=product.code,
            product_title=product.name,
            product_status=product.status,
            base_price=product.base_price,
            cover_photo_id=cover_id,
            has_active_sale=has_active_sale,
        )

    def list_sales(
        self,
        ctx: AuthContext,
        *,
        q: Optional[str] = None,
        status_filter: Optional[str] = None,
        shipment_status: Optional[str] = None,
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
    ) -> SaleListResponse:
        parsed_shipment_statuses: Optional[list[str]] = None
        if shipment_status:
            parts = [p.strip() for p in shipment_status.split(",") if p.strip()]
            invalid = [p for p in parts if p not in _VALID_SHIPMENT_STATUSES]
            if invalid:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=f"Estado de envío no válido: {', '.join(invalid)}.",
                )
            if parts:
                parsed_shipment_statuses = parts

        rows, total, has_more, next_cursor = self.sales.list_for_tenant(
            tenant_id=ctx.tenant.id,
            q=q,
            status_filter=status_filter,
            shipment_statuses=parsed_shipment_statuses,
            marketplace_id=marketplace_id,
            seller_user_id=seller_user_id,
            is_external_product=is_external_product,
            is_exported_excel=is_exported_excel,
            date_from=date_from,
            date_to=date_to,
            include_deleted=include_deleted,
            limit=limit,
            offset=offset,
            cursor=cursor,
        )
        cover_map = self._resolve_cover_photo_map(ctx.tenant.id, rows)
        return SaleListResponse(
            items=[self._to_summary(r, cover_photo_id=cover_map.get(r.id)) for r in rows],
            total=total,
            limit=limit,
            offset=0 if cursor else offset,
            has_more=has_more,
            next_cursor=next_cursor,
        )

    def get_sale(self, ctx: AuthContext, sale_id: str) -> SaleDetailRead:
        sale = self.sales.get_by_id(ctx.tenant.id, sale_id)
        if sale is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Venta no encontrada en este espacio.",
            )
        cover_map = self._resolve_cover_photo_map(ctx.tenant.id, [sale])
        return self._to_detail(sale, cover_photo_id=cover_map.get(sale.id))

    def create_sale(
        self,
        ctx: AuthContext,
        payload: SaleCreate,
        ip_address: Optional[str] = None,
        background_tasks: Optional[BackgroundTasks] = None,
    ) -> SaleDetailRead:
        sold_at = payload.sold_at or datetime.now(timezone.utc)
        effective_sale_code = payload.sale_code or self._generate_sale_code(sold_at)

        marketplace_id, marketplace_name_snapshot = self._resolve_marketplace(
            ctx.tenant.id,
            payload.marketplace_id,
            payload.marketplace_name,
        )
        seller_user_id, seller_name_snapshot = self._resolve_seller(
            ctx,
            payload.seller_user_id,
            payload.seller_name,
        )

        # Validar unicidad de (tenant_id, marketplace_id, sale_code)
        if (
            self.sales.get_by_code_and_marketplace(
                ctx.tenant.id,
                effective_sale_code,
                marketplace_id,
            )
            is not None
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Ya existe una venta con el código '{effective_sale_code}' para este canal.",
            )

        linked_product: Optional[Product] = None
        linked_folder_id: Optional[str] = None
        requested_sku = payload.sku or payload.product_code_snapshot
        product_code_snapshot = requested_sku
        product_title_snapshot = payload.product_title_snapshot
        product_transitioned_to_sold = False

        if payload.is_external_product is True:
            is_external = True
        elif payload.product_id:
            linked_product = self._lock_product_for_sale(ctx.tenant.id, payload.product_id)
            if linked_product is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Producto no encontrado en este espacio.",
                )
            is_external = False
        elif requested_sku:
            # Auto-enlace opcional por SKU: si coincide con un producto del catálogo, se vincula;
            # si no existe en catálogo, se guarda limpiamente como venta externa.
            linked_product = self._lock_product_by_sku(ctx.tenant.id, requested_sku)
            is_external = linked_product is None
        elif payload.is_external_product is False:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Debes indicar el producto o SKU del catálogo, o registrar la venta sin producto.",
            )
        else:
            is_external = True

        if linked_product is not None:
            existing_active = self.sales.get_active_by_product_id(
                ctx.tenant.id,
                linked_product.id,
            )
            if existing_active is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        f"Este producto ya tiene una venta activa registrada "
                        f"({existing_active.sale_code})."
                    ),
                )
            if payload.folder_id:
                folder = self.folders.get_by_id(ctx.tenant.id, payload.folder_id)
                if folder is None or folder.product_id != linked_product.id:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail="Carpeta no encontrada para este producto.",
                    )
                linked_folder_id = folder.id
                if not product_title_snapshot and folder.title:
                    product_title_snapshot = folder.title[:200]

            if not product_code_snapshot:
                product_code_snapshot = linked_product.code
            if not product_title_snapshot:
                product_title_snapshot = linked_product.name

        effective_sale_price = (
            payload.sale_price
            if payload.sale_price is not None
            else (
                linked_product.base_price
                if (linked_product is not None and linked_product.base_price is not None)
                else Decimal("0.00")
            )
        )

        sale = Sale(
            tenant_id=ctx.tenant.id,
            sale_code=effective_sale_code,
            is_external_product=is_external,
            product_id=linked_product.id if linked_product is not None else None,
            folder_id=linked_folder_id,
            product_code_snapshot=product_code_snapshot,
            product_title_snapshot=product_title_snapshot,
            marketplace_id=marketplace_id,
            marketplace_name_snapshot=marketplace_name_snapshot,
            seller_user_id=seller_user_id,
            seller_name_snapshot=seller_name_snapshot,
            sale_price=effective_sale_price,
            currency=payload.currency,
            sold_at=sold_at,
            shipping_label_url=payload.shipping_label_url,
            notes=payload.notes,
            status="confirmed",
            created_by_user_id=ctx.user.id,
        )

        marked_sold_batch: Optional[NotificationDispatchBatch] = None
        try:
            self.db.add(sale)
            self.db.flush()

            # Crear fila 1:1 en shipments: solo entra a la cola activa ('pending_pack')
            # si ya tiene URL de etiqueta; si no, queda en 'awaiting_label' hasta que
            # se añada la URL o se suba la foto/PDF de la etiqueta.
            initial_shipment_status = "pending_pack" if sale.shipping_label_url else "awaiting_label"
            shipment = Shipment(
                tenant_id=ctx.tenant.id,
                sale_id=sale.id,
                status=initial_shipment_status,
            )
            self.db.add(shipment)
            self.db.flush()

            if linked_product is not None and linked_product.status != "sold":
                linked_product.status = "sold"
                product_transitioned_to_sold = True
                marked_sold_batch = NotificationService(self.db).prepare_product_holder_notifications(
                    tenant_id=ctx.tenant.id,
                    product=linked_product,
                    actor_user_id=ctx.user.id,
                    actor_name=ctx.user.full_name,
                    event_type="PRODUCT_SOLD",
                    sale_id=sale.id,
                )

            self.audit.log(
                action="SALE_CREATED",
                tenant_id=ctx.tenant.id,
                user_id=ctx.user.id,
                entity_type="sale",
                entity_id=sale.id,
                details={
                    "sale_code": sale.sale_code,
                    "is_external_product": sale.is_external_product,
                    "product_id": sale.product_id,
                    "marketplace": sale.marketplace_name_snapshot,
                    "sale_price": str(sale.sale_price),
                    "currency": sale.currency,
                },
                ip_address=ip_address,
            )
            self.db.commit()
        except IntegrityError:
            self.db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Ya existe una venta con el código '{payload.sale_code}' para este canal.",
            )

        if marked_sold_batch is not None:
            marked_sold_batch.enqueue(db=self.db, background_tasks=background_tasks)

        if initial_shipment_status == "pending_pack":
            fulfillment_stream_broker.notify(
                ctx.tenant.id,
                "sale_created",
                sale_id=sale.id,
                shipment_id=shipment.id,
            )

        event_bus.publish(
            SaleRegistered(
                tenant_id=ctx.tenant.id,
                actor_user_id=ctx.user.id,
                sale_id=sale.id,
                sale_code=sale.sale_code,
                product_id=sale.product_id,
                folder_id=sale.folder_id,
                is_external_product=sale.is_external_product,
                seller_user_id=sale.seller_user_id,
                actor_name=ctx.user.full_name,
            ),
            background_tasks=background_tasks,
        )
        if product_transitioned_to_sold and linked_product is not None:
            event_bus.publish(
                ProductMarkedSold(
                    tenant_id=ctx.tenant.id,
                    actor_user_id=ctx.user.id,
                    product_id=linked_product.id,
                    product_code=linked_product.code,
                    product_name=linked_product.name,
                    actor_name=ctx.user.full_name,
                ),
                background_tasks=background_tasks,
            )

        refreshed = self.sales.get_by_id(ctx.tenant.id, sale.id)
        assert refreshed is not None
        cover_map = self._resolve_cover_photo_map(ctx.tenant.id, [refreshed])
        return self._to_detail(refreshed, cover_photo_id=cover_map.get(refreshed.id))

    def update_sale(
        self,
        ctx: AuthContext,
        sale_id: str,
        payload: SaleUpdate,
        ip_address: Optional[str] = None,
    ) -> SaleDetailRead:
        sale = self.sales.get_by_id(ctx.tenant.id, sale_id)
        if sale is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Venta no encontrada en este espacio.",
            )

        fields_set = payload.model_fields_set
        next_marketplace_id = sale.marketplace_id
        next_marketplace_name = sale.marketplace_name_snapshot

        if "marketplace_id" in fields_set or "marketplace_name" in fields_set:
            next_marketplace_id, next_marketplace_name = self._resolve_marketplace(
                ctx.tenant.id,
                payload.marketplace_id if "marketplace_id" in fields_set else sale.marketplace_id,
                payload.marketplace_name if "marketplace_name" in fields_set else sale.marketplace_name_snapshot,
            )

        next_sale_code = (
            payload.sale_code
            if ("sale_code" in fields_set and payload.sale_code is not None)
            else sale.sale_code
        )
        if next_sale_code != sale.sale_code or next_marketplace_id != sale.marketplace_id:
            existing = self.sales.get_by_code_and_marketplace(
                ctx.tenant.id,
                next_sale_code,
                next_marketplace_id,
                exclude_sale_id=sale.id,
            )
            if existing is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Ya existe una venta con el código '{next_sale_code}' para este canal.",
                )

        if (
            "status" in fields_set
            and payload.status == "confirmed"
            and sale.status == "cancelled"
            and sale.product_id is not None
        ):
            conflict_active = self.sales.get_active_by_product_id(
                ctx.tenant.id,
                sale.product_id,
                exclude_sale_id=sale.id,
            )
            if conflict_active is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        f"No puedes reactivar esta venta porque el producto ya tiene otra venta activa "
                        f"({conflict_active.sale_code})."
                    ),
                )

        sale.sale_code = next_sale_code
        sale.marketplace_id = next_marketplace_id
        sale.marketplace_name_snapshot = next_marketplace_name

        if "seller_user_id" in fields_set and payload.seller_user_id is not None:
            sid, sname = self._resolve_seller(ctx, payload.seller_user_id)
            sale.seller_user_id = sid
            sale.seller_name_snapshot = sname
        if "product_code_snapshot" in fields_set:
            sale.product_code_snapshot = payload.product_code_snapshot
        if "product_title_snapshot" in fields_set:
            sale.product_title_snapshot = payload.product_title_snapshot
        if "sale_price" in fields_set and payload.sale_price is not None:
            sale.sale_price = payload.sale_price
        if "currency" in fields_set and payload.currency is not None:
            sale.currency = payload.currency
        if "sold_at" in fields_set and payload.sold_at is not None:
            sale.sold_at = payload.sold_at
        activated_fulfillment = False
        if "shipping_label_url" in fields_set:
            sale.shipping_label_url = payload.shipping_label_url
            if (
                sale.shipping_label_url
                and sale.shipment is not None
                and sale.shipment.status == "awaiting_label"
                and sale.status == "confirmed"
            ):
                sale.shipment.status = "pending_pack"
                activated_fulfillment = True
        if "notes" in fields_set:
            sale.notes = payload.notes
        if "is_exported_excel" in fields_set and payload.is_exported_excel is not None:
            sale.is_exported_excel = payload.is_exported_excel
        cancelled_fulfillment = False
        shipment_status_changed = False
        prev_shipment_status = sale.shipment.status if sale.shipment is not None else None
        if (
            "shipment_status" in fields_set
            and payload.shipment_status is not None
            and sale.shipment is not None
            and payload.shipment_status != sale.shipment.status
        ):
            now = datetime.now(timezone.utc)
            next_sh_status = payload.shipment_status
            sale.shipment.status = next_sh_status
            shipment_status_changed = True
            if next_sh_status == "packed":
                if sale.shipment.packed_at is None:
                    sale.shipment.packed_by_user_id = ctx.user.id
                    sale.shipment.packed_at = now
            elif next_sh_status in _POST_SHIPPING_STATUSES:
                if sale.shipment.packed_at is None:
                    sale.shipment.packed_by_user_id = ctx.user.id
                    sale.shipment.packed_at = now
                if sale.shipment.shipped_at is None:
                    sale.shipment.shipped_by_user_id = ctx.user.id
                    sale.shipment.shipped_at = now
            elif next_sh_status == "pending_pack":
                sale.shipment.packed_by_user_id = None
                sale.shipment.packed_at = None
                sale.shipment.shipped_by_user_id = None
                sale.shipment.shipped_at = None

            if next_sh_status == "cancelled" and sale.status != "cancelled":
                sale.status = "cancelled"
                cancelled_fulfillment = True
            elif (
                next_sh_status in ("returned", "not_collected")
                and payload.restore_product_available is True
            ):
                self._restore_product_available(
                    ctx=ctx,
                    sale=sale,
                    reason=f"sale_{next_sh_status}",
                    ip_address=ip_address,
                )

        if "status" in fields_set and payload.status is not None:
            previous_sale_status = sale.status
            sale.status = payload.status
            if sale.shipment is not None:
                if (
                    payload.status == "cancelled"
                    and sale.shipment.status not in _POST_SHIPPING_STATUSES
                ):
                    sale.shipment.status = "cancelled"
                    cancelled_fulfillment = True
                elif payload.status == "confirmed" and sale.shipment.status == "cancelled":
                    has_label = bool(sale.shipping_label_url) or any(
                        a.kind == "shipping_label" for a in (sale.attachments or [])
                    )
                    sale.shipment.status = "pending_pack" if has_label else "awaiting_label"
                    if has_label:
                        activated_fulfillment = True
            if previous_sale_status != "cancelled" and payload.status == "cancelled":
                if payload.restore_product_available is not False:
                    self._restore_product_available_if_unshipped(
                        ctx=ctx,
                        sale=sale,
                        ip_address=ip_address,
                    )
            elif previous_sale_status == "cancelled" and payload.status == "confirmed" and sale.product_id:
                linked_product = self._lock_product_for_sale(ctx.tenant.id, sale.product_id)
                if linked_product is not None and linked_product.status != "sold":
                    linked_product.status = "sold"

        try:
            self.audit.log(
                action="SALE_UPDATED",
                tenant_id=ctx.tenant.id,
                user_id=ctx.user.id,
                entity_type="sale",
                entity_id=sale.id,
                changes=(
                    [("shipment_status", prev_shipment_status, sale.shipment.status)]
                    if shipment_status_changed and sale.shipment is not None
                    else None
                ),
                details={
                    "sale_code": sale.sale_code,
                    "status": sale.status,
                    "shipment_status": sale.shipment.status if sale.shipment is not None else None,
                    "sale_price": str(sale.sale_price),
                },
                ip_address=ip_address,
            )
            self.db.commit()
        except IntegrityError:
            self.db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="El código de venta ya existe para este canal.",
            )

        if activated_fulfillment and sale.shipment is not None:
            fulfillment_stream_broker.notify(
                ctx.tenant.id,
                "label_added",
                sale_id=sale.id,
                shipment_id=sale.shipment.id,
            )
        elif cancelled_fulfillment and sale.shipment is not None:
            fulfillment_stream_broker.notify(
                ctx.tenant.id,
                "sale_cancelled",
                sale_id=sale.id,
                shipment_id=sale.shipment.id,
            )
        elif shipment_status_changed and sale.shipment is not None:
            fulfillment_stream_broker.notify(
                ctx.tenant.id,
                "shipment_updated",
                sale_id=sale.id,
                shipment_id=sale.shipment.id,
            )

        refreshed = self.sales.get_by_id(ctx.tenant.id, sale.id)
        assert refreshed is not None
        cover_map = self._resolve_cover_photo_map(ctx.tenant.id, [refreshed])
        return self._to_detail(refreshed, cover_photo_id=cover_map.get(refreshed.id))

    def toggle_excel_exported(
        self,
        ctx: AuthContext,
        sale_id: str,
        ip_address: Optional[str] = None,
    ) -> SaleDetailRead:
        sale = self.sales.get_by_id(ctx.tenant.id, sale_id)
        if sale is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Venta no encontrada en este espacio.",
            )
        previous = bool(sale.is_exported_excel)
        sale.is_exported_excel = not previous
        self.audit.log(
            action="SALE_EXCEL_TOGGLED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="sale",
            entity_id=sale.id,
            changes=[("is_exported_excel", previous, sale.is_exported_excel)],
            ip_address=ip_address,
        )
        self.db.commit()
        refreshed = self.sales.get_by_id(ctx.tenant.id, sale.id)
        assert refreshed is not None
        cover_map = self._resolve_cover_photo_map(ctx.tenant.id, [refreshed])
        return self._to_detail(refreshed, cover_photo_id=cover_map.get(refreshed.id))

    def delete_sale(
        self,
        ctx: AuthContext,
        sale_id: str,
        ip_address: Optional[str] = None,
        background_tasks: Optional[BackgroundTasks] = None,
    ) -> None:
        sale = self.sales.get_by_id(ctx.tenant.id, sale_id)
        if sale is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Venta no encontrada en este espacio.",
            )
        was_already_cancelled = sale.status == "cancelled"
        sale.deleted_at = datetime.now(timezone.utc)
        sale.status = "cancelled"
        if sale.shipment is not None and sale.shipment.status not in _POST_SHIPPING_STATUSES:
            sale.shipment.status = "cancelled"

        # Al borrar una venta, eliminar definitivamente sus propios adjuntos (nunca toca fotos del catálogo)
        attachment_keys: list[str] = []
        for att in list(sale.attachments or []):
            verify_key_belongs_to_tenant(att.storage_key, ctx.tenant.id)
            attachment_keys.append(att.storage_key)
            self.db.delete(att)

        if not was_already_cancelled:
            self._restore_product_available_if_unshipped(
                ctx=ctx,
                sale=sale,
                ip_address=ip_address,
            )
        self.audit.log(
            action="SALE_DELETED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="sale",
            entity_id=sale.id,
            details={"sale_code": sale.sale_code, "deleted_attachments": len(attachment_keys)},
            ip_address=ip_address,
        )
        shipment_id = sale.shipment.id if sale.shipment is not None else None
        self.db.commit()
        if attachment_keys:
            resolve_task_queue(background_tasks=background_tasks).enqueue(
                run_delete_storage_keys_job,
                tenant_id=ctx.tenant.id,
                storage_keys=attachment_keys,
                delete_fn=storage_service.storage_backend.delete_file,
            )
        fulfillment_stream_broker.notify(
            ctx.tenant.id,
            "sale_deleted",
            sale_id=sale.id,
            shipment_id=shipment_id,
        )

    def _restore_product_available(
        self,
        *,
        ctx: AuthContext,
        sale: Sale,
        reason: str,
        ip_address: Optional[str] = None,
    ) -> None:
        if not sale.product_id:
            return
        other_active = self.sales.get_active_by_product_id(
            ctx.tenant.id,
            sale.product_id,
            exclude_sale_id=sale.id,
        )
        if other_active is not None:
            return
        product = self._lock_product_for_sale(ctx.tenant.id, sale.product_id)
        if product is not None and product.status == "sold":
            product.status = "available"
            self.audit.log(
                action="PRODUCT_STATUS_CHANGED",
                tenant_id=ctx.tenant.id,
                user_id=ctx.user.id,
                entity_type="product",
                entity_id=product.id,
                changes=[("status", "sold", "available")],
                details={"reason": reason, "sale_id": sale.id},
                ip_address=ip_address,
            )

    def _restore_product_available_if_unshipped(
        self,
        *,
        ctx: AuthContext,
        sale: Sale,
        ip_address: Optional[str] = None,
    ) -> None:
        if not sale.product_id:
            return
        if sale.shipment is not None and sale.shipment.status in _POST_SHIPPING_STATUSES:
            return
        self._restore_product_available(
            ctx=ctx,
            sale=sale,
            reason="sale_cancelled_or_deleted",
            ip_address=ip_address,
        )

    # --- Private Sale Attachments (R2 / local disk) ---

    async def upload_attachment(
        self,
        ctx: AuthContext,
        sale_id: str,
        kind: SaleAttachmentKind,
        upload: UploadFile,
        ip_address: Optional[str] = None,
    ) -> SaleAttachmentRead:
        sale = self.sales.get_by_id(ctx.tenant.id, sale_id)
        if sale is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Venta no encontrada en este espacio.",
            )

        # Permisos: ventas (`sales:create` / `sales:manage`) para cualquier adjunto;
        # `fulfillment:pack` puede adjuntar evidencias de paquete (`package_evidence`).
        can_upload = ctx.has_scope("sales:create") or ctx.has_scope("sales:manage")
        if not can_upload and kind == "package_evidence" and ctx.has_scope("fulfillment:pack"):
            can_upload = True
        if not can_upload:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="No tienes permisos para subir este tipo de adjunto a la venta.",
            )

        max_bytes = settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024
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
                    detail=f"El archivo supera el límite máximo de {settings.MAX_UPLOAD_SIZE_MB} MB.",
                )
            chunks.append(chunk)

        if total == 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No se permiten archivos vacíos.",
            )

        raw_bytes = b"".join(chunks)
        original_name = sanitize_display_filename(upload.filename or "adjunto")
        is_pdf = raw_bytes[:5] == _PDF_MAGIC or (
            (upload.content_type or "").lower() == "application/pdf"
            and raw_bytes.lstrip()[:5] == _PDF_MAGIC
        )

        if is_pdf:
            final_bytes = raw_bytes
            final_ext = "pdf"
            final_mime = "application/pdf"
            if not original_name.lower().endswith(".pdf"):
                original_name = f"{original_name}.pdf"
        else:
            tenant_cfg = TenantSettingsRepository(self.db).get_by_tenant_id(ctx.tenant.id)
            opt_options = ImageOptimizationOptions(
                enabled=tenant_cfg.image_optimization_enabled if tenant_cfg else True,
                max_dimension_px=tenant_cfg.image_max_dimension_px if tenant_cfg else 1600,
                quality=tenant_cfg.image_quality if tenant_cfg else 88,
                output_format=tenant_cfg.image_output_format if tenant_cfg else "jpeg",
            )
            sanitized = sanitize_and_strip_exif(raw_bytes, options=opt_options)
            final_bytes = sanitized.content
            final_ext = sanitized.extension
            final_mime = sanitized.mime_type

        file_uuid = str(uuid.uuid4())
        storage_key = build_tenant_sale_attachment_key(
            tenant_id=ctx.tenant.id,
            sale_id=sale.id,
            file_uuid=file_uuid,
            extension=final_ext,
        )
        storage_service.storage_backend.save_bytes(
            storage_key,
            final_bytes,
            content_type=final_mime,
        )

        attachment = SaleAttachment(
            tenant_id=ctx.tenant.id,
            sale_id=sale.id,
            kind=kind,
            storage_key=storage_key,
            original_filename=original_name,
            mime_type=final_mime,
            size_bytes=len(final_bytes),
            uploaded_by_user_id=ctx.user.id,
        )
        activated_fulfillment = False
        try:
            self.db.add(attachment)
            self.db.flush()
            if (
                kind == "shipping_label"
                and sale.shipment is not None
                and sale.shipment.status == "awaiting_label"
                and sale.status == "confirmed"
            ):
                sale.shipment.status = "pending_pack"
                activated_fulfillment = True
            self.audit.log(
                action="SALE_ATTACHMENT_UPLOADED",
                tenant_id=ctx.tenant.id,
                user_id=ctx.user.id,
                entity_type="sale_attachment",
                entity_id=attachment.id,
                details={
                    "sale_id": sale.id,
                    "kind": kind,
                    "mime_type": final_mime,
                    "size_bytes": len(final_bytes),
                },
                ip_address=ip_address,
            )
            self.db.commit()
        except Exception:
            self.db.rollback()
            try:
                storage_service.storage_backend.delete_file(storage_key)
            except Exception:
                pass
            raise

        if activated_fulfillment and sale.shipment is not None:
            fulfillment_stream_broker.notify(
                ctx.tenant.id,
                "label_uploaded",
                sale_id=sale.id,
                shipment_id=sale.shipment.id,
            )

        self.db.refresh(attachment)
        return SaleAttachmentRead.model_validate(attachment)

    def get_attachment_signed_url(
        self,
        ctx: AuthContext,
        sale_id: str,
        attachment_id: str,
        download: bool = False,
    ) -> SaleAttachmentSignedUrlResponse:
        attachment = self.sales.get_attachment(ctx.tenant.id, sale_id, attachment_id)
        if attachment is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Adjunto de venta no encontrado en este espacio.",
            )

        try:
            verify_key_belongs_to_tenant(attachment.storage_key, ctx.tenant.id)
        except PermissionError as exc:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc

        safe_name = sanitize_display_filename(attachment.original_filename)
        disposition = f'attachment; filename="{safe_name}"' if download else f'inline; filename="{safe_name}"'

        signed_url = storage_service.storage_backend.generate_presigned_get_url(
            attachment.storage_key,
            expires_in_seconds=PRESIGNED_URL_TTL_SECONDS,
            response_content_type=attachment.mime_type,
            response_content_disposition=disposition,
        )
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=PRESIGNED_URL_TTL_SECONDS)
        if signed_url:
            return SaleAttachmentSignedUrlResponse(
                attachment_id=attachment.id,
                sale_id=attachment.sale_id,
                kind=attachment.kind,  # type: ignore[arg-type]
                delivery="presigned",
                url=signed_url,
                expires_in=PRESIGNED_URL_TTL_SECONDS,
                expires_at=expires_at,
                mime_type=attachment.mime_type,
                original_filename=safe_name,
            )

        proxy_url = f"/api/sales/{sale_id}/attachments/{attachment.id}/file"
        if download:
            proxy_url += "?download=true"
        return SaleAttachmentSignedUrlResponse(
            attachment_id=attachment.id,
            sale_id=attachment.sale_id,
            kind=attachment.kind,  # type: ignore[arg-type]
            delivery="proxy",
            url=proxy_url,
            expires_in=PRESIGNED_URL_TTL_SECONDS,
            expires_at=expires_at,
            mime_type=attachment.mime_type,
            original_filename=safe_name,
        )

    def get_attachment_file(
        self,
        ctx: AuthContext,
        sale_id: str,
        attachment_id: str,
    ) -> tuple[SaleAttachment, Optional[Path], Optional[bytes]]:
        attachment = self.sales.get_attachment(ctx.tenant.id, sale_id, attachment_id)
        if attachment is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Adjunto de venta no encontrado en este espacio.",
            )
        try:
            verify_key_belongs_to_tenant(attachment.storage_key, ctx.tenant.id)
        except PermissionError as exc:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc

        local_path = storage_service.storage_backend.resolve_local_path(attachment.storage_key)
        if local_path is not None:
            return attachment, local_path, None

        try:
            content = storage_service.storage_backend.read_bytes(attachment.storage_key)
        except FileNotFoundError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="El archivo adjunto no se encuentra disponible en el almacenamiento.",
            ) from exc
        return attachment, None, content

    def delete_attachment(
        self,
        ctx: AuthContext,
        sale_id: str,
        attachment_id: str,
        ip_address: Optional[str] = None,
        background_tasks: Optional[BackgroundTasks] = None,
    ) -> None:
        attachment = self.sales.get_attachment(ctx.tenant.id, sale_id, attachment_id)
        if attachment is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Adjunto de venta no encontrado en este espacio.",
            )

        storage_key = attachment.storage_key
        kind = attachment.kind
        self.db.delete(attachment)
        self.audit.log(
            action="SALE_ATTACHMENT_DELETED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="sale_attachment",
            entity_id=attachment_id,
            details={"sale_id": sale_id, "kind": kind},
            ip_address=ip_address,
        )
        self.db.commit()

        resolve_task_queue(background_tasks=background_tasks).enqueue(
            run_delete_storage_keys_job,
            tenant_id=ctx.tenant.id,
            storage_keys=[storage_key],
        )
