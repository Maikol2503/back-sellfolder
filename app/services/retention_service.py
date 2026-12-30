from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import logging
from typing import Optional
import uuid

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.core.image_security import generate_ultra_light_archive_webp
from app.db.session import SessionLocal
from app.models.folder import Folder
from app.models.photo import Photo
from app.models.product import Product
from app.modules.sales.models import Sale, SaleAttachment
from app.repositories.photo_repository import PhotoRepository
from app.shared.storage import backend as storage_service
from app.shared.storage.backend import (
    StorageBackend,
    build_tenant_sale_attachment_key,
    verify_key_belongs_to_tenant,
)

logger = logging.getLogger("sellfolder.retention")

TRASH_RETENTION_DAYS = 30
SALE_PHOTO_RETENTION_DAYS = 90
RETENTION_SWEEP_INTERVAL_SECONDS = 6 * 3600


@dataclass
class RetentionSweepSummary:
    purged_photos: int = 0
    purged_folders: int = 0
    purged_products: int = 0
    archived_sale_covers: int = 0
    purged_sale_attachments: int = 0
    deleted_storage_keys: int = 0


def as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def is_sale_photo_expired(
    sold_at: Optional[datetime],
    now: Optional[datetime] = None,
) -> bool:
    if sold_at is None:
        return False
    ref = as_utc(now or datetime.now(timezone.utc))
    cutoff = ref - timedelta(days=SALE_PHOTO_RETENTION_DAYS)
    return as_utc(sold_at) <= cutoff


class RetentionService:
    """
    Gestiona el ciclo de vida automático de fotos y papelera:
    1. Papelera: purga definitiva automática tras 30 días.
    2. Ventas vivas (< 90 días): al borrar definitivamente un producto/carpeta/foto,
       archiva su portada en WebP ultraligero (~3-7 KB) en `sale_attachments` (`item_reference`)
       antes de eliminar los archivos pesados del catálogo.
    3. Ventas antiguas (>= 90 días / 3 meses) o eliminadas: borra definitivamente sus fotos/adjuntos
       de BD y R2 para siempre, conservando el registro histórico/contable de la venta.
    """

    def __init__(self, db: Session, storage: Optional[StorageBackend] = None) -> None:
        self.db = db
        self.storage = storage or storage_service.storage_backend
        self.photos = PhotoRepository(db)

    def _read_photo_bytes_for_archive(self, photo: Photo) -> Optional[bytes]:
        candidates = [k for k in (photo.thumb_storage_key, photo.storage_key) if k]
        for key in candidates:
            try:
                return self.storage.read_bytes(key)
            except FileNotFoundError:
                continue
            except Exception:
                logger.warning(
                    "No se pudo leer %s para archivar portada reducida de venta",
                    key,
                    exc_info=True,
                )
        return None

    def archive_sale_cover_photos_before_permanent_delete(
        self,
        tenant_id: str,
        *,
        product_ids: Optional[set[str]] = None,
        folder_ids: Optional[set[str]] = None,
        photo_ids: Optional[set[str]] = None,
        now: Optional[datetime] = None,
    ) -> list[str]:
        """
        Antes de eliminar definitivamente fotos/carpetas/productos, comprueba si existen ventas
        vivas (< 90 días y no borradas) cuya foto de portada va a desaparecer. Si es así, genera
        y guarda una versión ultraligera WebP (~3-7 KB) en `sale_attachments` (`item_reference`).
        Devuelve las claves R2/disco creadas para poder limpiarlas si fallara el commit.
        """
        ref_now = as_utc(now or datetime.now(timezone.utc))
        target_product_ids = set(product_ids or ())
        target_folder_ids = set(folder_ids or ())
        target_photo_ids = set(photo_ids or ())

        if not (target_product_ids or target_folder_ids or target_photo_ids):
            return []

        # Recopilar todas las fotos que efectivamente van a ser borradas en esta operación
        deleting_conditions = []
        if target_photo_ids:
            deleting_conditions.append(Photo.id.in_(target_photo_ids))
        if target_folder_ids:
            deleting_conditions.append(Photo.folder_id.in_(target_folder_ids))
        if target_product_ids:
            deleting_conditions.append(Photo.product_id.in_(target_product_ids))

        deleting_photos = list(
            self.db.scalars(
                select(Photo).where(
                    Photo.tenant_id == tenant_id,
                    or_(*deleting_conditions),
                )
            ).all()
        )
        if not deleting_photos:
            return []

        deleting_photo_ids = {p.id for p in deleting_photos}
        affected_product_ids = target_product_ids | {p.product_id for p in deleting_photos}
        affected_folder_ids = target_folder_ids | {
            p.folder_id for p in deleting_photos if p.folder_id is not None
        }

        sale_link_conds = []
        if affected_product_ids:
            sale_link_conds.append(Sale.product_id.in_(affected_product_ids))
        if affected_folder_ids:
            sale_link_conds.append(Sale.folder_id.in_(affected_folder_ids))
        if not sale_link_conds:
            return []

        live_sales = list(
            self.db.scalars(
                select(Sale)
                .options(selectinload(Sale.attachments))
                .where(
                    Sale.tenant_id == tenant_id,
                    Sale.deleted_at.is_(None),
                    or_(*sale_link_conds),
                )
            ).all()
        )
        if not live_sales:
            return []

        # Cargar todas las fotos existentes (activas o en papelera) de los productos afectados
        all_product_ids = {s.product_id for s in live_sales if s.product_id is not None} | affected_product_ids
        all_photos = list(
            self.db.scalars(
                select(Photo)
                .where(
                    Photo.tenant_id == tenant_id,
                    Photo.product_id.in_(all_product_ids),
                )
                .order_by(
                    Photo.deleted_at.is_not(None).asc(),
                    Photo.position.asc(),
                    Photo.created_at.asc(),
                )
            ).all()
        )
        folder_cover: dict[str, Photo] = {}
        product_cover: dict[str, Photo] = {}
        for photo in all_photos:
            if photo.folder_id and photo.folder_id not in folder_cover:
                folder_cover[photo.folder_id] = photo
            if photo.product_id not in product_cover:
                product_cover[photo.product_id] = photo

        created_keys: list[str] = []
        cached_archive_bytes: dict[str, bytes] = {}

        for sale in live_sales:
            # Si la venta ya superó los 3 meses (90 días), no se conserva foto
            if is_sale_photo_expired(sale.sold_at, now=ref_now):
                continue

            # Si la venta ya tiene portada archivada (`item_reference`), evitar duplicados
            if any(att.kind == "item_reference" for att in (sale.attachments or [])):
                continue

            cover_photo: Optional[Photo] = None
            if sale.folder_id and sale.folder_id in folder_cover:
                cover_photo = folder_cover[sale.folder_id]
            elif sale.product_id and sale.product_id in product_cover:
                cover_photo = product_cover[sale.product_id]

            if cover_photo is None or cover_photo.id not in deleting_photo_ids:
                continue

            archive_bytes = cached_archive_bytes.get(cover_photo.id)
            if archive_bytes is None:
                raw_bytes = self._read_photo_bytes_for_archive(cover_photo)
                if not raw_bytes:
                    continue
                try:
                    archive_thumb = generate_ultra_light_archive_webp(raw_bytes)
                    archive_bytes = archive_thumb.content
                    cached_archive_bytes[cover_photo.id] = archive_bytes
                except Exception:
                    logger.warning(
                        "Error al comprimir portada de archivo para foto %s",
                        cover_photo.id,
                        exc_info=True,
                    )
                    continue

            archive_key = build_tenant_sale_attachment_key(
                tenant_id=tenant_id,
                sale_id=sale.id,
                file_uuid=str(uuid.uuid4()),
                extension="webp",
            )
            self.storage.save_bytes(
                archive_key,
                archive_bytes,
                content_type="image/webp",
            )
            created_keys.append(archive_key)

            att = SaleAttachment(
                tenant_id=tenant_id,
                sale_id=sale.id,
                kind="item_reference",
                storage_key=archive_key,
                original_filename="portada_reducida.webp",
                mime_type="image/webp",
                size_bytes=len(archive_bytes),
                uploaded_by_user_id=None,
            )
            self.db.add(att)

        if created_keys:
            self.db.flush()

        return created_keys

    def purge_expired_trash(
        self,
        *,
        now: Optional[datetime] = None,
    ) -> RetentionSweepSummary:
        """Purga definitivamente todo elemento que lleve >= 30 días en la papelera."""
        ref_now = as_utc(now or datetime.now(timezone.utc))
        cutoff_30d = ref_now - timedelta(days=TRASH_RETENTION_DAYS)
        summary = RetentionSweepSummary()

        # 1. Localizar fotos cuya fecha efectiva de borrado en papelera sea <= cutoff_30d
        effective_deleted = func.coalesce(
            Photo.deleted_at,
            Folder.deleted_at,
            Product.deleted_at,
        )
        expired_photo_rows = list(
            self.db.scalars(
                select(Photo)
                .join(Product, Product.id == Photo.product_id)
                .outerjoin(Folder, Folder.id == Photo.folder_id)
                .where(
                    or_(
                        Photo.deleted_at.is_not(None),
                        Folder.deleted_at.is_not(None),
                        Product.deleted_at.is_not(None),
                    ),
                    effective_deleted <= cutoff_30d,
                )
            ).all()
        )
        expired_folders = list(
            self.db.scalars(
                select(Folder).where(
                    Folder.deleted_at.is_not(None),
                    Folder.deleted_at <= cutoff_30d,
                )
            ).all()
        )
        expired_products = list(
            self.db.scalars(
                select(Product).where(
                    Product.deleted_at.is_not(None),
                    Product.deleted_at <= cutoff_30d,
                )
            ).all()
        )

        tenant_ids: set[str] = (
            {p.tenant_id for p in expired_photo_rows}
            | {f.tenant_id for f in expired_folders}
            | {pr.tenant_id for pr in expired_products}
        )

        for tenant_id in sorted(tenant_ids):
            t_photos = [p for p in expired_photo_rows if p.tenant_id == tenant_id]
            t_folders = [f for f in expired_folders if f.tenant_id == tenant_id]
            t_products = [pr for pr in expired_products if pr.tenant_id == tenant_id]

            created_archive_keys: list[str] = []
            keys_to_delete: list[str] = []

            try:
                created_archive_keys = self.archive_sale_cover_photos_before_permanent_delete(
                    tenant_id,
                    product_ids={pr.id for pr in t_products},
                    folder_ids={f.id for f in t_folders},
                    photo_ids={p.id for p in t_photos},
                    now=ref_now,
                )
                summary.archived_sale_covers += len(created_archive_keys)

                for photo in t_photos:
                    verify_key_belongs_to_tenant(photo.storage_key, tenant_id)
                    keys_to_delete.append(photo.storage_key)
                    if photo.thumb_storage_key:
                        verify_key_belongs_to_tenant(photo.thumb_storage_key, tenant_id)
                        keys_to_delete.append(photo.thumb_storage_key)
                    self.db.delete(photo)
                    summary.purged_photos += 1

                self.db.flush()

                for fld in t_folders:
                    if self.photos.count_any_for_folder(tenant_id, fld.id) == 0:
                        self.db.delete(fld)
                        summary.purged_folders += 1

                self.db.flush()

                for prod in t_products:
                    if self.photos.count_any_for_product(tenant_id, prod.id) == 0:
                        self.db.delete(prod)
                        summary.purged_products += 1

                self.db.commit()
            except Exception:
                self.db.rollback()
                for key in created_archive_keys:
                    try:
                        self.storage.delete_file(key)
                    except Exception:
                        pass
                raise

            for key in dict.fromkeys(keys_to_delete):
                try:
                    self.storage.delete_file(key)
                    summary.deleted_storage_keys += 1
                except Exception:
                    logger.warning("No se pudo purgar objeto expirado %s", key, exc_info=True)

        return summary

    def purge_expired_sale_photos(
        self,
        *,
        now: Optional[datetime] = None,
    ) -> tuple[int, int]:
        """
        Elimina definitivamente todas las fotos/adjuntos de ventas con >= 90 días (3 meses)
        desde `sold_at` (o de ventas ya eliminadas), dejando la venta sin foto pero conservando
        sus datos contables para siempre.
        """
        ref_now = as_utc(now or datetime.now(timezone.utc))
        cutoff_90d = ref_now - timedelta(days=SALE_PHOTO_RETENTION_DAYS)

        expired_attachments = list(
            self.db.scalars(
                select(SaleAttachment)
                .join(Sale, Sale.id == SaleAttachment.sale_id)
                .where(
                    or_(
                        Sale.sold_at <= cutoff_90d,
                        Sale.deleted_at.is_not(None),
                    )
                )
            ).all()
        )
        if not expired_attachments:
            return 0, 0

        keys_to_delete: list[str] = []
        for att in expired_attachments:
            verify_key_belongs_to_tenant(att.storage_key, att.tenant_id)
            keys_to_delete.append(att.storage_key)
            self.db.delete(att)

        self.db.commit()

        deleted_files = 0
        for key in dict.fromkeys(keys_to_delete):
            try:
                self.storage.delete_file(key)
                deleted_files += 1
            except Exception:
                logger.warning(
                    "No se pudo borrar foto expirada de venta %s",
                    key,
                    exc_info=True,
                )

        return len(expired_attachments), deleted_files

    def run_full_sweep(
        self,
        *,
        now: Optional[datetime] = None,
    ) -> RetentionSweepSummary:
        ref_now = as_utc(now or datetime.now(timezone.utc))
        summary = self.purge_expired_trash(now=ref_now)
        purged_att, deleted_att_files = self.purge_expired_sale_photos(now=ref_now)
        summary.purged_sale_attachments = purged_att
        summary.deleted_storage_keys += deleted_att_files
        return summary


def run_retention_sweep_with_new_session() -> RetentionSweepSummary:
    db = SessionLocal()
    try:
        summary = RetentionService(db).run_full_sweep()
        if any(
            [
                summary.purged_photos,
                summary.purged_folders,
                summary.purged_products,
                summary.archived_sale_covers,
                summary.purged_sale_attachments,
            ]
        ):
            logger.info(
                "Retention sweep completado: photos=%d folders=%d products=%d archived_covers=%d sale_attachments=%d files_deleted=%d",
                summary.purged_photos,
                summary.purged_folders,
                summary.purged_products,
                summary.archived_sale_covers,
                summary.purged_sale_attachments,
                summary.deleted_storage_keys,
            )
        return summary
    finally:
        db.close()
