import base64
from typing import Optional

from fastapi import BackgroundTasks, HTTPException, UploadFile, status
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.api.deps import AuthContext
from app.core.ai_defaults import DEFAULT_VINTED_AI_PROMPT
from app.core.config import settings
from app.core.events import resolve_task_queue, run_delete_storage_keys_job
from app.core.image_security import (
    ImageOptimizationOptions,
    sanitize_and_strip_exif,
    sanitize_display_filename,
)
from app.models.ai_prompt_template import AiPromptTemplate
from app.models.attribute import (
    AttributeDefinition,
    AttributeOption,
    ProductAttributeValue,
)
from app.models.audit_log import AuditLog, AuditLogChange
from app.models.commerce_masters import TenantCarrier, TenantMarketplace
from app.models.email_verification import EmailVerification
from app.models.folder import Folder
from app.models.notification import Notification, PushSubscription
from app.models.photo import Photo
from app.models.product import Product
from app.models.rbac import (
    TenantInvitationPermission,
    TenantMemberPermission,
    TenantRole,
    TenantRolePermission,
)
from app.models.refresh_token import RefreshToken
from app.models.sale import Sale, SaleAttachment
from app.models.shipment import Shipment
from app.models.tenant import Tenant
from app.models.tenant_invitation import TenantInvitation
from app.models.tenant_member import TenantMember
from app.models.tenant_settings import TenantSettings
from app.models.user import User
from app.repositories.ai_prompt_template_repository import AiPromptTemplateRepository
from app.repositories.audit_repository import AuditRepository
from app.repositories.tenant_repository import TenantRepository
from app.repositories.tenant_settings_repository import TenantSettingsRepository
from app.schemas.settings import (
    DeleteWorkspaceResponse,
    ImageOptimizationTestResponse,
    TenantSettingsRead,
    UpdateTenantSettingsRequest,
)
from app.services import storage_service
from app.services.auth_service import AuthService
from app.services.storage_service import verify_key_belongs_to_tenant

READ_CHUNK_SIZE = 256 * 1024


class SettingsService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = TenantSettingsRepository(db)
        self.audit = AuditRepository(db)

    def _to_read(self, row: TenantSettings, store_name: str) -> TenantSettingsRead:
        fmt = row.image_output_format if row.image_output_format in {"jpeg", "webp", "original"} else "jpeg"
        custom_prompt = (row.ai_custom_prompt or "").strip()
        is_default_prompt = len(custom_prompt) == 0
        effective_prompt = DEFAULT_VINTED_AI_PROMPT if is_default_prompt else custom_prompt
        return TenantSettingsRead(
            tenant_id=row.tenant_id,
            store_name=store_name,
            image_optimization_enabled=row.image_optimization_enabled,
            image_max_dimension_px=row.image_max_dimension_px,
            image_quality=row.image_quality,
            image_output_format=fmt,  # type: ignore[arg-type]
            ai_prompt=effective_prompt,
            default_ai_prompt=DEFAULT_VINTED_AI_PROMPT,
            is_default_ai_prompt=is_default_prompt,
            updated_at=row.updated_at,
        )

    def get_settings(self, ctx: AuthContext) -> TenantSettingsRead:
        existing = self.repo.get_by_tenant_id(ctx.tenant.id)
        if existing is None:
            row = self.repo.get_or_create(ctx.tenant.id)
            self.db.commit()
            self.db.refresh(row)
        else:
            row = existing
        return self._to_read(row, ctx.tenant.name)

    def update_settings(
        self,
        ctx: AuthContext,
        payload: UpdateTenantSettingsRequest,
        ip_address: Optional[str] = None,
    ) -> TenantSettingsRead:
        row = self.repo.get_or_create(ctx.tenant.id)
        fields_set = payload.model_fields_set

        if "store_name" in fields_set and payload.store_name is not None:
            cleaned_store = payload.store_name.strip()
            if len(cleaned_store) < 2:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="El nombre del espacio debe tener al menos 2 caracteres.",
                )
            ctx.tenant.name = cleaned_store

        if "image_optimization_enabled" in fields_set and payload.image_optimization_enabled is not None:
            row.image_optimization_enabled = payload.image_optimization_enabled

        if "image_max_dimension_px" in fields_set and payload.image_max_dimension_px is not None:
            row.image_max_dimension_px = payload.image_max_dimension_px

        if "image_quality" in fields_set and payload.image_quality is not None:
            row.image_quality = payload.image_quality

        if "image_output_format" in fields_set and payload.image_output_format is not None:
            row.image_output_format = payload.image_output_format

        if payload.reset_ai_prompt_to_default:
            row.ai_custom_prompt = None
            default_tpl = AiPromptTemplateRepository(self.db).ensure_default_template(
                ctx.tenant.id,
                updated_by_user_id=ctx.user.id,
            )
            default_tpl.prompt_text = DEFAULT_VINTED_AI_PROMPT
            default_tpl.updated_by_user_id = ctx.user.id
        elif "ai_custom_prompt" in fields_set:
            cleaned_prompt = (payload.ai_custom_prompt or "").strip()
            default_tpl = AiPromptTemplateRepository(self.db).ensure_default_template(
                ctx.tenant.id,
                updated_by_user_id=ctx.user.id,
            )
            if not cleaned_prompt or cleaned_prompt == DEFAULT_VINTED_AI_PROMPT.strip():
                row.ai_custom_prompt = None
                default_tpl.prompt_text = DEFAULT_VINTED_AI_PROMPT
            else:
                if len(cleaned_prompt) < 20:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="El prompt de IA debe tener al menos 20 caracteres.",
                    )
                row.ai_custom_prompt = cleaned_prompt
                default_tpl.prompt_text = cleaned_prompt
            default_tpl.updated_by_user_id = ctx.user.id

        row.updated_by_user_id = ctx.user.id

        self.audit.log(
            action="SETTINGS_UPDATED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="tenant_settings",
            entity_id=row.id,
            details={
                "enabled": row.image_optimization_enabled,
                "max_px": row.image_max_dimension_px,
                "quality": row.image_quality,
                "format": row.image_output_format,
                "custom_ai_prompt": row.ai_custom_prompt is not None,
            },
            ip_address=ip_address,
        )
        self.db.commit()
        self.db.refresh(row)
        return self._to_read(row, ctx.tenant.name)

    async def test_image_optimization(
        self,
        upload: UploadFile,
        enabled: bool = True,
        max_dimension_px: int = 1080,
        quality: int = 76,
        output_format: str = "jpeg",
    ) -> ImageOptimizationTestResponse:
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
                    detail=f"La foto supera el límite máximo de {settings.MAX_UPLOAD_SIZE_MB} MB.",
                )
            chunks.append(chunk)

        if total == 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No se permiten archivos vacíos.",
            )

        raw_bytes = b"".join(chunks)
        options = ImageOptimizationOptions(
            enabled=enabled,
            max_dimension_px=max_dimension_px,
            quality=quality,
            output_format=output_format,
        )
        sanitized = sanitize_and_strip_exif(raw_bytes, options=options)

        orig_size = len(raw_bytes)
        opt_size = len(sanitized.content)
        saved = max(0, orig_size - opt_size)
        pct = round((saved / float(orig_size)) * 100.0, 1) if orig_size > 0 else 0.0

        b64 = base64.b64encode(sanitized.content).decode("ascii")
        data_url = f"data:{sanitized.mime_type};base64,{b64}"

        return ImageOptimizationTestResponse(
            original_filename=sanitize_display_filename(upload.filename or "muestra.jpg"),
            original_size_bytes=orig_size,
            optimized_size_bytes=opt_size,
            saved_bytes=saved,
            savings_percent=pct,
            original_width=sanitized.original_width,
            original_height=sanitized.original_height,
            optimized_width=sanitized.width,
            optimized_height=sanitized.height,
            output_mime_type=sanitized.mime_type,
            output_extension=sanitized.extension,
            preview_data_url=data_url,
        )

    def delete_workspace(
        self,
        ctx: AuthContext,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None,
        background_tasks: Optional[BackgroundTasks] = None,
    ) -> DeleteWorkspaceResponse:
        """
        Elimina definitivamente el espacio de trabajo actual junto con:
        - Todas sus fotos (activas y en papelera) en MySQL y Cloudflare R2 / disco.
        - Todos sus productos, grupos de fotos, descripciones, códigos y notificaciones.
        - Todas sus conexiones de invitados, invitaciones, sesiones, configuración y auditoría.
        """
        tenant_id = ctx.tenant.id
        photo_key_rows = self.db.execute(
            select(Photo.storage_key, Photo.thumb_storage_key).where(Photo.tenant_id == tenant_id)
        ).all()
        sale_attachment_keys = list(
            self.db.scalars(
                select(SaleAttachment.storage_key).where(SaleAttachment.tenant_id == tenant_id)
            ).all()
        )
        storage_keys = list(
            {key for row in photo_key_rows for key in (row[0], row[1]) if key}
            | {key for key in sale_attachment_keys if key}
        )

        # Borrado ordenado de todas las entidades del espacio (compatible con MySQL y SQLite)
        audit_ids_subq = select(AuditLog.id).where(AuditLog.tenant_id == tenant_id)
        self.db.execute(
            delete(AuditLogChange).where(AuditLogChange.audit_log_id.in_(audit_ids_subq))
        )
        role_ids_subq = select(TenantRole.id).where(TenantRole.tenant_id == tenant_id)
        self.db.execute(
            delete(TenantRolePermission).where(TenantRolePermission.role_id.in_(role_ids_subq))
        )
        inv_ids_subq = select(TenantInvitation.id).where(TenantInvitation.tenant_id == tenant_id)
        self.db.execute(
            delete(TenantInvitationPermission).where(
                TenantInvitationPermission.tenant_invitation_id.in_(inv_ids_subq)
            )
        )
        member_ids_subq = select(TenantMember.id).where(TenantMember.tenant_id == tenant_id)
        self.db.execute(
            delete(TenantMemberPermission).where(
                TenantMemberPermission.tenant_member_id.in_(member_ids_subq)
            )
        )
        for model in (
            Photo,
            Notification,
            Shipment,
            SaleAttachment,
            Sale,
            ProductAttributeValue,
            AttributeOption,
            AttributeDefinition,
            Folder,
            Product,
            TenantInvitation,
            RefreshToken,
            AiPromptTemplate,
            TenantMarketplace,
            TenantCarrier,
            TenantSettings,
            TenantRole,
            TenantMember,
            AuditLog,
        ):
            self.db.execute(delete(model).where(model.tenant_id == tenant_id))

        # Conservar suscripciones Web Push del usuario para sus otras tiendas activas (SET NULL)
        self.db.execute(
            update(PushSubscription)
            .where(PushSubscription.tenant_id == tenant_id)
            .values(tenant_id=None)
        )

        self.db.execute(delete(Tenant).where(Tenant.id == tenant_id))
        self.db.flush()

        # Si el propietario tiene otro espacio activo, emite sesión automáticamente para ese espacio
        switched_auth = None
        remaining = TenantRepository(self.db).list_active_memberships_for_user(ctx.user.id)
        if remaining:
            next_membership = remaining[0]
            auth_service = AuthService(self.db)
            tokens = auth_service._issue_tokens(
                user=ctx.user,
                tenant=next_membership.tenant,
                ip_address=ip_address,
                user_agent=user_agent,
            )
            switched_auth = auth_service._build_auth_response(
                tokens=tokens,
                user=ctx.user,
                tenant=next_membership.tenant,
                membership=next_membership,
            )
        else:
            # Si era su último espacio, eliminamos también su usuario para permitir un nuevo registro limpio
            self.db.execute(delete(RefreshToken).where(RefreshToken.user_id == ctx.user.id))
            self.db.execute(delete(Notification).where(Notification.recipient_user_id == ctx.user.id))
            self.db.execute(delete(PushSubscription).where(PushSubscription.user_id == ctx.user.id))
            self.db.execute(delete(EmailVerification).where(EmailVerification.email == ctx.user.email))
            self.db.execute(delete(User).where(User.id == ctx.user.id))

        self.db.commit()

        # Purga física de todas las imágenes en R2 / disco fuera del ciclo síncrono HTTP
        if storage_keys:
            resolve_task_queue(background_tasks=background_tasks).enqueue(
                run_delete_storage_keys_job,
                tenant_id=tenant_id,
                storage_keys=storage_keys,
            )

        return DeleteWorkspaceResponse(
            deleted_tenant_id=tenant_id,
            switched_auth=switched_auth,
        )
