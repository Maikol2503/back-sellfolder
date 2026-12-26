from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, get_current_context
from app.core.config import settings
from app.core.rate_limit import get_client_ip, rate_limit
from app.db.session import get_db
from app.schemas.auth import (
    AuthResponse,
    CreateStoreRequest,
    EmailLookupRequest,
    EmailLookupResponse,
    GoogleAuthRequest,
    GoogleAuthResponse,
    GoogleOAuthConfigResponse,
    LoginRequest,
    LogoutRequest,
    MeResponse,
    RefreshTokenRequest,
    RegisterOwnerRequest,
    SwitchTenantRequest,
)
from app.services.auth_service import AuthService

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post(
    "/lookup-email",
    response_model=EmailLookupResponse,
    dependencies=[Depends(rate_limit(limit=15, window_seconds=60, scope="auth_lookup"))],
)
def lookup_email_flow(
    payload: EmailLookupRequest,
    db: Session = Depends(get_db),
) -> EmailLookupResponse:
    """Resuelve automáticamente el paso siguiente tras ingresar el correo (login, invitación o registro)."""
    return AuthService(db).lookup_email_flow(payload.email)


@router.post(
    "/register",
    response_model=AuthResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit(limit=5, window_seconds=60, scope="auth_register"))],
)
def register_owner(
    payload: RegisterOwnerRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> AuthResponse:
    """Registra un nuevo dueño junto con su tienda multitenant aislada."""
    return AuthService(db).register_owner(
        payload=payload,
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )


@router.post(
    "/login",
    response_model=AuthResponse,
    dependencies=[Depends(rate_limit(limit=10, window_seconds=60, scope="auth_login"))],
)
def login(
    payload: LoginRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> AuthResponse:
    """Inicia sesión con correo y contraseña, devolviendo Access JWT + Refresh Token."""
    return AuthService(db).login(
        payload=payload,
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )


@router.post(
    "/refresh",
    response_model=AuthResponse,
    dependencies=[Depends(rate_limit(limit=20, window_seconds=60, scope="auth_refresh"))],
)
def refresh_tokens(
    payload: RefreshTokenRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> AuthResponse:
    """Rota el Refresh Token y entrega un nuevo par de tokens."""
    return AuthService(db).refresh_session(
        raw_refresh_token=payload.refresh_token,
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(
    payload: LogoutRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> Response:
    """Revoca el Refresh Token de la sesión actual."""
    AuthService(db).logout(
        raw_refresh_token=payload.refresh_token,
        ip_address=get_client_ip(request),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/logout-all", status_code=status.HTTP_204_NO_CONTENT)
def logout_all_devices(
    request: Request,
    ctx: AuthContext = Depends(get_current_context),
    db: Session = Depends(get_db),
) -> Response:
    """Cierra sesión en todos los dispositivos del usuario autenticado."""
    AuthService(db).logout_all(
        ctx=ctx,
        ip_address=get_client_ip(request),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/switch-tenant", response_model=AuthResponse)
def switch_tenant(
    payload: SwitchTenantRequest,
    request: Request,
    ctx: AuthContext = Depends(get_current_context),
    db: Session = Depends(get_db),
) -> AuthResponse:
    """Permite cambiar de tienda activa si el usuario pertenece a más de una."""
    return AuthService(db).switch_tenant(
        ctx=ctx,
        target_tenant_id=payload.tenant_id,
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )


@router.post(
    "/create-store",
    response_model=AuthResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit(limit=5, window_seconds=60, scope="auth_create_store"))],
)
def create_own_store(
    payload: CreateStoreRequest,
    request: Request,
    ctx: AuthContext = Depends(get_current_context),
    db: Session = Depends(get_db),
) -> AuthResponse:
    """Permite a un usuario ya autenticado abrir su propia tienda independiente como dueño."""
    return AuthService(db).create_own_store(
        ctx=ctx,
        payload=payload,
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )


@router.get("/google/config", response_model=GoogleOAuthConfigResponse)
def get_google_oauth_config() -> GoogleOAuthConfigResponse:
    """Devuelve el Client ID público de Google OAuth 2.0 si está habilitado en el servidor."""
    cid = (settings.GOOGLE_CLIENT_ID or "").strip() or None
    return GoogleOAuthConfigResponse(
        enabled=cid is not None,
        client_id=cid,
    )


@router.post(
    "/google",
    response_model=GoogleAuthResponse,
    dependencies=[Depends(rate_limit(limit=15, window_seconds=60, scope="auth_google"))],
)
def authenticate_with_google(
    payload: GoogleAuthRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> GoogleAuthResponse:
    """Inicia sesión o registra automáticamente una cuenta usando Google OAuth 2.0."""
    return AuthService(db).authenticate_with_google(
        payload=payload,
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )


@router.get("/me", response_model=MeResponse)
def get_me(
    ctx: AuthContext = Depends(get_current_context),
    db: Session = Depends(get_db),
) -> MeResponse:
    """Devuelve el perfil del usuario, espacio activo y permisos tipo check."""
    return AuthService(db).get_me(ctx)
