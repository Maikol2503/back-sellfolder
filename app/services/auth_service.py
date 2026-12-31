from datetime import datetime, timedelta, timezone
import secrets
from typing import Optional

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, resolve_member_scopes
from app.core.config import settings
from app.core.permissions import (
    legacy_flags_to_scopes,
    ordered_scopes,
    scopes_to_legacy_flags,
)
from app.core.security import (
    DUMMY_PASSWORD_HASH,
    create_access_token,
    ensure_utc,
    generate_opaque_token,
    hash_password,
    hash_token,
    needs_password_rehash,
    verify_password,
)
from app.models.tenant import Tenant
from app.models.tenant_member import TenantMember
from app.models.user import User
from app.repositories.audit_repository import AuditRepository
from app.repositories.email_verification_repository import EmailVerificationRepository
from app.repositories.invitation_repository import InvitationRepository
from app.repositories.rbac_repository import RbacRepository
from app.repositories.refresh_token_repository import RefreshTokenRepository
from app.repositories.tenant_repository import TenantRepository
from app.repositories.user_repository import UserRepository
from app.schemas.auth import (
    AuthResponse,
    CreateStoreRequest,
    EmailLookupResponse,
    GoogleAuthRequest,
    GoogleAuthResponse,
    LoginRequest,
    MembershipSummaryRead,
    MeResponse,
    PermissionsRead,
    RegisterCompleteWorkspaceRequest,
    RegisterOwnerRequest,
    RegisterResumeStatusResponse,
    RegisterStartRequest,
    RegisterStartResponse,
    RegisterVerifyCodeRequest,
    RegisterVerifyCodeResponse,
    TenantRead,
    TokenPairRead,
    UpdateProfileRequest,
    UserRead,
)
from app.services.email_service import send_registration_verification_email
from app.services.google_oauth_service import verify_google_oauth_payload

MAX_FAILED_LOGIN_ATTEMPTS = 5
ACCOUNT_LOCKOUT_MINUTES = 15
VERIFICATION_CODE_EXPIRE_MINUTES = 10
MAX_VERIFICATION_CODE_ATTEMPTS = 5
WORKSPACE_SETUP_EXPIRE_DAYS = 7


class AuthService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.users = UserRepository(db)
        self.tenants = TenantRepository(db)
        self.invitations = InvitationRepository(db)
        self.rbac = RbacRepository(db)
        self.refresh_tokens = RefreshTokenRepository(db)
        self.email_verifications = EmailVerificationRepository(db)
        self.audit = AuditRepository(db)

    def _issue_tokens(
        self,
        user: User,
        tenant: Tenant,
        ip_address: Optional[str],
        user_agent: Optional[str],
    ) -> TokenPairRead:
        access_token, expires_in = create_access_token(
            user_id=user.id,
            tenant_id=tenant.id,
        )
        raw_refresh, refresh_hash = generate_opaque_token()
        refresh_expires_at = datetime.now(timezone.utc) + timedelta(
            days=settings.effective_refresh_token_expire_days
        )

        self.refresh_tokens.create(
            user_id=user.id,
            tenant_id=tenant.id,
            token_hash=refresh_hash,
            expires_at=refresh_expires_at,
            ip_address=ip_address,
            user_agent=user_agent,
        )

        return TokenPairRead(
            access_token=access_token,
            refresh_token=raw_refresh,
            expires_in=expires_in,
        )

    def _build_permissions_read(self, membership: TenantMember) -> PermissionsRead:
        scopes = ordered_scopes(resolve_member_scopes(self.db, membership))
        if membership.is_owner:
            return PermissionsRead(
                is_owner=True,
                can_view=True,
                can_take=True,
                can_delete=True,
                can_create=True,
                can_edit=True,
                can_manage_team=True,
                scopes=scopes,
            )
        flags = scopes_to_legacy_flags(scopes)
        return PermissionsRead(
            is_owner=False,
            can_view=flags["can_view"],
            can_take=flags["can_take"],
            can_delete=flags["can_delete"],
            can_create=flags["can_create"],
            can_edit=flags["can_edit"],
            can_manage_team=flags["can_manage_team"],
            scopes=scopes,
        )

    def _resolve_invitation_scopes(self, inv) -> set[str]:
        bridge = self.rbac.get_invitation_permission_codes(inv.id)
        if bridge:
            return bridge
        return legacy_flags_to_scopes(
            can_view=inv.can_view,
            can_take=inv.can_take,
            can_delete=inv.can_delete,
            can_create=inv.can_create,
            can_edit=inv.can_edit,
            can_manage_team=inv.can_manage_team,
        )

    def _list_store_summaries(self, user_id: str) -> list[MembershipSummaryRead]:
        memberships = self.tenants.list_active_memberships_for_user(user_id)
        return [
            MembershipSummaryRead(
                tenant=TenantRead.model_validate(m.tenant),
                permissions=self._build_permissions_read(m),
            )
            for m in memberships
            if m.tenant is not None
        ]

    def _build_auth_response(
        self,
        tokens: TokenPairRead,
        user: User,
        tenant: Tenant,
        membership: TenantMember,
    ) -> AuthResponse:
        return AuthResponse(
            tokens=tokens,
            user=UserRead.model_validate(user),
            active_tenant=TenantRead.model_validate(tenant),
            permissions=self._build_permissions_read(membership),
            available_stores=self._list_store_summaries(user.id),
        )

    def lookup_email_flow(self, raw_email: str) -> EmailLookupResponse:
        """
        Flujo Email-First estilo Notion / Linear / Shopify:
        1) Si el correo ya tiene cuenta -> pide únicamente contraseña ('login').
        2) Si no tiene cuenta pero tiene invitación activa por correo -> muestra invitación ('invited').
        3) Si es correo nuevo sin invitación -> muestra creación de cuenta y tienda ('register').
        """
        now = datetime.now(timezone.utc)
        normalized = raw_email.strip().lower()

        existing = self.users.get_by_email(normalized)
        if existing is not None:
            return EmailLookupResponse(email=normalized, next_step="login")

        pending = self.invitations.list_unrevoked_for_email(normalized)
        active_invites = [
            inv
            for inv in pending
            if inv.tenant is not None
            and inv.tenant.is_active
            and (inv.max_uses is None or inv.max_uses <= 0 or inv.uses_count < inv.max_uses)
            and (inv.expires_at is None or ensure_utc(inv.expires_at) > now)
        ]
        if active_invites:
            store_names: list[str] = []
            for inv in active_invites:
                if inv.tenant.name not in store_names:
                    store_names.append(inv.tenant.name)
            suggested = (active_invites[0].label or "").strip() or None
            return EmailLookupResponse(
                email=normalized,
                next_step="invited",
                invited_store_names=store_names,
                suggested_name=suggested,
            )

        return EmailLookupResponse(email=normalized, next_step="register")

    def _claim_pending_email_invitations_for_user(self, user: User, now: datetime) -> None:
        """Vincula automáticamente invitaciones pendientes por correo al iniciar sesión."""
        pending = self.invitations.list_unrevoked_for_email(user.email)
        for inv in pending:
            if inv.tenant is None or not inv.tenant.is_active:
                continue
            if inv.max_uses is not None and inv.max_uses > 0 and inv.uses_count >= inv.max_uses:
                continue
            if inv.expires_at is not None and ensure_utc(inv.expires_at) <= now:
                continue

            existing_member = self.tenants.get_membership_any_status(
                tenant_id=inv.tenant_id,
                user_id=user.id,
            )
            inv_scopes = self._resolve_invitation_scopes(inv)
            inv_flags = scopes_to_legacy_flags(inv_scopes)
            if existing_member is None:
                self.tenants.create_member(
                    tenant_id=inv.tenant_id,
                    user_id=user.id,
                    scopes=inv_scopes,
                )
                inv.uses_count += 1
                inv.accepted_by_user_id = user.id
                inv.accepted_at = now
            elif not existing_member.is_active:
                existing_member.is_active = True
                existing_member.can_view = inv_flags["can_view"]
                existing_member.can_take = inv_flags["can_take"]
                existing_member.can_delete = inv_flags["can_delete"]
                existing_member.can_create = inv_flags["can_create"]
                existing_member.can_edit = inv_flags["can_edit"]
                existing_member.can_manage_team = inv_flags["can_manage_team"]
                self.rbac.seed_global_permissions()
                self.rbac.set_member_permissions(existing_member.id, inv_scopes)
                inv.uses_count += 1
                inv.accepted_by_user_id = user.id
                inv.accepted_at = now

    def register_owner(
        self,
        payload: RegisterOwnerRequest,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None,
    ) -> AuthResponse:
        now = datetime.now(timezone.utc)
        existing = self.users.get_by_email(payload.email)

        if existing is not None:
            # Permite que un empleado que ya tenía cuenta con su correo personal cree también
            # su propia tienda independiente como Dueño demostrando su contraseña actual
            if existing.locked_until is not None and ensure_utc(existing.locked_until) > now:
                raise HTTPException(
                    status_code=status.HTTP_423_LOCKED,
                    detail="Cuenta bloqueada temporalmente por demasiados intentos fallidos. Intenta en unos minutos.",
                )
            if not verify_password(payload.password, existing.password_hash):
                existing.failed_login_attempts += 1
                if existing.failed_login_attempts >= MAX_FAILED_LOGIN_ATTEMPTS:
                    existing.locked_until = now + timedelta(minutes=ACCOUNT_LOCKOUT_MINUTES)
                    existing.failed_login_attempts = 0
                self.db.commit()
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        "Ya existe una cuenta con este correo. Si quieres crear tu propio espacio "
                        "con este mismo correo, introduce tu contraseña actual o inicia sesión."
                    ),
                )
            if not existing.is_active:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Tu cuenta está desactivada.",
                )
            existing.failed_login_attempts = 0
            existing.locked_until = None
            existing.last_login_at = now
            user = existing
        else:
            pwd_hash = hash_password(payload.password)
            user = self.users.create(
                email=payload.email,
                password_hash=pwd_hash,
                full_name=payload.full_name,
            )

        tenant, membership = self.tenants.create_tenant_with_owner(
            name=payload.store_name,
            owner_id=user.id,
        )
        tokens = self._issue_tokens(
            user=user,
            tenant=tenant,
            ip_address=ip_address,
            user_agent=user_agent,
        )

        self.audit.log(
            action="REGISTER_OWNER",
            tenant_id=tenant.id,
            user_id=user.id,
            entity_type="tenant",
            entity_id=tenant.id,
            details={"store_name": tenant.name},
            ip_address=ip_address,
        )

        self.db.commit()
        return self._build_auth_response(tokens, user, tenant, membership)

    def _issue_workspace_setup_token_for_user(self, user: User, now: datetime) -> str:
        raw_setup, setup_hash = generate_opaque_token()
        self.email_verifications.create(
            email=user.email,
            full_name=user.full_name,
            password_hash=user.password_hash,
            code_hash=hash_token("verified"),
            expires_at=now,
            verified_at=now,
            setup_token_hash=setup_hash,
            setup_expires_at=now + timedelta(days=WORKSPACE_SETUP_EXPIRE_DAYS),
        )
        return raw_setup

    def start_registration(
        self,
        payload: RegisterStartRequest,
        ip_address: Optional[str] = None,
    ) -> RegisterStartResponse:
        now = datetime.now(timezone.utc)
        normalized_email = payload.email.strip().lower()
        full_name = f"{payload.first_name.strip()} {payload.last_name.strip()}".strip()
        existing = self.users.get_by_email(normalized_email)

        if existing is not None:
            if existing.locked_until is not None and ensure_utc(existing.locked_until) > now:
                raise HTTPException(
                    status_code=status.HTTP_423_LOCKED,
                    detail="Cuenta bloqueada temporalmente por demasiados intentos fallidos. Intenta en unos minutos.",
                )
            if not verify_password(payload.password, existing.password_hash):
                existing.failed_login_attempts += 1
                if existing.failed_login_attempts >= MAX_FAILED_LOGIN_ATTEMPTS:
                    existing.locked_until = now + timedelta(minutes=ACCOUNT_LOCKOUT_MINUTES)
                    existing.failed_login_attempts = 0
                self.db.commit()
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        "Ya existe una cuenta con este correo. Si es tuya, inicia sesión "
                        "o introduce tu contraseña actual para crear un espacio nuevo."
                    ),
                )
            if not existing.is_active:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Tu cuenta está desactivada.",
                )
            existing.failed_login_attempts = 0
            existing.locked_until = None

            # Si ya había verificado su correo antes pero se salió sin poner nombre a su espacio, retoma directo
            memberships = self.tenants.list_active_memberships_for_user(existing.id)
            if not memberships:
                raw_setup = self._issue_workspace_setup_token_for_user(existing, now)
                self.db.commit()
                first_part = existing.full_name.split()[0] if existing.full_name.strip() else payload.first_name
                return RegisterStartResponse(
                    status="needs_workspace",
                    email=existing.email,
                    full_name=existing.full_name,
                    expires_in_seconds=0,
                    setup_token=raw_setup,
                    suggested_store_name=first_part,
                )
            pwd_hash = existing.password_hash
        else:
            pwd_hash = hash_password(payload.password)

        raw_code = f"{secrets.randbelow(1_000_000):06d}"
        expires_at = now + timedelta(minutes=VERIFICATION_CODE_EXPIRE_MINUTES)
        self.email_verifications.create(
            email=normalized_email,
            full_name=full_name,
            password_hash=pwd_hash,
            code_hash=hash_token(raw_code),
            expires_at=expires_at,
        )

        delivery = send_registration_verification_email(
            to_email=normalized_email,
            first_name=payload.first_name.strip(),
            code=raw_code,
            expires_minutes=VERIFICATION_CODE_EXPIRE_MINUTES,
        )
        if not delivery.sent and not (
            settings.ENVIRONMENT == "development" and delivery.provider == "unconfigured"
        ):
            self.db.rollback()
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="No se pudo enviar el código de verificación a tu correo. Inténtalo de nuevo.",
            )

        self.audit.log(
            action="REGISTER_CODE_SENT",
            details={"email": normalized_email},
            ip_address=ip_address,
        )
        self.db.commit()
        return RegisterStartResponse(
            status="code_sent",
            email=normalized_email,
            full_name=full_name,
            expires_in_seconds=VERIFICATION_CODE_EXPIRE_MINUTES * 60,
        )

    def verify_registration_code(
        self,
        payload: RegisterVerifyCodeRequest,
        ip_address: Optional[str] = None,
    ) -> RegisterVerifyCodeResponse:
        now = datetime.now(timezone.utc)
        normalized_email = payload.email.strip().lower()
        record = self.email_verifications.get_latest_pending_code_for_email(normalized_email)

        if record is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="No hay ningún código pendiente para este correo. Solicita uno nuevo.",
            )

        if ensure_utc(record.expires_at) <= now:
            raise HTTPException(
                status_code=status.HTTP_410_GONE,
                detail="El código ha expirado. Pulsa 'Reenviar código' para recibir uno nuevo.",
            )

        if record.attempts >= MAX_VERIFICATION_CODE_ATTEMPTS:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Demasiados intentos incorrectos. Solicita un nuevo código.",
            )

        incoming_hash = hash_token(payload.code)
        if not secrets.compare_digest(incoming_hash, record.code_hash):
            record.attempts += 1
            self.db.commit()
            remaining = max(0, MAX_VERIFICATION_CODE_ATTEMPTS - record.attempts)
            if remaining == 0:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Superaste los intentos permitidos. Solicita un nuevo código.",
                )
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Código incorrecto. Te quedan {remaining} intento(s).",
            )

        # Código válido: crear la cuenta del usuario de inmediato (aún sin espacio) para que si cierra
        # la ventana pueda retomar directamente en "Ponle nombre a tu espacio de trabajo"
        user = self.users.get_by_email(normalized_email)
        if user is None:
            user = self.users.create(
                email=normalized_email,
                password_hash=record.password_hash,
                full_name=record.full_name,
            )

        raw_setup, setup_hash = generate_opaque_token()
        record.verified_at = now
        record.setup_token_hash = setup_hash
        record.setup_expires_at = now + timedelta(days=WORKSPACE_SETUP_EXPIRE_DAYS)

        self.audit.log(
            action="REGISTER_EMAIL_VERIFIED",
            user_id=user.id,
            details={"email": user.email},
            ip_address=ip_address,
        )
        self.db.commit()
        suggested = user.full_name.split()[0] if user.full_name.strip() else ""
        return RegisterVerifyCodeResponse(
            setup_token=raw_setup,
            email=user.email,
            full_name=user.full_name,
            suggested_store_name=suggested or None,
        )

    def get_registration_resume_status(self, raw_setup_token: str) -> RegisterResumeStatusResponse:
        now = datetime.now(timezone.utc)
        token_hash = hash_token(raw_setup_token.strip())
        record = self.email_verifications.get_by_setup_token_hash(token_hash)
        if record is None or record.setup_expires_at is None or ensure_utc(record.setup_expires_at) <= now:
            return RegisterResumeStatusResponse(valid=False)

        user = self.users.get_by_email(record.email)
        if user is None or not user.is_active:
            return RegisterResumeStatusResponse(valid=False)

        suggested = user.full_name.split()[0] if user.full_name.strip() else ""
        return RegisterResumeStatusResponse(
            valid=True,
            email=user.email,
            full_name=user.full_name,
            suggested_store_name=suggested or None,
        )

    def complete_registration_workspace(
        self,
        payload: RegisterCompleteWorkspaceRequest,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None,
    ) -> AuthResponse:
        now = datetime.now(timezone.utc)
        token_hash = hash_token(payload.setup_token.strip())
        record = self.email_verifications.get_by_setup_token_hash(token_hash)
        if record is None or record.setup_expires_at is None or ensure_utc(record.setup_expires_at) <= now:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Tu sesión de creación de espacio caducó. Inicia sesión con tu correo y contraseña para continuar.",
            )

        user = self.users.get_by_email(record.email)
        if user is None:
            user = self.users.create(
                email=record.email,
                password_hash=record.password_hash,
                full_name=record.full_name,
            )
        elif not user.is_active:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Tu cuenta está desactivada.",
            )

        record.completed_at = now
        self.email_verifications.mark_all_completed_for_email(record.email, now)
        user.last_login_at = now
        self._claim_pending_email_invitations_for_user(user, now)

        tenant, membership = self.tenants.create_tenant_with_owner(
            name=payload.store_name,
            owner_id=user.id,
        )
        tokens = self._issue_tokens(
            user=user,
            tenant=tenant,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        self.audit.log(
            action="REGISTER_OWNER",
            tenant_id=tenant.id,
            user_id=user.id,
            entity_type="tenant",
            entity_id=tenant.id,
            details={"store_name": tenant.name},
            ip_address=ip_address,
        )
        self.db.commit()
        return self._build_auth_response(tokens, user, tenant, membership)

    def create_own_store(
        self,
        ctx: AuthContext,
        payload: CreateStoreRequest,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None,
    ) -> AuthResponse:
        """Permite a cualquier usuario autenticado (ej. un empleado) abrir su propia tienda aislada."""
        tenant, membership = self.tenants.create_tenant_with_owner(
            name=payload.store_name,
            owner_id=ctx.user.id,
        )
        tokens = self._issue_tokens(
            user=ctx.user,
            tenant=tenant,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        self.audit.log(
            action="CREATE_OWN_STORE",
            tenant_id=tenant.id,
            user_id=ctx.user.id,
            entity_type="tenant",
            entity_id=tenant.id,
            details={"store_name": tenant.name},
            ip_address=ip_address,
        )
        self.db.commit()
        return self._build_auth_response(tokens, ctx.user, tenant, membership)

    def login(
        self,
        payload: LoginRequest,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None,
    ) -> AuthResponse:
        now = datetime.now(timezone.utc)
        user = self.users.get_by_email(payload.email)

        if user is None:
            # Ejecuta Argon2 contra un hash señuelo para igualar tiempos de respuesta
            verify_password(payload.password, DUMMY_PASSWORD_HASH)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Correo o contraseña incorrectos.",
            )

        if user.locked_until is not None and ensure_utc(user.locked_until) > now:
            self.audit.log(
                action="LOGIN_BLOCKED_LOCKOUT",
                user_id=user.id,
                ip_address=ip_address,
            )
            self.db.commit()
            raise HTTPException(
                status_code=status.HTTP_423_LOCKED,
                detail="Cuenta bloqueada temporalmente por demasiados intentos fallidos. Intenta en unos minutos.",
            )

        if not verify_password(payload.password, user.password_hash):
            user.failed_login_attempts += 1
            if user.failed_login_attempts >= MAX_FAILED_LOGIN_ATTEMPTS:
                user.locked_until = now + timedelta(minutes=ACCOUNT_LOCKOUT_MINUTES)
                user.failed_login_attempts = 0
                self.audit.log(
                    action="ACCOUNT_LOCKED",
                    user_id=user.id,
                    details={"lockout_minutes": ACCOUNT_LOCKOUT_MINUTES},
                    ip_address=ip_address,
                )
            else:
                self.audit.log(
                    action="LOGIN_FAILED",
                    user_id=user.id,
                    details={"attempts": user.failed_login_attempts},
                    ip_address=ip_address,
                )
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

        # Si los parámetros de Argon2 se actualizan en el futuro, re-hashea de forma transparente
        if needs_password_rehash(user.password_hash):
            user.password_hash = hash_password(payload.password)

        user.failed_login_attempts = 0
        user.locked_until = None
        user.last_login_at = now

        self._claim_pending_email_invitations_for_user(user, now)
        memberships = self.tenants.list_active_memberships_for_user(user.id)
        if not memberships:
            raw_setup = self._issue_workspace_setup_token_for_user(user, now)
            self.db.commit()
            suggested = user.full_name.split()[0] if user.full_name.strip() else ""
            raise HTTPException(
                status_code=status.HTTP_428_PRECONDITION_REQUIRED,
                detail={
                    "code": "NEEDS_WORKSPACE_SETUP",
                    "message": "Tu cuenta está verificada. Ponle un nombre a tu espacio de trabajo para entrar.",
                    "setup_token": raw_setup,
                    "email": user.email,
                    "full_name": user.full_name,
                    "suggested_store_name": suggested or None,
                },
            )

        selected_membership: Optional[TenantMember] = None
        if payload.tenant_id:
            selected_membership = next(
                (m for m in memberships if m.tenant_id == payload.tenant_id),
                None,
            )
            if selected_membership is None:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="No tienes acceso al espacio solicitado.",
                )
        else:
            selected_membership = memberships[0]

        tenant = selected_membership.tenant
        tokens = self._issue_tokens(
            user=user,
            tenant=tenant,
            ip_address=ip_address,
            user_agent=user_agent,
        )

        self.audit.log(
            action="LOGIN_SUCCESS",
            tenant_id=tenant.id,
            user_id=user.id,
            ip_address=ip_address,
        )

        self.db.commit()
        return self._build_auth_response(tokens, user, tenant, selected_membership)

    def refresh_session(
        self,
        raw_refresh_token: str,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None,
    ) -> AuthResponse:
        now = datetime.now(timezone.utc)
        incoming_hash = hash_token(raw_refresh_token)
        stored = self.refresh_tokens.get_by_hash(incoming_hash)

        if stored is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Refresh token inválido.",
            )

        if stored.revoked_at is not None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="La sesión fue cerrada. Inicia sesión nuevamente.",
            )

        if ensure_utc(stored.expires_at) <= now:
            stored.revoked_at = now
            self.db.commit()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="La sesión ha expirado. Inicia sesión nuevamente.",
            )

        user = self.users.get_by_id(stored.user_id)
        if user is None or not user.is_active:
            stored.revoked_at = now
            self.db.commit()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Usuario inactivo.",
            )

        membership = self.tenants.get_active_membership(
            tenant_id=stored.tenant_id,
            user_id=user.id,
        )
        if membership is None or membership.tenant is None or not membership.tenant.is_active:
            # Si perdió acceso a ese espacio pero sigue teniendo otros espacios activos, cambia automáticamente
            fallback_memberships = [
                m
                for m in self.tenants.list_active_memberships_for_user(user.id)
                if m.tenant is not None and m.tenant.is_active
            ]
            if not fallback_memberships:
                stored.revoked_at = now
                self.db.commit()
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Tu acceso a este espacio ya no está activo.",
                )
            membership = fallback_memberships[0]
            stored.tenant_id = membership.tenant.id

        # Renovación deslizante e idempotente: mantiene el mismo refresh_token activo hasta logout explícito,
        # evitando cierres de sesión por cortes de red en móvil, peticiones concurrentes o múltiples pestañas.
        access_token, expires_in = create_access_token(
            user_id=user.id,
            tenant_id=membership.tenant.id,
        )
        stored.expires_at = now + timedelta(days=settings.effective_refresh_token_expire_days)
        if ip_address:
            stored.ip_address = ip_address
        if user_agent:
            stored.user_agent = user_agent[:255]

        self.db.commit()

        tokens = TokenPairRead(
            access_token=access_token,
            refresh_token=raw_refresh_token,
            expires_in=expires_in,
        )
        return self._build_auth_response(tokens, user, membership.tenant, membership)

    def logout(self, raw_refresh_token: str, ip_address: Optional[str] = None) -> None:
        incoming_hash = hash_token(raw_refresh_token)
        stored = self.refresh_tokens.get_by_hash(incoming_hash)
        if stored is not None and stored.revoked_at is None:
            stored.revoked_at = datetime.now(timezone.utc)
            self.audit.log(
                action="LOGOUT",
                tenant_id=stored.tenant_id,
                user_id=stored.user_id,
                ip_address=ip_address,
            )
            self.db.commit()

    def logout_all(self, ctx: AuthContext, ip_address: Optional[str] = None) -> None:
        self.refresh_tokens.revoke_all_for_user(ctx.user.id)
        self.audit.log(
            action="LOGOUT_ALL_DEVICES",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            ip_address=ip_address,
        )
        self.db.commit()

    def switch_tenant(
        self,
        ctx: AuthContext,
        target_tenant_id: str,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None,
    ) -> AuthResponse:
        membership = self.tenants.get_active_membership(
            tenant_id=target_tenant_id,
            user_id=ctx.user.id,
        )
        if membership is None or membership.tenant is None or not membership.tenant.is_active:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="No perteneces al espacio solicitado.",
            )

        tokens = self._issue_tokens(
            user=ctx.user,
            tenant=membership.tenant,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        self.audit.log(
            action="SWITCH_TENANT",
            tenant_id=membership.tenant.id,
            user_id=ctx.user.id,
            ip_address=ip_address,
        )
        self.db.commit()
        return self._build_auth_response(tokens, ctx.user, membership.tenant, membership)

    def get_me(self, ctx: AuthContext) -> MeResponse:
        return MeResponse(
            user=UserRead.model_validate(ctx.user),
            active_tenant=TenantRead.model_validate(ctx.tenant),
            permissions=self._build_permissions_read(ctx.membership),
            available_stores=self._list_store_summaries(ctx.user.id),
        )

    def update_profile(
        self,
        ctx: AuthContext,
        payload: UpdateProfileRequest,
        ip_address: Optional[str] = None,
    ) -> MeResponse:
        previous_name = ctx.user.full_name
        ctx.user.full_name = payload.full_name
        if previous_name != payload.full_name:
            self.audit.log(
                action="USER_PROFILE_UPDATED",
                tenant_id=ctx.tenant.id,
                user_id=ctx.user.id,
                entity_type="user",
                entity_id=ctx.user.id,
                details={
                    "previous_full_name": previous_name,
                    "full_name": payload.full_name,
                },
                ip_address=ip_address,
            )
        self.db.commit()
        self.db.refresh(ctx.user)
        return self.get_me(ctx)

    def authenticate_with_google(
        self,
        payload: GoogleAuthRequest,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None,
    ) -> GoogleAuthResponse:
        """
        Inicio de sesión y registro unificado con Google OAuth2:
        - Si el correo ya existe -> inicia sesión (y reclama invitaciones pendientes).
        - Si es correo nuevo con invitación activa -> crea usuario y entra directo como Invitado en 1 clic.
        - Si es correo nuevo sin invitación -> solicita el nombre del espacio ('needs_workspace') y lo crea como Propietario.
        """
        profile = verify_google_oauth_payload(
            access_token=payload.access_token,
            id_token=payload.id_token,
        )
        now = datetime.now(timezone.utc)

        cleaned_store = (payload.store_name or "").strip()
        if payload.store_name is not None and 0 < len(cleaned_store) < 2:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="El nombre del espacio debe tener al menos 2 caracteres.",
            )

        inv = None
        if payload.invite_token and payload.invite_token.strip():
            inv = self.invitations.get_by_hash(hash_token(payload.invite_token.strip()))
            if inv is None or inv.tenant is None or not inv.tenant.is_active:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="La invitación no es válida.",
                )
            if inv.revoked_at is not None:
                raise HTTPException(
                    status_code=status.HTTP_410_GONE,
                    detail="Esta invitación fue cancelada por el propietario del espacio.",
                )
            if inv.max_uses is not None and inv.max_uses > 0 and inv.uses_count >= inv.max_uses:
                raise HTTPException(
                    status_code=status.HTTP_410_GONE,
                    detail="Esta invitación ya fue aceptada. Inicia sesión normalmente.",
                )
            if inv.expires_at is not None and ensure_utc(inv.expires_at) <= now:
                raise HTTPException(
                    status_code=status.HTTP_410_GONE,
                    detail="Esta invitación ha caducado.",
                )
            if inv.invited_email and inv.invited_email != profile.email:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Esta invitación fue enviada a {inv.invited_email}. Selecciona esa cuenta de Google.",
                )

        user = self.users.get_by_email(profile.email)
        if user is not None:
            if user.locked_until is not None and ensure_utc(user.locked_until) > now:
                raise HTTPException(
                    status_code=status.HTTP_423_LOCKED,
                    detail="Cuenta bloqueada temporalmente por seguridad. Intenta en unos minutos.",
                )
            if not user.is_active:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Tu cuenta está desactivada.",
                )
            user.failed_login_attempts = 0
            user.locked_until = None
            user.last_login_at = now

        # Caso A: Invitación directa desde enlace de correo (/invite/:token)
        if inv is not None:
            if user is None:
                guest_name = profile.full_name or (inv.label or "").strip() or profile.email.split("@")[0]
                user = self.users.create(
                    email=profile.email,
                    password_hash=hash_password(secrets.token_urlsafe(48)),
                    full_name=guest_name[:120],
                )
                user.last_login_at = now

            existing_member = self.tenants.get_membership_any_status(inv.tenant_id, user.id)
            inv_scopes = self._resolve_invitation_scopes(inv)
            inv_flags = scopes_to_legacy_flags(inv_scopes)
            if existing_member is None:
                membership = self.tenants.create_member(
                    tenant_id=inv.tenant_id,
                    user_id=user.id,
                    scopes=inv_scopes,
                )
                inv.uses_count += 1
                inv.accepted_by_user_id = user.id
                inv.accepted_at = now
            elif not existing_member.is_active:
                existing_member.is_active = True
                existing_member.can_view = inv_flags["can_view"]
                existing_member.can_take = inv_flags["can_take"]
                existing_member.can_delete = inv_flags["can_delete"]
                existing_member.can_create = inv_flags["can_create"]
                existing_member.can_edit = inv_flags["can_edit"]
                existing_member.can_manage_team = inv_flags["can_manage_team"]
                self.rbac.seed_global_permissions()
                self.rbac.set_member_permissions(existing_member.id, inv_scopes)
                inv.uses_count += 1
                inv.accepted_by_user_id = user.id
                inv.accepted_at = now
                membership = existing_member
            else:
                membership = existing_member

            self._claim_pending_email_invitations_for_user(user, now)
            tokens = self._issue_tokens(
                user=user,
                tenant=inv.tenant,
                ip_address=ip_address,
                user_agent=user_agent,
            )
            self.audit.log(
                action="INVITATION_ACCEPTED_GOOGLE",
                tenant_id=inv.tenant_id,
                user_id=user.id,
                entity_type="invitation",
                entity_id=inv.id,
                ip_address=ip_address,
            )
            self.db.commit()
            return GoogleAuthResponse(
                status="authenticated",
                auth=self._build_auth_response(tokens, user, inv.tenant, membership),
            )

        # Caso B: Usuario ya registrado en SellFolder
        if user is not None:
            self._claim_pending_email_invitations_for_user(user, now)
            memberships = self.tenants.list_active_memberships_for_user(user.id)
            if memberships:
                selected = memberships[0]
                tokens = self._issue_tokens(
                    user=user,
                    tenant=selected.tenant,
                    ip_address=ip_address,
                    user_agent=user_agent,
                )
                self.audit.log(
                    action="GOOGLE_LOGIN_SUCCESS",
                    tenant_id=selected.tenant.id,
                    user_id=user.id,
                    ip_address=ip_address,
                )
                self.db.commit()
                return GoogleAuthResponse(
                    status="authenticated",
                    auth=self._build_auth_response(tokens, user, selected.tenant, selected),
                )

            if len(cleaned_store) >= 2:
                tenant, membership = self.tenants.create_tenant_with_owner(
                    name=cleaned_store,
                    owner_id=user.id,
                )
                tokens = self._issue_tokens(
                    user=user,
                    tenant=tenant,
                    ip_address=ip_address,
                    user_agent=user_agent,
                )
                self.audit.log(
                    action="GOOGLE_REGISTER_OWNER",
                    tenant_id=tenant.id,
                    user_id=user.id,
                    entity_type="tenant",
                    entity_id=tenant.id,
                    details={"store_name": tenant.name},
                    ip_address=ip_address,
                )
                self.db.commit()
                return GoogleAuthResponse(
                    status="authenticated",
                    auth=self._build_auth_response(tokens, user, tenant, membership),
                )

            suggested_name = user.full_name.strip()[:80] or None
            return GoogleAuthResponse(
                status="needs_workspace",
                google_email=profile.email,
                google_name=user.full_name,
                suggested_store_name=suggested_name,
            )

        # Caso C: Correo nuevo en SellFolder -> comprobar si tiene invitación pendiente por correo
        pending = self.invitations.list_unrevoked_for_email(profile.email)
        active_invites = [
            i
            for i in pending
            if i.tenant is not None
            and i.tenant.is_active
            and (i.max_uses is None or i.max_uses <= 0 or i.uses_count < i.max_uses)
            and (i.expires_at is None or ensure_utc(i.expires_at) > now)
        ]
        if active_invites and len(cleaned_store) < 2:
            guest_name = (
                profile.full_name
                or (active_invites[0].label or "").strip()
                or profile.email.split("@")[0]
            )
            user = self.users.create(
                email=profile.email,
                password_hash=hash_password(secrets.token_urlsafe(48)),
                full_name=guest_name[:120],
            )
            user.last_login_at = now
            self._claim_pending_email_invitations_for_user(user, now)
            memberships = self.tenants.list_active_memberships_for_user(user.id)
            selected = memberships[0]
            tokens = self._issue_tokens(
                user=user,
                tenant=selected.tenant,
                ip_address=ip_address,
                user_agent=user_agent,
            )
            self.audit.log(
                action="INVITATION_ACCEPTED_GOOGLE",
                tenant_id=selected.tenant.id,
                user_id=user.id,
                ip_address=ip_address,
            )
            self.db.commit()
            return GoogleAuthResponse(
                status="authenticated",
                auth=self._build_auth_response(tokens, user, selected.tenant, selected),
            )

        if len(cleaned_store) >= 2:
            user = self.users.create(
                email=profile.email,
                password_hash=hash_password(secrets.token_urlsafe(48)),
                full_name=profile.full_name[:120],
            )
            user.last_login_at = now
            self._claim_pending_email_invitations_for_user(user, now)
            tenant, membership = self.tenants.create_tenant_with_owner(
                name=cleaned_store,
                owner_id=user.id,
            )
            tokens = self._issue_tokens(
                user=user,
                tenant=tenant,
                ip_address=ip_address,
                user_agent=user_agent,
            )
            self.audit.log(
                action="GOOGLE_REGISTER_OWNER",
                tenant_id=tenant.id,
                user_id=user.id,
                entity_type="tenant",
                entity_id=tenant.id,
                details={"store_name": tenant.name},
                ip_address=ip_address,
            )
            self.db.commit()
            return GoogleAuthResponse(
                status="authenticated",
                auth=self._build_auth_response(tokens, user, tenant, membership),
            )

        suggested_name = profile.full_name.strip()[:80] or None
        return GoogleAuthResponse(
            status="needs_workspace",
            google_email=profile.email,
            google_name=profile.full_name,
            suggested_store_name=suggested_name,
        )
