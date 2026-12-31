from datetime import datetime, timezone
import ipaddress
import socket
from typing import Optional
from urllib.parse import urlparse

from fastapi import BackgroundTasks, HTTPException, status
import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext
from app.core.events import ShipmentPacked, ShipmentShipped, event_bus
from app.models.photo import Photo
from app.modules.fulfillment.models import Shipment
from app.modules.fulfillment.sse import fulfillment_stream_broker
from app.modules.audit.repository import AuditRepository
from app.modules.sales.masters_repository import TenantCarrierRepository
from app.modules.fulfillment.repository import ShipmentRepository
from app.repositories.tenant_repository import TenantRepository
from app.modules.sales.schemas import SaleAttachmentRead, SaleItemRead
from app.modules.fulfillment.schemas import (
    ShipmentListResponse,
    ShipmentQueueItemRead,
    ShipmentUpdate,
)
from app.modules.sales.masters_service import build_tracking_url
from app.modules.notifications.service import NotificationService
from app.services.retention_service import is_sale_photo_expired


class ShipmentService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.shipments = ShipmentRepository(db)
        self.carriers = TenantCarrierRepository(db)
        self.tenants = TenantRepository(db)
        self.audit = AuditRepository(db)

    def _resolve_cover_photo_maps(
        self,
        tenant_id: str,
        rows: list[Shipment],
    ) -> tuple[dict[str, Optional[str]], dict[str, Optional[str]]]:
        """Obtiene portadas (photo_id) por producto/carpeta en lote para envíos y sus líneas de lote (< 90 días)."""
        now = datetime.now(timezone.utc)
        eligible_rows = [
            r
            for r in rows
            if r.sale is not None and not is_sale_photo_expired(r.sale.sold_at, now=now)
        ]
        product_ids: set[str] = set()
        for r in eligible_rows:
            if r.sale is None:
                continue
            if r.sale.product_id is not None:
                product_ids.add(r.sale.product_id)
            for it in (r.sale.items or []):
                if it.product_id is not None:
                    product_ids.add(it.product_id)
        if not product_ids:
            return {}, {}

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

        shipment_result: dict[str, Optional[str]] = {}
        item_result: dict[str, Optional[str]] = {}
        for r in eligible_rows:
            if r.sale is None:
                continue
            for it in (r.sale.items or []):
                if it.product_id is None:
                    continue
                if it.folder_id and it.folder_id in folder_cover:
                    item_result[it.id] = folder_cover[it.folder_id]
                else:
                    item_result[it.id] = product_cover.get(it.product_id)

            if r.sale.product_id is not None:
                if r.sale.folder_id and r.sale.folder_id in folder_cover:
                    shipment_result[r.id] = folder_cover[r.sale.folder_id]
                else:
                    shipment_result[r.id] = product_cover.get(r.sale.product_id)
            else:
                for it in (r.sale.items or []):
                    if it.id in item_result and item_result[it.id]:
                        shipment_result[r.id] = item_result[it.id]
                        break
        return shipment_result, item_result

    @staticmethod
    def _to_queue_item(
        row: Shipment,
        cover_photo_id: Optional[str] = None,
        item_cover_map: Optional[dict[str, Optional[str]]] = None,
    ) -> ShipmentQueueItemRead:
        sale = row.sale
        assert sale is not None
        carrier_name = row.carrier.name if row.carrier is not None else None
        tracking_url = build_tracking_url(
            row.carrier.tracking_url_template if row.carrier is not None else None,
            row.tracking_number,
        )
        attachments = [
            SaleAttachmentRead.model_validate(a) for a in (sale.attachments or [])
        ]
        icm = item_cover_map or {}
        items_read = [
            SaleItemRead(
                id=it.id,
                sale_id=it.sale_id,
                product_id=it.product_id,
                folder_id=it.folder_id,
                product_code_snapshot=it.product_code_snapshot,
                product_title_snapshot=it.product_title_snapshot,
                unit_price=it.unit_price,
                position=it.position,
                cover_photo_id=icm.get(it.id),
            )
            for it in (sale.items or [])
        ]
        return ShipmentQueueItemRead(
            id=row.id,
            tenant_id=row.tenant_id,
            sale_id=row.sale_id,
            status=row.status,  # type: ignore[arg-type]
            carrier_id=row.carrier_id,
            carrier_name=carrier_name,
            tracking_number=row.tracking_number,
            tracking_url=tracking_url,
            packer_notes=row.packer_notes,
            assigned_packer_user_id=row.assigned_packer_user_id,
            assigned_packer_name=row.assigned_packer.full_name if row.assigned_packer else None,
            packed_by_user_id=row.packed_by_user_id,
            packed_by_name=row.packed_by.full_name if row.packed_by else None,
            packed_at=row.packed_at,
            shipped_by_user_id=row.shipped_by_user_id,
            shipped_by_name=row.shipped_by.full_name if row.shipped_by else None,
            shipped_at=row.shipped_at,
            label_printed_at=row.label_printed_at,
            created_at=row.created_at,
            updated_at=row.updated_at,
            sale_code=sale.sale_code,
            is_external_product=sale.is_external_product,
            product_id=sale.product_id,
            folder_id=sale.folder_id,
            product_code_snapshot=sale.product_code_snapshot,
            product_title_snapshot=sale.product_title_snapshot,
            marketplace_name_snapshot=sale.marketplace_name_snapshot,
            seller_name_snapshot=sale.seller_name_snapshot,
            sale_price=sale.sale_price,
            currency=sale.currency,
            sold_at=sale.sold_at,
            shipping_label_url=sale.shipping_label_url,
            sale_notes=sale.notes,
            product_cover_photo_id=cover_photo_id,
            is_bundle=len(items_read) > 1,
            items=items_read,
            attachments=attachments,
        )

    def list_shipments(
        self,
        ctx: AuthContext,
        *,
        status_filter: Optional[str] = None,
        carrier_id: Optional[str] = None,
        assigned_packer_user_id: Optional[str] = None,
        q: Optional[str] = None,
        include_cancelled: bool = False,
        limit: int = 50,
        offset: int = 0,
        cursor: Optional[str] = None,
    ) -> ShipmentListResponse:
        rows, total, has_more, next_cursor = self.shipments.list_queue(
            tenant_id=ctx.tenant.id,
            status_filter=status_filter,
            carrier_id=carrier_id,
            assigned_packer_user_id=assigned_packer_user_id,
            q=q,
            include_cancelled=include_cancelled,
            limit=limit,
            offset=offset,
            cursor=cursor,
        )
        cover_map, item_cover_map = self._resolve_cover_photo_maps(ctx.tenant.id, rows)
        counts = self.shipments.counts_by_status(ctx.tenant.id)
        return ShipmentListResponse(
            items=[
                self._to_queue_item(
                    r,
                    cover_photo_id=cover_map.get(r.id),
                    item_cover_map=item_cover_map,
                )
                for r in rows
            ],
            total=total,
            counts_by_status=counts,
            limit=limit,
            offset=0 if cursor else offset,
            has_more=has_more,
            next_cursor=next_cursor,
        )

    def get_shipment(self, ctx: AuthContext, shipment_id: str) -> ShipmentQueueItemRead:
        row = self.shipments.get_by_id(ctx.tenant.id, shipment_id)
        if row is None or row.sale is None or row.sale.deleted_at is not None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Envío no encontrado en este espacio.",
            )
        cover_map, item_cover_map = self._resolve_cover_photo_maps(ctx.tenant.id, [row])
        return self._to_queue_item(
            row,
            cover_photo_id=cover_map.get(row.id),
            item_cover_map=item_cover_map,
        )

    def update_shipment(
        self,
        ctx: AuthContext,
        shipment_id: str,
        payload: ShipmentUpdate,
        ip_address: Optional[str] = None,
        background_tasks: Optional[BackgroundTasks] = None,
    ) -> ShipmentQueueItemRead:
        row = self.shipments.get_by_id(ctx.tenant.id, shipment_id)
        if row is None or row.sale is None or row.sale.deleted_at is not None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Envío no encontrado en este espacio.",
            )

        fields_set = payload.model_fields_set
        previous_status = row.status
        now = datetime.now(timezone.utc)

        if "carrier_id" in fields_set:
            if payload.carrier_id is None or payload.carrier_id == "":
                row.carrier_id = None
            else:
                carrier = self.carriers.get_by_id(ctx.tenant.id, payload.carrier_id)
                if carrier is None:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail="Transportista no encontrado en este espacio.",
                    )
                row.carrier_id = carrier.id

        if "assigned_packer_user_id" in fields_set:
            if payload.assigned_packer_user_id is None or payload.assigned_packer_user_id == "":
                row.assigned_packer_user_id = None
            else:
                member = self.tenants.get_active_membership(
                    ctx.tenant.id,
                    payload.assigned_packer_user_id,
                )
                if member is None:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail="El empaquetador asignado no pertenece a este espacio.",
                    )
                row.assigned_packer_user_id = payload.assigned_packer_user_id

        if "tracking_number" in fields_set:
            row.tracking_number = payload.tracking_number
        if "packer_notes" in fields_set:
            row.packer_notes = payload.packer_notes

        transitioned_packed = False
        transitioned_shipped = False
        transitioned_issue = False

        if "status" in fields_set and payload.status is not None and payload.status != previous_status:
            row.status = payload.status
            if payload.status == "packed":
                row.packed_by_user_id = ctx.user.id
                row.packed_at = now
                transitioned_packed = True
            elif payload.status == "shipped":
                if row.packed_at is None:
                    row.packed_by_user_id = ctx.user.id
                    row.packed_at = now
                row.shipped_by_user_id = ctx.user.id
                row.shipped_at = now
                transitioned_shipped = True
            elif payload.status == "issue":
                transitioned_issue = True
            elif payload.status in ("delivered", "completed", "returning", "returned", "not_collected", "lost"):
                if row.packed_at is None:
                    row.packed_by_user_id = ctx.user.id
                    row.packed_at = now
                if row.shipped_at is None:
                    row.shipped_by_user_id = ctx.user.id
                    row.shipped_at = now
            elif payload.status == "pending_pack":
                row.packed_by_user_id = None
                row.packed_at = None
                row.shipped_by_user_id = None
                row.shipped_at = None

        action = "SHIPMENT_UPDATED"
        if transitioned_shipped:
            action = "SHIPMENT_SHIPPED"
        elif transitioned_packed:
            action = "SHIPMENT_PACKED"
        elif transitioned_issue:
            action = "SHIPMENT_ISSUE_REPORTED"

        self.audit.log(
            action=action,
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="shipment",
            entity_id=row.id,
            changes=(
                [("status", previous_status, row.status)]
                if row.status != previous_status
                else None
            ),
            details={
                "sale_code": row.sale.sale_code,
                "tracking_number": row.tracking_number,
            },
            ip_address=ip_address,
        )

        # Notificar al vendedor si es distinto del empaquetador
        seller_id = row.sale.seller_user_id
        if seller_id and seller_id != ctx.user.id and (
            transitioned_packed or transitioned_shipped or transitioned_issue
        ):
            notif_svc = NotificationService(self.db)
            if transitioned_issue:
                notif_title = f"Incidencia en envío: {row.sale.sale_code}"
                notif_msg = f"{ctx.user.full_name} reportó una incidencia en el pedido {row.sale.sale_code}."
                if row.packer_notes:
                    notif_msg += f" Motivo: {row.packer_notes}"
                ev_type = "SHIPMENT_ISSUE"
            elif transitioned_shipped:
                notif_title = f"Enviado: {row.sale.sale_code}"
                notif_msg = f"{ctx.user.full_name} marcó como enviado el pedido {row.sale.sale_code}."
                if row.tracking_number:
                    notif_msg += f" Tracking: {row.tracking_number}."
                ev_type = "SHIPMENT_SHIPPED"
            else:
                notif_title = f"Empaquetado: {row.sale.sale_code}"
                notif_msg = f"{ctx.user.full_name} empaquetó el pedido {row.sale.sale_code}."
                ev_type = "SHIPMENT_PACKED"

            notif_svc.create_domain_notification(
                tenant_id=ctx.tenant.id,
                recipient_user_id=seller_id,
                entity_type="shipment",
                event_type=ev_type,
                title=notif_title,
                message=notif_msg,
                actor_user_id=ctx.user.id,
                actor_name=ctx.user.full_name,
                product_id=row.sale.product_id,
                sale_id=row.sale.id,
                shipment_id=row.id,
                reference_code=row.sale.sale_code,
                reference_title=row.sale.product_title_snapshot,
                reference_subtitle=row.sale.marketplace_name_snapshot,
                push_url="/fulfillment",
                send_push=True,
                background_tasks=background_tasks,
            )

        self.db.commit()

        fulfillment_stream_broker.notify(
            ctx.tenant.id,
            "shipment_updated",
            sale_id=row.sale_id,
            shipment_id=row.id,
        )

        if transitioned_packed:
            event_bus.publish(
                ShipmentPacked(
                    tenant_id=ctx.tenant.id,
                    actor_user_id=ctx.user.id,
                    shipment_id=row.id,
                    sale_id=row.sale_id,
                    sale_code=row.sale.sale_code,
                    actor_name=ctx.user.full_name,
                ),
                background_tasks=background_tasks,
            )
        if transitioned_shipped:
            event_bus.publish(
                ShipmentShipped(
                    tenant_id=ctx.tenant.id,
                    actor_user_id=ctx.user.id,
                    shipment_id=row.id,
                    sale_id=row.sale_id,
                    sale_code=row.sale.sale_code,
                    tracking_number=row.tracking_number,
                    actor_name=ctx.user.full_name,
                ),
                background_tasks=background_tasks,
            )

        refreshed = self.shipments.get_by_id(ctx.tenant.id, row.id)
        assert refreshed is not None
        cover_map, item_cover_map = self._resolve_cover_photo_maps(ctx.tenant.id, [refreshed])
        return self._to_queue_item(
            refreshed,
            cover_photo_id=cover_map.get(refreshed.id),
            item_cover_map=item_cover_map,
        )

    def mark_label_printed(
        self,
        ctx: AuthContext,
        shipment_id: str,
        ip_address: Optional[str] = None,
    ) -> ShipmentQueueItemRead:
        row = self.shipments.get_by_id(ctx.tenant.id, shipment_id)
        if row is None or row.sale is None or row.sale.deleted_at is not None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Envío no encontrado en este espacio.",
            )

        row.label_printed_at = datetime.now(timezone.utc)
        self.audit.log(
            action="SHIPMENT_LABEL_PRINTED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="shipment",
            entity_id=row.id,
            details={"sale_code": row.sale.sale_code},
            ip_address=ip_address,
        )
        self.db.commit()

        fulfillment_stream_broker.notify(
            ctx.tenant.id,
            "shipment_updated",
            sale_id=row.sale_id,
            shipment_id=row.id,
        )

        refreshed = self.shipments.get_by_id(ctx.tenant.id, row.id)
        assert refreshed is not None
        cover_map, item_cover_map = self._resolve_cover_photo_maps(ctx.tenant.id, [refreshed])
        return self._to_queue_item(
            refreshed,
            cover_photo_id=cover_map.get(refreshed.id),
            item_cover_map=item_cover_map,
        )

    @staticmethod
    def _validate_public_https_url(raw_url: str) -> str:
        parsed = urlparse(raw_url.strip())
        if parsed.scheme.lower() != "https" or not parsed.hostname:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="La URL de etiqueta externa debe usar HTTPS válido.",
            )
        try:
            infos = socket.getaddrinfo(parsed.hostname, parsed.port or 443, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="No se pudo resolver el host de la etiqueta externa.",
            ) from exc

        for info in infos:
            ip_str = info[4][0]
            ip_obj = ipaddress.ip_address(ip_str)
            if (
                ip_obj.is_private
                or ip_obj.is_loopback
                or ip_obj.is_link_local
                or ip_obj.is_multicast
                or ip_obj.is_reserved
                or ip_obj.is_unspecified
            ):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="La URL de etiqueta externa no está permitida.",
                )
        return raw_url.strip()

    def fetch_external_label(
        self,
        ctx: AuthContext,
        shipment_id: str,
    ) -> tuple[bytes, str]:
        """Descarga la etiqueta externa (PDF/imagen) del lado servidor evitando bloqueos CORS en móvil/PWA."""
        row = self.shipments.get_by_id(ctx.tenant.id, shipment_id)
        if row is None or row.sale is None or row.sale.deleted_at is not None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Envío no encontrado en este espacio.",
            )
        raw_url = (row.sale.shipping_label_url or "").strip()
        if not raw_url:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Este envío no tiene una URL de etiqueta externa.",
            )

        target_url = self._validate_public_https_url(raw_url)
        max_bytes = 15 * 1024 * 1024

        try:
            with httpx.Client(
                timeout=15.0,
                follow_redirects=True,
                max_redirects=3,
                headers={"User-Agent": "SellFolder/1.0"},
            ) as client:
                with client.stream("GET", target_url) as resp:
                    if resp.status_code >= 400:
                        raise HTTPException(
                            status_code=status.HTTP_502_BAD_GATEWAY,
                            detail="No se pudo descargar la etiqueta externa (puede haber caducado).",
                        )
                    self._validate_public_https_url(str(resp.url))
                    content_type = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
                    chunks: list[bytes] = []
                    total = 0
                    for chunk in resp.iter_bytes():
                        total += len(chunk)
                        if total > max_bytes:
                            raise HTTPException(
                                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                                detail="La etiqueta externa supera el tamaño máximo permitido (15 MB).",
                            )
                        chunks.append(chunk)
                    data = b"".join(chunks)
        except HTTPException:
            raise
        except httpx.HTTPError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Error de red al obtener la etiqueta externa.",
            ) from exc

        if data.startswith(b"%PDF-"):
            content_type = "application/pdf"
        elif not (content_type == "application/pdf" or content_type.startswith("image/")):
            raise HTTPException(
                status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                detail="La URL externa no devuelve un PDF ni una imagen imprimible directamente.",
            )

        return data, content_type
