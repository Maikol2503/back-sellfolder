from dataclasses import dataclass
from typing import Any, Optional

from fastapi import HTTPException, status
import httpx

from app.core.config import settings

GOOGLE_TOKENINFO_URL = "https://oauth2.googleapis.com/tokeninfo"
GOOGLE_USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"


@dataclass
class VerifiedGoogleProfile:
    email: str
    full_name: str
    sub: str


def _fetch_google_json(
    url: str,
    *,
    params: Optional[dict[str, str]] = None,
    headers: Optional[dict[str, str]] = None,
) -> tuple[int, dict[str, Any]]:
    """Realiza una consulta HTTPS puntual a los endpoints oficiales OAuth2 de Google."""
    try:
        with httpx.Client(timeout=8.0) as client:
            resp = client.get(url, params=params, headers=headers)
            data = resp.json() if resp.content else {}
            return resp.status_code, data if isinstance(data, dict) else {}
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="No se pudo conectar con Google para verificar tu cuenta. Inténtalo de nuevo.",
        ) from exc


def verify_google_oauth_payload(
    *,
    access_token: Optional[str] = None,
    id_token: Optional[str] = None,
) -> VerifiedGoogleProfile:
    """
    Verifica criptográfica y autoritativamente contra Google un access_token o id_token,
    comprobando que haya sido emitido específicamente para GOOGLE_CLIENT_ID de SellFolder
    y que el correo esté verificado.
    """
    if not settings.google_oauth_enabled:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="El acceso con Google aún no está activado (falta GOOGLE_CLIENT_ID en back/.env).",
        )

    expected_client_id = (settings.GOOGLE_CLIENT_ID or "").strip()
    clean_access = (access_token or "").strip()
    clean_id_tok = (id_token or "").strip()

    if not clean_access and not clean_id_tok:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Falta el token de autenticación de Google.",
        )

    if clean_id_tok:
        code, info = _fetch_google_json(
            GOOGLE_TOKENINFO_URL,
            params={"id_token": clean_id_tok},
        )
        if code != 200:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="La credencial de Google es inválida o ha caducado.",
            )

        aud = str(info.get("aud") or "").strip()
        iss = str(info.get("iss") or "").strip()
        email_verified = str(info.get("email_verified") or "").lower() == "true"
        email = str(info.get("email") or "").strip().lower()
        sub = str(info.get("sub") or "").strip()

        if aud != expected_client_id or iss not in {"accounts.google.com", "https://accounts.google.com"}:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="El token de Google no corresponde a esta aplicación.",
            )
        if not email_verified or not email or not sub:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Tu cuenta de Google debe tener un correo electrónico verificado.",
            )

        raw_name = str(info.get("name") or info.get("given_name") or email.split("@")[0]).strip()
        final_name = raw_name[:120] if len(raw_name) >= 2 else email.split("@")[0][:120]
        return VerifiedGoogleProfile(email=email, full_name=final_name, sub=sub)

    # Flujo OAuth2 Popup (access_token de Google Identity Services)
    code_tok, tok_info = _fetch_google_json(
        GOOGLE_TOKENINFO_URL,
        params={"access_token": clean_access},
    )
    if code_tok != 200:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="La sesión de Google es inválida o ha expirado.",
        )

    aud = str(tok_info.get("aud") or "").strip()
    azp = str(tok_info.get("azp") or "").strip()
    if expected_client_id not in {aud, azp}:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="El token de Google no fue emitido para SellFolder.",
        )

    code_usr, usr_info = _fetch_google_json(
        GOOGLE_USERINFO_URL,
        headers={"Authorization": f"Bearer {clean_access}"},
    )
    if code_usr != 200:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="No se pudo obtener tu perfil verificado de Google.",
        )

    email_verified = usr_info.get("email_verified") in {True, "true", "True"}
    email = str(usr_info.get("email") or "").strip().lower()
    sub = str(usr_info.get("sub") or tok_info.get("sub") or "").strip()

    if not email_verified or not email or not sub:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Tu cuenta de Google debe tener un correo electrónico verificado.",
        )

    raw_name = str(usr_info.get("name") or usr_info.get("given_name") or email.split("@")[0]).strip()
    final_name = raw_name[:120] if len(raw_name) >= 2 else email.split("@")[0][:120]
    return VerifiedGoogleProfile(email=email, full_name=final_name, sub=sub)
