from collections.abc import Generator
import ssl
import time
from typing import Any

from sqlalchemy import create_engine, event
from sqlalchemy.exc import DisconnectionError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings

IDLE_PING_THRESHOLD_SECONDS = 25.0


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
    # pool_recycle recicla conexiones cada 5 min; el ping solo corre si la conexión lleva >= 25s inactiva
    # (evita gastar un viaje extra `SELECT 1` a TiDB Cloud en cada petición activa).
    _engine_kwargs.update(
        {
            "pool_pre_ping": False,
            "pool_recycle": 300,
            "pool_size": settings.DB_POOL_SIZE,
            "max_overflow": settings.DB_MAX_OVERFLOW,
        }
    )

engine = create_engine(settings.DATABASE_URL, **_engine_kwargs)

if not _is_sqlite:
    @event.listens_for(engine, "checkin")
    def _mark_connection_last_used(_dbapi_connection, connection_record) -> None:
        connection_record.info["last_used_at"] = time.monotonic()

    @event.listens_for(engine, "checkout")
    def _ping_only_if_idle(dbapi_connection, connection_record, _connection_proxy) -> None:
        last_used = connection_record.info.get("last_used_at")
        if last_used is None:
            return
        if (time.monotonic() - last_used) < IDLE_PING_THRESHOLD_SECONDS:
            return
        try:
            dbapi_connection.ping(reconnect=False)
        except Exception as exc:
            raise DisconnectionError("Conexión MySQL/TiDB expirada tras inactividad") from exc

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
