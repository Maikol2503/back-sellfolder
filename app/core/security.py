from datetime import datetime, timedelta, timezone
import hashlib
import re
import secrets
from typing import Any, Optional
import unicodedata
import uuid

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
import jwt

from app.core.config import settings

ALGORITHM = "HS256"

# Argon2id con parámetros seguros recomendados por OWASP
_password_hasher = PasswordHasher()

# Hash señuelo para que un login con correo inexistente tarde lo mismo que uno real
# (evita ataques de enumeración de correos midiendo milisegundos de respuesta)
DUMMY_PASSWORD_HASH = _password_hasher.hash("sellfolder-timing-protection-dummy-key")


def ensure_utc(dt: datetime) -> datetime:
    """MySQL devuelve DATETIME sin tzinfo aunque se guarde en UTC; esto lo normaliza."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def hash_password(plain_password: str) -> str:
    return _password_hasher.hash(plain_password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    try:
        return _password_hasher.verify(password_hash, plain_password)
    except (VerifyMismatchError, InvalidHashError, VerificationError):
        return False


def needs_password_rehash(password_hash: str) -> bool:
    return _password_hasher.check_needs_rehash(password_hash)


def hash_token(raw_token: str) -> str:
    """Hash SHA-256 determinista para buscar Refresh Tokens o Invitaciones sin guardarlos en claro."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def generate_opaque_token() -> tuple[str, str]:
    """Genera un token aleatorio de 384 bits de entropía y devuelve (raw_token, sha256_hash)."""
    raw_token = secrets.token_urlsafe(48)
    return raw_token, hash_token(raw_token)


def create_access_token(user_id: str, tenant_id: str) -> tuple[str, int]:
    """Crea un Access JWT de corta duración vinculado al usuario y a su tienda activa."""
    now = datetime.now(timezone.utc)
    expires_in = settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60
    expire = now + timedelta(seconds=expires_in)

    payload: dict[str, Any] = {
        "sub": user_id,
        "tid": tenant_id,
        "type": "access",
        "iat": now,
        "exp": expire,
        "jti": str(uuid.uuid4()),
    }
    encoded = jwt.encode(payload, settings.SECRET_KEY, algorithm=ALGORITHM)
    return encoded, expires_in


def decode_access_token(token: str) -> Optional[dict[str, Any]]:
    """Valida firma, expiración y tipo 'access' del JWT."""
    try:
        payload = jwt.decode(
            token,
            settings.SECRET_KEY,
            algorithms=[ALGORITHM],
            options={"require": ["sub", "tid", "type", "exp", "iat"]},
        )
        if payload.get("type") != "access":
            return None
        return payload
    except jwt.PyJWTError:
        return None


def slugify_text(value: str) -> str:
    """Convierte 'Tienda de Maikol' en 'tienda-de-maikol'."""
    normalized = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", normalized.lower()).strip("-")
    return slug[:100] or "tienda"
