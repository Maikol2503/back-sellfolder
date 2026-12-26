from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings

# Fuerza utf8mb4 en conexiones MySQL para soportar emojis y caracteres Unicode de Vinted
_connect_args = {"charset": "utf8mb4"} if settings.DATABASE_URL.startswith("mysql") else {}

# pool_pre_ping verifica que la conexión MySQL siga viva antes de usarla
# pool_recycle recicla conexiones cada 30 min para evitar el error 'MySQL server has gone away'
engine = create_engine(
    settings.DATABASE_URL,
    connect_args=_connect_args,
    pool_pre_ping=True,
    pool_recycle=300,
    pool_size=settings.DB_POOL_SIZE,
    max_overflow=settings.DB_MAX_OVERFLOW,
)

SessionLocal = sessionmaker(
    bind=engine,
    autocommit=False,
    autoflush=False,
    expire_on_commit=False,
)


def get_db() -> Generator[Session, None, None]:
    """Dependencia de FastAPI que abre una sesión por petición y siempre la cierra."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
