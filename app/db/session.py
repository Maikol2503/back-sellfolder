from collections.abc import Generator
import ssl
from typing import Any

from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings


def build_mysql_connect_args(database_url: str) -> dict[str, Any]:
    """Configura utf8mb4 y TLS (requerido por TiDB Cloud) de forma compatible con macOS y Linux."""
    if database_url.startswith("sqlite"):
        return {"check_same_thread": False}
    if not database_url.startswith("mysql"):
        return {}
    args: dict[str, Any] = {"charset": "utf8mb4"}
    if "tidbcloud.com" in database_url or "ssl=true" in database_url.lower():
        args["ssl"] = ssl.create_default_context()
    return args


_is_sqlite = settings.DATABASE_URL.startswith("sqlite")
_engine_kwargs: dict[str, Any] = {
    "connect_args": build_mysql_connect_args(settings.DATABASE_URL),
}
if not _is_sqlite:
    # pool_pre_ping verifica que la conexión MySQL siga viva antes de usarla
    # pool_recycle recicla conexiones cada 5 min para evitar cortes por inactividad en la nube
    _engine_kwargs.update(
        {
            "pool_pre_ping": True,
            "pool_recycle": 300,
            "pool_size": settings.DB_POOL_SIZE,
            "max_overflow": settings.DB_MAX_OVERFLOW,
        }
    )

engine = create_engine(settings.DATABASE_URL, **_engine_kwargs)

if _is_sqlite:
    @event.listens_for(engine, "connect")
    def _enable_sqlite_foreign_keys(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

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
