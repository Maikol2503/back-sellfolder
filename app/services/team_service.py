from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import AuthContext
from app.core.config import settings
from app.core.security import (
    DUMMY_PASSWORD_HASH,
    ensure_utc,
    generate_opaque_token,
    hash_password,
    hash_token,
    verify_password,
)
from app.models.tenant_invitation import TenantInvitation
from app.models.tenant_member import TenantMember
from app.repositories.audit_repository import AuditRepository
from app.repositories.invitation_repository import InvitationRepository
from app.repositories.refresh_token_repository import RefreshTokenRepository
from app.repositories.tenant_repository import TenantRepository
from app.repositories.user_repository import UserRepository
from app.schemas.auth import AuthResponse
from app.schemas.team import (
    AcceptInvitationLoginRequest,
    AcceptInvitationRegisterRequest,
    ActivateInvitedEmployeeRequest,
    CreateInvitationRequest,
    InvitationCreatedResponse,
    InvitationListResponse,
    InvitationPreviewResponse,
    InvitationRead,
    InvitationStatus,
    TeamMemberListResponse,
    TeamMemberRead,
    UpdateInvitationPermissionsRequest,
    UpdateMemberPermissionsRequest,
)
from app.services.auth_service import (
    ACCOUNT_LOCKOUT_MINUTES,
    MAX_FAILED_LOGIN_ATTEMPTS,
    AuthService,
)
from app.services.email_service import send_guest_invitation_email


class TeamService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.users = UserRepository(db)
        self.tenants = TenantRepository(db)
        self.invitations = InvitationRepository(db)
        self.refresh_tokens = RefreshTokenRepository(db)
        self.audit = AuditRepository(db)
        self.auth_service = AuthService(db)

    @staticmethod
    def _compute_invitation_status(inv: TenantInvitation, now: datetime) -> InvitationStatus:
        if inv.revoked_at is not None:
            return "revoked"
        if inv.max_uses is not None and inv.max_uses > 0 and inv.uses_count >= inv.max_uses:
            return "used"
        if inv.expires_at is not None and ensure_utc(inv.expires_at) <= now:
            return "expired"
        return "active"

    def _to_invitation_read(self, inv: TenantInvitation, now: Optional[datetime] = None) -> InvitationRead:
        ref_now = now or datetime.now(timezone.utc)
        return InvitationRead(
            id=inv.id,
            label=inv.label,
            invited_email=inv.invited_email,
            can_view=inv.can_view,
            can_take=inv.can_take,
            can_delete=inv.can_delete,
            can_create=inv.can_create,
            can_edit=inv.can_edit,
            can_manage_team=inv.can_manage_team,
            max_uses=inv.max_uses,
            uses_count=inv.uses_count,
            expires_at=inv.expires_at,
            revoked_at=inv.revoked_at,
            accepted_at=inv.accepted_at,
            created_at=inv.created_at,
            status=self._compute_invitation_status(inv, ref_now),
        )

    @staticmethod
    def _validate_permission_consistency(
        can_view: bool,
        can_take: bool,
        can_delete: bool,
        can_create: bool,
        can_edit: bool,
        can_manage_team: bool,
    ) -> None:
        if not can_view and any([can_take, can_delete, can_create, can_edit, can_manage_team]):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No puedes activar permisos de acción si 'can_view' está desactivado.",
            )

    @staticmethod
    def _enforce_grantable_permissions(
        actor: TenantMember,
        can_view: bool,
        can_take: bool,
        can_delete: bool,
        can_create: bool,
        can_edit: bool,
        can_manage_team: bool,
    ) -> None:
        """Evita escalada de privilegios: nadie puede otorgar permisos que él mismo no posee."""
        if actor.is_owner:
            return

        if can_manage_team:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Solo el propietario del espacio puede otorgar el permiso de gestionar invitados.",
            )

        requested_checks = {
            "can_view": can_view,
            "can_take": can_take,
            "can_delete": can_delete,
            "can_create": can_create,
            "can_edit": can_edit,
        }
        for perm_name, requested_val in requested_checks.items():
            if requested_val and not bool(getattr(actor, perm_name, False)):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"No puedes otorgar el permiso '{perm_name}' porque tú no lo tienes.",
                )

    def _get_valid_invitation(self, raw_token: str) -> TenantInvitation:
        now = datetime.now(timezone.utc)
        token_hash = hash_token(raw_token.strip())
        invitation = self.invitations.get_by_hash(token_hash)

        if invitation is None or invitation.tenant is None or not invitation.tenant.is_active:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="La invitación no es válida.",
            )

        inv_status = self._compute_invitation_status(invitation, now)
        if inv_status == "revoked":
            raise HTTPException(
                status_code=status.HTTP_410_GONE,
                detail="Esta invitación fue cancelada por el propietario del espacio.",
            )
        if inv_status == "used":
            raise HTTPException(
                status_code=status.HTTP_410_GONE,
                detail="Esta invitación ya fue aceptada. Inicia sesión con tu correo y contraseña.",
            )
        if inv_status == "expired":
            raise HTTPException(
                status_code=status.HTTP_410_GONE,
                detail="Esta invitación ha caducado. Pide al propietario que te reenvíe el correo.",
            )

        return invitation

    def create_invitation(
        self,
        ctx: AuthContext,
        payload: CreateInvitationRequest,
        ip_address: Optional[str] = None,
    ) -> InvitationCreatedResponse:
        self._validate_permission_consistency(
            can_view=payload.can_view,
            can_take=payload.can_take,
            can_delete=payload.can_delete,
            can_create=payload.can_create,
            can_edit=payload.can_edit,
            can_manage_team=payload.can_manage_team,
        )
        self._enforce_grantable_permissions(
            actor=ctx.membership,
            can_view=payload.can_view,
            can_take=payload.can_take,
            can_delete=payload.can_delete,
            can_create=payload.can_create,
            can_edit=payload.can_edit,
            can_manage_team=payload.can_manage_team,
        )

        normalized_invited_email = payload.invited_email.strip().lower()
        cleaned_label = (payload.label or "").strip() or None
        now = datetime.now(timezone.utc)

        existing_user = self.users.get_by_email(normalized_invited_email)
        if existing_user is not None:
            existing_member = self.tenants.get_membership_any_status(
                tenant_id=ctx.tenant.id,
                user_id=existing_user.id,
            )
            if existing_member is not None and existing_member.is_active:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Ese correo ya tiene acceso activo a este espacio.",
                )

        raw_token, token_hash = generate_opaque_token()
        expires_at: Optional[datetime] = (
            now + timedelta(days=payload.expires_in_days)
            if payload.expires_in_days and payload.expires_in_days > 0
            else None
        )
        effective_max_uses: Optional[int] = (
            payload.max_uses if payload.max_uses and payload.max_uses > 0 else 1
        )

        # Si ya existía una invitación pendiente para ese mismo correo en este espacio, se actualiza y rota su token
        previous_inv = self.invitations.get_latest_for_email_in_tenant(
            tenant_id=ctx.tenant.id,
            email=normalized_invited_email,
        )
        if previous_inv is not None and self._compute_invitation_status(previous_inv, now) == "active":
            previous_inv.token_hash = token_hash
            if cleaned_label is not None:
                previous_inv.label = cleaned_label
            previous_inv.expires_at = expires_at
            previous_inv.max_uses = (previous_inv.uses_count + 1) if effective_max_uses == 1 else effective_max_uses
            previous_inv.revoked_at = None
            previous_inv.can_view = payload.can_view
            previous_inv.can_take = payload.can_take
            previous_inv.can_delete = payload.can_delete
            previous_inv.can_create = payload.can_create
            previous_inv.can_edit = payload.can_edit
            previous_inv.can_manage_team = payload.can_manage_team
            invitation = previous_inv
        else:
            invitation = self.invitations.create(
                tenant_id=ctx.tenant.id,
                created_by_user_id=ctx.user.id,
                token_hash=token_hash,
                expires_at=expires_at,
                label=cleaned_label,
                invited_email=normalized_invited_email,
                max_uses=effective_max_uses,
                can_view=payload.can_view,
                can_take=payload.can_take,
                can_delete=payload.can_delete,
                can_create=payload.can_create,
                can_edit=payload.can_edit,
                can_manage_team=payload.can_manage_team,
            )

        already_has_account = False
        if existing_user is not None and existing_user.is_active:
            already_has_account = True
            existing_member = self.tenants.get_membership_any_status(
                tenant_id=ctx.tenant.id,
                user_id=existing_user.id,
            )
            if existing_member is None:
                self.tenants.create_member(
                    tenant_id=ctx.tenant.id,
                    user_id=existing_user.id,
                    can_view=payload.can_view,
                    can_take=payload.can_take,
                    can_delete=payload.can_delete,
                    can_create=payload.can_create,
                    can_edit=payload.can_edit,
                    can_manage_team=payload.can_manage_team,
                )
            else:
                existing_member.is_active = True
                existing_member.can_view = payload.can_view
                existing_member.can_take = payload.can_take
                existing_member.can_delete = payload.can_delete
                existing_member.can_create = payload.can_create
                existing_member.can_edit = payload.can_edit
                existing_member.can_manage_team = payload.can_manage_team

            invitation.uses_count += 1
            invitation.accepted_by_user_id = existing_user.id
            invitation.accepted_at = now

        invite_url = f"{settings.FRONTEND_URL.rstrip('/')}/invite/{raw_token}"
        login_url = f"{settings.FRONTEND_URL.rstrip('/')}/login"
        action_url = login_url if already_has_account else invite_url

        delivery = send_guest_invitation_email(
            to_email=normalized_invited_email,
            guest_name=invitation.label or (existing_user.full_name if existing_user else None),
            inviter_name=ctx.user.full_name,
            workspace_name=ctx.tenant.name,
            action_url=action_url,
            already_has_account=already_has_account,
        )

        self.audit.log(
            action="INVITATION_CREATED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="invitation",
            entity_id=invitation.id,
            details={
                "label": invitation.label,
                "invited_email": invitation.invited_email,
                "email_sent": delivery.sent,
                "already_has_account": already_has_account,
            },
            ip_address=ip_address,
        )
        self.db.commit()

        return InvitationCreatedResponse(
            invitation=self._to_invitation_read(invitation, now),
            invite_token=raw_token,
            invite_url=invite_url,
            email_sent=delivery.sent,
            email_delivery_note=delivery.note,
        )

    def resend_invitation_email(
        self,
        ctx: AuthContext,
        invitation_id: str,
        ip_address: Optional[str] = None,
    ) -> InvitationCreatedResponse:
        now = datetime.now(timezone.utc)
        invitation = self.invitations.get_by_id_in_tenant(ctx.tenant.id, invitation_id)
        if invitation is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Invitación no encontrada en este espacio.",
            )

        if not invitation.invited_email:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Esta invitación antigua no tiene un correo asociado.",
            )

        self._enforce_grantable_permissions(
            actor=ctx.membership,
            can_view=invitation.can_view,
            can_take=invitation.can_take,
            can_delete=invitation.can_delete,
            can_create=invitation.can_create,
            can_edit=invitation.can_edit,
            can_manage_team=invitation.can_manage_team,
        )

        raw_token, token_hash = generate_opaque_token()
        invitation.token_hash = token_hash
        invitation.revoked_at = None
        if invitation.expires_at is not None and ensure_utc(invitation.expires_at) <= now:
            invitation.expires_at = None
        if (
            invitation.max_uses is not None
            and invitation.max_uses > 0
            and invitation.uses_count >= invitation.max_uses
        ):
            invitation.max_uses = invitation.uses_count + 1

        existing_user = self.users.get_by_email(invitation.invited_email)
        already_member = False
        if existing_user is not None:
            member = self.tenants.get_active_membership(ctx.tenant.id, existing_user.id)
            already_member = member is not None

        invite_url = f"{settings.FRONTEND_URL.rstrip('/')}/invite/{raw_token}"
        login_url = f"{settings.FRONTEND_URL.rstrip('/')}/login"
        delivery = send_guest_invitation_email(
            to_email=invitation.invited_email,
            guest_name=invitation.label,
            inviter_name=ctx.user.full_name,
            workspace_name=ctx.tenant.name,
            action_url=login_url if already_member else invite_url,
            already_has_account=already_member,
        )

        self.audit.log(
            action="INVITATION_RESENT",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="invitation",
            entity_id=invitation.id,
            details={
                "invited_email": invitation.invited_email,
                "email_sent": delivery.sent,
            },
            ip_address=ip_address,
        )
        self.db.commit()

        return InvitationCreatedResponse(
            invitation=self._to_invitation_read(invitation, now),
            invite_token=raw_token,
            invite_url=invite_url,
            email_sent=delivery.sent,
            email_delivery_note=delivery.note,
        )

    def list_invitations(
        self,
        ctx: AuthContext,
        limit: int = 50,
        offset: int = 0,
    ) -> InvitationListResponse:
        now = datetime.now(timezone.utc)
        rows, total = self.invitations.list_for_tenant(
            tenant_id=ctx.tenant.id,
            limit=limit,
            offset=offset,
        )
        return InvitationListResponse(
            items=[self._to_invitation_read(row, now) for row in rows],
            total=total,
            limit=limit,
            offset=offset,
            has_more=(offset + len(rows)) < total,
        )

    def revoke_invitation(
        self,
        ctx: AuthContext,
        invitation_id: str,
        ip_address: Optional[str] = None,
    ) -> None:
        invitation = self.invitations.get_by_id_in_tenant(ctx.tenant.id, invitation_id)
        if invitation is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Invitación no encontrada en este espacio.",
            )
        if invitation.revoked_at is None:
            invitation.revoked_at = datetime.now(timezone.utc)
            self.audit.log(
                action="INVITATION_REVOKED",
                tenant_id=ctx.tenant.id,
                user_id=ctx.user.id,
                entity_type="invitation",
                entity_id=invitation.id,
                ip_address=ip_address,
            )
            self.db.commit()

    def reactivate_invitation(
        self,
        ctx: AuthContext,
        invitation_id: str,
        ip_address: Optional[str] = None,
    ) -> InvitationRead:
        now = datetime.now(timezone.utc)
        invitation = self.invitations.get_by_id_in_tenant(ctx.tenant.id, invitation_id)
        if invitation is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Invitación no encontrada en este espacio.",
            )

        self._enforce_grantable_permissions(
            actor=ctx.membership,
            can_view=invitation.can_view,
            can_take=invitation.can_take,
            can_delete=invitation.can_delete,
            can_create=invitation.can_create,
            can_edit=invitation.can_edit,
            can_manage_team=invitation.can_manage_team,
        )

        invitation.revoked_at = None
        if invitation.expires_at is not None and ensure_utc(invitation.expires_at) <= now:
            invitation.expires_at = None
        if (
            invitation.max_uses is not None
            and invitation.max_uses > 0
            and invitation.uses_count >= invitation.max_uses
        ):
            invitation.max_uses = (invitation.uses_count + 1) if invitation.invited_email else None

        self.audit.log(
            action="INVITATION_REACTIVATED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="invitation",
            entity_id=invitation.id,
            ip_address=ip_address,
        )
        self.db.commit()
        return self._to_invitation_read(invitation, now)

    def delete_invitation(
        self,
        ctx: AuthContext,
        invitation_id: str,
        ip_address: Optional[str] = None,
    ) -> None:
        invitation = self.invitations.get_by_id_in_tenant(ctx.tenant.id, invitation_id)
        if invitation is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Invitación no encontrada en este espacio.",
            )
        if not ctx.membership.is_owner and invitation.can_manage_team:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Solo el propietario del espacio puede borrar esta invitación.",
            )

        label_snapshot = invitation.label
        self.db.delete(invitation)
        self.audit.log(
            action="INVITATION_DELETED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="invitation",
            entity_id=invitation_id,
            details={"label": label_snapshot},
            ip_address=ip_address,
        )
        self.db.commit()

    def update_invitation_permissions(
        self,
        ctx: AuthContext,
        invitation_id: str,
        payload: UpdateInvitationPermissionsRequest,
        ip_address: Optional[str] = None,
    ) -> InvitationRead:
        now = datetime.now(timezone.utc)
        invitation = self.invitations.get_by_id_in_tenant(ctx.tenant.id, invitation_id)
        if invitation is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Invitación no encontrada en este espacio.",
            )

        if self._compute_invitation_status(invitation, now) != "active":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Solo se pueden editar los permisos de invitaciones que siguen pendientes.",
            )

        if not ctx.membership.is_owner and invitation.can_manage_team:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Solo el propietario puede modificar una invitación con gestión de invitados.",
            )

        new_can_view = payload.can_view if payload.can_view is not None else invitation.can_view
        new_can_take = payload.can_take if payload.can_take is not None else invitation.can_take
        new_can_delete = (
            payload.can_delete if payload.can_delete is not None else invitation.can_delete
        )
        new_can_create = (
            payload.can_create if payload.can_create is not None else invitation.can_create
        )
        new_can_edit = payload.can_edit if payload.can_edit is not None else invitation.can_edit
        new_can_manage = (
            payload.can_manage_team
            if payload.can_manage_team is not None
            else invitation.can_manage_team
        )

        self._validate_permission_consistency(
            can_view=new_can_view,
            can_take=new_can_take,
            can_delete=new_can_delete,
            can_create=new_can_create,
            can_edit=new_can_edit,
            can_manage_team=new_can_manage,
        )

        self._enforce_grantable_permissions(
            actor=ctx.membership,
            can_view=new_can_view and not invitation.can_view,
            can_take=new_can_take and not invitation.can_take,
            can_delete=new_can_delete and not invitation.can_delete,
            can_create=new_can_create and not invitation.can_create,
            can_edit=new_can_edit and not invitation.can_edit,
            can_manage_team=new_can_manage and not invitation.can_manage_team,
        )

        if "label" in payload.model_fields_set:
            cleaned_label = (payload.label or "").strip()
            invitation.label = cleaned_label if cleaned_label else None

        invitation.can_view = new_can_view
        invitation.can_take = new_can_take
        invitation.can_delete = new_can_delete
        invitation.can_create = new_can_create
        invitation.can_edit = new_can_edit
        invitation.can_manage_team = new_can_manage

        self.audit.log(
            action="INVITATION_PERMISSIONS_UPDATED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="invitation",
            entity_id=invitation.id,
            details={
                "label": invitation.label,
                "can_view": invitation.can_view,
                "can_take": invitation.can_take,
                "can_delete": invitation.can_delete,
                "can_create": invitation.can_create,
                "can_edit": invitation.can_edit,
                "can_manage_team": invitation.can_manage_team,
            },
            ip_address=ip_address,
        )
        self.db.commit()
        return self._to_invitation_read(invitation, now)

    def preview_invitation(self, raw_token: str) -> InvitationPreviewResponse:
        invitation = self._get_valid_invitation(raw_token)
        existing_user = (
            self.users.get_by_email(invitation.invited_email)
            if invitation.invited_email
            else None
        )
        return InvitationPreviewResponse(
            store_name=invitation.tenant.name,
            invited_email=invitation.invited_email,
            invited_label=invitation.label,
            has_existing_account=existing_user is not None,
            expires_at=invitation.expires_at,
        )

    def accept_invitation_register(
        self,
        payload: AcceptInvitationRegisterRequest,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None,
    ) -> AuthResponse:
        invitation = self._get_valid_invitation(payload.token)
        normalized_email = payload.email.strip().lower()

        if invitation.invited_email and invitation.invited_email != normalized_email:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Esta invitación está asignada exclusivamente a otro correo electrónico.",
            )

        existing_user = self.users.get_by_email(normalized_email)
        if existing_user is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Ya tienes una cuenta con este correo. Introduce tu contraseña actual para entrar como invitado.",
            )

        user = self.users.create(
            email=normalized_email,
            password_hash=hash_password(payload.password),
            full_name=payload.full_name,
        )
        membership = self.tenants.create_member(
            tenant_id=invitation.tenant_id,
            user_id=user.id,
            can_view=invitation.can_view,
            can_take=invitation.can_take,
            can_delete=invitation.can_delete,
            can_create=invitation.can_create,
            can_edit=invitation.can_edit,
            can_manage_team=invitation.can_manage_team,
        )

        now = datetime.now(timezone.utc)
        invitation.uses_count += 1
        invitation.accepted_by_user_id = user.id
        invitation.accepted_at = now
        user.last_login_at = now

        tokens = self.auth_service._issue_tokens(
            user=user,
            tenant=invitation.tenant,
            ip_address=ip_address,
            user_agent=user_agent,
        )

        self.audit.log(
            action="INVITATION_ACCEPTED_REGISTER",
            tenant_id=invitation.tenant_id,
            user_id=user.id,
            entity_type="invitation",
            entity_id=invitation.id,
            ip_address=ip_address,
        )
        self.db.commit()
        return self.auth_service._build_auth_response(
            tokens=tokens,
            user=user,
            tenant=invitation.tenant,
            membership=membership,
        )

    def activate_invited_employee_by_email(
        self,
        payload: ActivateInvitedEmployeeRequest,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None,
    ) -> AuthResponse:
        """
        Permite a un invitado cuyo correo fue agregado por el propietario asignar su contraseña
        directamente desde la pantalla de acceso Email-First.
        """
        now = datetime.now(timezone.utc)
        normalized_email = payload.email.strip().lower()

        candidates = self.invitations.list_unrevoked_for_email(normalized_email)
        active_invites = [
            inv
            for inv in candidates
            if inv.tenant is not None
            and inv.tenant.is_active
            and self._compute_invitation_status(inv, now) == "active"
        ]
        if not active_invites:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=(
                    "No hay ninguna invitación pendiente para este correo. "
                    "Pide al propietario del espacio que te envíe una invitación en Invitados."
                ),
            )

        existing_user = self.users.get_by_email(normalized_email)
        if existing_user is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Ya tienes una cuenta con este correo. Inicia sesión para entrar al espacio.",
            )

        typed_name = (payload.full_name or "").strip()
        fallback_label = (active_invites[0].label or "").strip()
        final_name = (
            typed_name
            if len(typed_name) >= 2
            else fallback_label
            if len(fallback_label) >= 2
            else normalized_email.split("@")[0][:80]
        )

        user = self.users.create(
            email=normalized_email,
            password_hash=hash_password(payload.password),
            full_name=final_name,
        )
        user.last_login_at = now

        first_membership: Optional[TenantMember] = None
        first_tenant = active_invites[0].tenant

        for inv in active_invites:
            member = self.tenants.create_member(
                tenant_id=inv.tenant_id,
                user_id=user.id,
                can_view=inv.can_view,
                can_take=inv.can_take,
                can_delete=inv.can_delete,
                can_create=inv.can_create,
                can_edit=inv.can_edit,
                can_manage_team=inv.can_manage_team,
            )
            inv.uses_count += 1
            inv.accepted_by_user_id = user.id
            inv.accepted_at = now

            self.audit.log(
                action="EMPLOYEE_ACTIVATED_BY_EMAIL",
                tenant_id=inv.tenant_id,
                user_id=user.id,
                entity_type="invitation",
                entity_id=inv.id,
                ip_address=ip_address,
            )
            if first_membership is None:
                first_membership = member

        tokens = self.auth_service._issue_tokens(
            user=user,
            tenant=first_tenant,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        self.db.commit()
        return self.auth_service._build_auth_response(
            tokens=tokens,
            user=user,
            tenant=first_tenant,
            membership=first_membership,  # type: ignore[arg-type]
        )

    def accept_invitation_login(
        self,
        payload: AcceptInvitationLoginRequest,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None,
    ) -> AuthResponse:
        now = datetime.now(timezone.utc)
        normalized_email = payload.email.strip().lower()
        user = self.users.get_by_email(normalized_email)

        if user is None:
            verify_password(payload.password, DUMMY_PASSWORD_HASH)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Correo o contraseña incorrectos.",
            )

        if user.locked_until is not None and ensure_utc(user.locked_until) > now:
            raise HTTPException(
                status_code=status.HTTP_423_LOCKED,
                detail="Cuenta bloqueada temporalmente por seguridad. Intenta más tarde.",
            )

        if not verify_password(payload.password, user.password_hash):
            user.failed_login_attempts += 1
            if user.failed_login_attempts >= MAX_FAILED_LOGIN_ATTEMPTS:
                user.locked_until = now + timedelta(minutes=ACCOUNT_LOCKOUT_MINUTES)
                user.failed_login_attempts = 0
            self.db.commit()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Correo o contraseña incorrectos.",
            )

        if not user.is_active:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Tu cuenta está desactivada.",
            )

        invitation = self._get_valid_invitation(payload.token)
        if invitation.invited_email and invitation.invited_email != normalized_email:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Esta invitación está reservada para otro correo electrónico.",
            )

        existing_member = self.tenants.get_membership_any_status(
            tenant_id=invitation.tenant_id,
            user_id=user.id,
        )
        if existing_member is not None:
            if existing_member.is_active:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Ya tienes acceso activo a este espacio.",
                )
            existing_member.is_active = True
            existing_member.can_view = invitation.can_view
            existing_member.can_take = invitation.can_take
            existing_member.can_delete = invitation.can_delete
            existing_member.can_create = invitation.can_create
            existing_member.can_edit = invitation.can_edit
            existing_member.can_manage_team = invitation.can_manage_team
            membership = existing_member
        else:
            membership = self.tenants.create_member(
                tenant_id=invitation.tenant_id,
                user_id=user.id,
                can_view=invitation.can_view,
                can_take=invitation.can_take,
                can_delete=invitation.can_delete,
                can_create=invitation.can_create,
                can_edit=invitation.can_edit,
                can_manage_team=invitation.can_manage_team,
            )

        user.failed_login_attempts = 0
        user.locked_until = None
        user.last_login_at = now

        invitation.uses_count += 1
        invitation.accepted_by_user_id = user.id
        invitation.accepted_at = now

        tokens = self.auth_service._issue_tokens(
            user=user,
            tenant=invitation.tenant,
            ip_address=ip_address,
            user_agent=user_agent,
        )

        self.audit.log(
            action="INVITATION_ACCEPTED_EXISTING",
            tenant_id=invitation.tenant_id,
            user_id=user.id,
            entity_type="invitation",
            entity_id=invitation.id,
            ip_address=ip_address,
        )
        self.db.commit()
        return self.auth_service._build_auth_response(
            tokens=tokens,
            user=user,
            tenant=invitation.tenant,
            membership=membership,
        )

    def list_members(
        self,
        ctx: AuthContext,
        limit: int = 50,
        offset: int = 0,
    ) -> TeamMemberListResponse:
        members, total = self.tenants.list_members_for_tenant(
            tenant_id=ctx.tenant.id,
            limit=limit,
            offset=offset,
        )
        return TeamMemberListResponse(
            items=[TeamMemberRead.model_validate(m) for m in members],
            total=total,
            limit=limit,
            offset=offset,
            has_more=(offset + len(members)) < total,
        )

    def update_member_permissions(
        self,
        ctx: AuthContext,
        member_id: str,
        payload: UpdateMemberPermissionsRequest,
        ip_address: Optional[str] = None,
    ) -> TeamMemberRead:
        target = self.tenants.get_member_by_id_in_tenant(ctx.tenant.id, member_id)
        if target is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Invitado no encontrado en este espacio.",
            )

        if target.is_owner:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="No se pueden modificar ni desactivar los permisos del propietario del espacio.",
            )

        if target.user_id == ctx.user.id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No puedes modificar tus propios permisos.",
            )

        if not ctx.membership.is_owner and target.can_manage_team:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Solo el propietario puede modificar a otro gestor de invitados.",
            )

        new_can_view = payload.can_view if payload.can_view is not None else target.can_view
        new_can_take = payload.can_take if payload.can_take is not None else target.can_take
        new_can_delete = payload.can_delete if payload.can_delete is not None else target.can_delete
        new_can_create = payload.can_create if payload.can_create is not None else target.can_create
        new_can_edit = payload.can_edit if payload.can_edit is not None else target.can_edit
        new_can_manage = (
            payload.can_manage_team
            if payload.can_manage_team is not None
            else target.can_manage_team
        )

        self._validate_permission_consistency(
            can_view=new_can_view,
            can_take=new_can_take,
            can_delete=new_can_delete,
            can_create=new_can_create,
            can_edit=new_can_edit,
            can_manage_team=new_can_manage,
        )

        self._enforce_grantable_permissions(
            actor=ctx.membership,
            can_view=new_can_view and not target.can_view,
            can_take=new_can_take and not target.can_take,
            can_delete=new_can_delete and not target.can_delete,
            can_create=new_can_create and not target.can_create,
            can_edit=new_can_edit and not target.can_edit,
            can_manage_team=new_can_manage and not target.can_manage_team,
        )

        target.can_view = new_can_view
        target.can_take = new_can_take
        target.can_delete = new_can_delete
        target.can_create = new_can_create
        target.can_edit = new_can_edit
        target.can_manage_team = new_can_manage

        if payload.is_active is not None:
            target.is_active = payload.is_active
            if not target.is_active:
                self.refresh_tokens.revoke_all_for_membership(ctx.tenant.id, target.user_id)

        self.audit.log(
            action="MEMBER_PERMISSIONS_UPDATED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="tenant_member",
            entity_id=target.id,
            details={
                "target_user_id": target.user_id,
                "is_active": target.is_active,
                "can_view": target.can_view,
                "can_take": target.can_take,
                "can_delete": target.can_delete,
                "can_create": target.can_create,
                "can_edit": target.can_edit,
                "can_manage_team": target.can_manage_team,
            },
            ip_address=ip_address,
        )
        self.db.commit()
        return TeamMemberRead.model_validate(target)

    def remove_member(
        self,
        ctx: AuthContext,
        member_id: str,
        ip_address: Optional[str] = None,
    ) -> None:
        target = self.tenants.get_member_by_id_in_tenant(ctx.tenant.id, member_id)
        if target is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Invitado no encontrado en este espacio.",
            )

        if target.is_owner:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="El propietario del espacio no puede ser eliminado.",
            )

        if target.user_id == ctx.user.id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No puedes eliminarte a ti mismo.",
            )

        if not ctx.membership.is_owner and target.can_manage_team:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Solo el propietario puede eliminar a otro gestor de invitados.",
            )

        target_user_id = target.user_id
        self.refresh_tokens.revoke_all_for_membership(ctx.tenant.id, target_user_id)
        self.db.delete(target)

        self.audit.log(
            action="MEMBER_REMOVED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="tenant_member",
            entity_id=member_id,
            details={"removed_user_id": target_user_id},
            ip_address=ip_address,
        )
        self.db.commit()
