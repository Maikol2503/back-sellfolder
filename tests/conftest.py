from collections.abc import Generator
from pathlib import Path

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.rate_limit import rate_limiter
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.services import catalog_service, photo_service, storage_service
from app.services.storage_service import LocalDiskStorageBackend


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[TestClient, None, None]:
    """
    Cliente HTTP aislado por test:
    - Base de datos SQLite en memoria (nunca toca Clever Cloud MySQL).
    - Carpeta temporal limpia para fotos (nunca ensucia storage/uploads).
    - Limpia el rate limiter antes de cada test.
    """
    rate_limiter.reset()

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _enable_sqlite_fk(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(bind=engine)
    TestingSessionLocal = sessionmaker(
        bind=engine,
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
    )

    test_storage = LocalDiskStorageBackend(base_dir=tmp_path / "uploads")
    monkeypatch.setattr(storage_service, "storage_backend", test_storage)
    monkeypatch.setattr(photo_service, "storage_backend", test_storage)
    monkeypatch.setattr(catalog_service, "storage_backend", test_storage)

    def _override_get_db() -> Generator[Session, None, None]:
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()
        rate_limiter.reset()
        Base.metadata.drop_all(bind=engine)
