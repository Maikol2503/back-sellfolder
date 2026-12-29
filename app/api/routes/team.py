from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request, Response, status
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, require_permission
from app.core.rate_limit import get_client_ip, rate_limit
from app.db.session import get_db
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
    TeamMemberListResponse,
    TeamMemberRead,
    TeamRbacMetaResponse,
    UpdateInvitationPermissionsRequest,
    UpdateMemberPermissionsRequest,
)
from app.services.team_service import TeamService

router = APIRouter(prefix="/team", tags=["team"])


@router.get("/rbac", response_model=TeamRbacMetaResponse)
def get_team_rbac_metadata(
    ctx: AuthContext = Depends(require_permission("team:manage")),
    db: Session = Depends(get_db),
) -> TeamRbacMetaResponse:
    """Devuelve el catálogo de permisos granulares y las plantillas de rol del espacio."""
    return TeamService(db).get_rbac_meta(ctx=ctx)


@router.post(
    "/invitations",
    response_model=InvitationCreatedResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_invitation(
    payload: CreateInvitationRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    ctx: AuthContext = Depends(require_permission("can_manage_team")),
    db: Session = Depends(get_db),
) -> InvitationCreatedResponse:
    """Envía una invitación por correo electrónico para unirse al espacio como invitado."""
    return TeamService(db).create_invitation(
        ctx=ctx,
        payload=payload,
        ip_address=get_client_ip(request),
        background_tasks=background_tasks,
    )


@router.post(
    "/invitations/{invitation_id}/resend",
    response_model=InvitationCreatedResponse,
)
def resend_invitation_email(
    invitation_id: str,
    request: Request,
    background_tasks: BackgroundTasks,
    ctx: AuthContext = Depends(require_permission("can_manage_team")),
    db: Session = Depends(get_db),
) -> InvitationCreatedResponse:
    """Rota el token de forma segura y reenvía el correo de invitación al invitado."""
    return TeamService(db).resend_invitation_email(
        ctx=ctx,
        invitation_id=invitation_id,
        ip_address=get_client_ip(request),
        background_tasks=background_tasks,
    )


@router.get("/invitations", response_model=InvitationListResponse)
def list_invitations(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    ctx: AuthContext = Depends(require_permission("can_manage_team")),
    db: Session = Depends(get_db),
) -> InvitationListResponse:
    """Lista paginada de las invitaciones por correo emitidas en el espacio actual."""
    return TeamService(db).list_invitations(ctx=ctx, limit=limit, offset=offset)


@router.patch("/invitations/{invitation_id}", response_model=InvitationRead)
def update_invitation_permissions(
    invitation_id: str,
    payload: UpdateInvitationPermissionsRequest,
    request: Request,
    ctx: AuthContext = Depends(require_permission("can_manage_team")),
    db: Session = Depends(get_db),
) -> InvitationRead:
    """Actualiza en tiempo real los permisos tipo check de una invitación pendiente."""
    return TeamService(db).update_invitation_permissions(
        ctx=ctx,
        invitation_id=invitation_id,
        payload=payload,
        ip_address=get_client_ip(request),
    )


@router.delete("/invitations/{invitation_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_invitation(
    invitation_id: str,
    request: Request,
    ctx: AuthContext = Depends(require_permission("can_manage_team")),
    db: Session = Depends(get_db),
) -> Response:
    """Cancela inmediatamente una invitación pendiente."""
    TeamService(db).revoke_invitation(
        ctx=ctx,
        invitation_id=invitation_id,
        ip_address=get_client_ip(request),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/invitations/{invitation_id}/reactivate", response_model=InvitationRead)
def reactivate_invitation(
    invitation_id: str,
    request: Request,
    ctx: AuthContext = Depends(require_permission("can_manage_team")),
    db: Session = Depends(get_db),
) -> InvitationRead:
    """Vuelve a activar una invitación previamente cancelada o caducada."""
    return TeamService(db).reactivate_invitation(
        ctx=ctx,
        invitation_id=invitation_id,
        ip_address=get_client_ip(request),
    )


@router.delete("/invitations/{invitation_id}/permanent", status_code=status.HTTP_204_NO_CONTENT)
def delete_invitation_permanently(
    invitation_id: str,
    request: Request,
    ctx: AuthContext = Depends(require_permission("can_manage_team")),
    db: Session = Depends(get_db),
) -> Response:
    """Borra definitivamente una invitación del historial."""
    TeamService(db).delete_invitation(
        ctx=ctx,
        invitation_id=invitation_id,
        ip_address=get_client_ip(request),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/invitations/preview/{token}",
    response_model=InvitationPreviewResponse,
    dependencies=[Depends(rate_limit(limit=20, window_seconds=60, scope="invite_preview"))],
)
def preview_invitation(
    token: str,
    db: Session = Depends(get_db),
) -> InvitationPreviewResponse:
    """Verifica el token del botón recibido por correo y muestra el nombre del espacio."""
    return TeamService(db).preview_invitation(token)


@router.post(
    "/invitations/accept-register",
    response_model=AuthResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit(limit=10, window_seconds=60, scope="invite_accept"))],
)
def accept_invitation_register(
    payload: AcceptInvitationRegisterRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> AuthResponse:
    """Asigna la contraseña del invitado desde el correo y entra directamente al espacio."""
    return TeamService(db).accept_invitation_register(
        payload=payload,
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )


@router.post(
    "/invitations/accept-login",
    response_model=AuthResponse,
    dependencies=[Depends(rate_limit(limit=10, window_seconds=60, scope="invite_accept"))],
)
def accept_invitation_login(
    payload: AcceptInvitationLoginRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> AuthResponse:
    """Acepta la invitación usando una cuenta existente y entra directo al espacio como invitado."""
    return TeamService(db).accept_invitation_login(
        payload=payload,
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )


@router.post(
    "/invitations/activate-email",
    response_model=AuthResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit(limit=10, window_seconds=60, scope="invite_accept"))],
)
def activate_invited_employee_by_email(
    payload: ActivateInvitedEmployeeRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> AuthResponse:
    """Activa la contraseña de un invitado cuyo correo fue autorizado por el propietario."""
    return TeamService(db).activate_invited_employee_by_email(
        payload=payload,
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )


@router.get("/members", response_model=TeamMemberListResponse)
def list_members(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    ctx: AuthContext = Depends(require_permission("can_manage_team")),
    db: Session = Depends(get_db),
) -> TeamMemberListResponse:
    """Lista paginada de personas con acceso al espacio actual (propietario e invitados)."""
    return TeamService(db).list_members(ctx=ctx, limit=limit, offset=offset)


@router.patch("/members/{member_id}", response_model=TeamMemberRead)
def update_member_permissions(
    member_id: str,
    payload: UpdateMemberPermissionsRequest,
    request: Request,
    ctx: AuthContext = Depends(require_permission("can_manage_team")),
    db: Session = Depends(get_db),
) -> TeamMemberRead:
    """Activa/desactiva checks de permisos o pausa el acceso de un invitado."""
    return TeamService(db).update_member_permissions(
        ctx=ctx,
        member_id=member_id,
        payload=payload,
        ip_address=get_client_ip(request),
    )


@router.delete("/members/{member_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_member(
    member_id: str,
    request: Request,
    ctx: AuthContext = Depends(require_permission("can_manage_team")),
    db: Session = Depends(get_db),
) -> Response:
    """Revoca el acceso de un invitado al espacio y cierra sus sesiones al instante."""
    TeamService(db).remove_member(
        ctx=ctx,
        member_id=member_id,
        ip_address=get_client_ip(request),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
