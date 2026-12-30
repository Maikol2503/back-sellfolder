from pathlib import Path
from typing import Literal, Optional

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    PROJECT_NAME: str = "SellFolder API"
    VERSION: str = "0.1.0"
    ENVIRONMENT: Literal["development", "staging", "production"] = "development"
    API_PREFIX: str = "/api"

    # Seguridad: exige mínimo 32 caracteres para impedir arrancar con claves débiles
    SECRET_KEY: str = Field(..., min_length=32)

    # Base de datos MySQL / TiDB Cloud (10 base + 15 overflow = 25 máx.)
    DATABASE_URL: str = Field(..., min_length=10)
    DB_POOL_SIZE: int = Field(default=10, ge=1, le=50)
    DB_MAX_OVERFLOW: int = Field(default=15, ge=0, le=50)

    # Frontend y CORS
    FRONTEND_URL: str = "http://localhost:4200"
    CORS_ORIGINS: str = "http://localhost:4200"

    # Tokens e invitaciones (sesión persistente hasta cierre explícito por defecto)
    ACCESS_TOKEN_EXPIRE_MINUTES: int = Field(default=120, ge=5, le=10080)
    REFRESH_TOKEN_EXPIRE_DAYS: int = Field(default=3650, ge=1, le=36500)
    PERSISTENT_SESSIONS: bool = True
    INVITATION_EXPIRE_DAYS: int = Field(default=7, ge=1, le=30)

    @property
    def effective_access_token_expire_minutes(self) -> int:
        if self.PERSISTENT_SESSIONS:
            return max(self.ACCESS_TOKEN_EXPIRE_MINUTES, 120)
        return self.ACCESS_TOKEN_EXPIRE_MINUTES

    @property
    def effective_refresh_token_expire_days(self) -> int:
        if self.PERSISTENT_SESSIONS:
            return max(self.REFRESH_TOKEN_EXPIRE_DAYS, 3650)
        return self.REFRESH_TOKEN_EXPIRE_DAYS

    # Almacenamiento de fotos ('local' o 'r2')
    STORAGE_BACKEND: Literal["local", "r2"] = "local"
    UPLOAD_DIR: str = "storage/uploads"
    MAX_UPLOAD_SIZE_MB: int = Field(default=150, ge=1, le=250)

    # Rate limiting distribuido ('memory' en instancia única, 'redis' para 2+ réplicas)
    RATE_LIMIT_BACKEND: Literal["memory", "redis"] = "memory"
    REDIS_URL: Optional[str] = None
    TRUST_PROXY_HEADERS: bool = False

    # Credenciales Cloudflare R2 (bucket 100% privado)
    R2_ACCOUNT_ID: Optional[str] = None
    R2_ACCESS_KEY_ID: Optional[str] = None
    R2_SECRET_ACCESS_KEY: Optional[str] = None
    R2_BUCKET_NAME: Optional[str] = None
    R2_ENDPOINT_URL: Optional[str] = None
    R2_REGION: str = "auto"

    # IA Multimodal (Google AI Studio / Gemini API)
    GEMINI_API_KEY: Optional[str] = None
    GEMINI_MODEL: str = "gemini-flash-lite-latest"

    # Login / Registro con Google (OAuth 2.0 Web Client ID de Google Cloud Console)
    GOOGLE_CLIENT_ID: Optional[str] = None

    @property
    def google_oauth_enabled(self) -> bool:
        return bool(self.GOOGLE_CLIENT_ID and self.GOOGLE_CLIENT_ID.strip())

    # Correo saliente: API HTTPS de Resend en producción y SMTP como fallback en local
    RESEND_API_KEY: Optional[str] = None
    VAPID_PUBLIC_KEY: Optional[str] = None
    VAPID_PRIVATE_KEY: Optional[str] = None
    VAPID_CLAIM_EMAIL: str = "mailto:soporte@sellfolder.com"
    SMTP_HOST: str = "smtp.hostinger.com"
    SMTP_PORT: int = Field(default=465, ge=1, le=65535)
    SMTP_USER: Optional[str] = None
    SMTP_PASSWORD: Optional[str] = None
    SMTP_FROM_EMAIL: Optional[str] = None
    SMTP_FROM_NAME: str = "SellFolder"
    SMTP_STARTTLS: bool = False
    SMTP_SSL: bool = True
    SMTP_TIMEOUT_SECONDS: int = Field(default=12, ge=3, le=60)

    @property
    def resend_configured(self) -> bool:
        return bool(self.RESEND_API_KEY and self.RESEND_API_KEY.strip())

    @property
    def smtp_configured(self) -> bool:
        return bool(
            self.SMTP_HOST
            and self.SMTP_HOST.strip()
            and self.SMTP_USER
            and self.SMTP_USER.strip()
            and self.SMTP_PASSWORD
            and self.SMTP_PASSWORD.strip()
        )

    @property
    def cors_origins_list(self) -> list[str]:
        return [
            origin.strip()
            for origin in self.CORS_ORIGINS.split(",")
            if origin.strip()
        ]

    @property
    def upload_path(self) -> Path:
        path = Path(self.UPLOAD_DIR)
        if not path.is_absolute():
            path = BASE_DIR / path
        return path

    @property
    def r2_endpoint(self) -> str:
        if self.R2_ENDPOINT_URL and self.R2_ENDPOINT_URL.strip():
            return self.R2_ENDPOINT_URL.strip().rstrip("/")
        if not self.R2_ACCOUNT_ID or not self.R2_ACCOUNT_ID.strip():
            raise ValueError("Falta R2_ACCOUNT_ID o R2_ENDPOINT_URL en .env para usar Cloudflare R2.")
        return f"https://{self.R2_ACCOUNT_ID.strip()}.r2.cloudflarestorage.com"


settings = Settings()
