from fastapi import APIRouter, Depends, status
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.routes.audit import router as audit_router
from app.api.routes.auth import router as auth_router
from app.api.routes.folders import router as folders_router
from app.api.routes.notifications import router as notifications_router
from app.api.routes.photos import router as photos_router
from app.api.routes.products import router as products_router
from app.api.routes.settings import router as settings_router
from app.api.routes.team import router as team_router
from app.db.session import get_db

api_router = APIRouter()
api_router.include_router(auth_router)
api_router.include_router(team_router)
api_router.include_router(products_router)
api_router.include_router(folders_router)
api_router.include_router(photos_router)
api_router.include_router(notifications_router)
api_router.include_router(audit_router)
api_router.include_router(settings_router)


@api_router.get("/health", tags=["health"])
def health_check():
    return {"status": "ok"}


@api_router.get("/health/db", tags=["health"])
def db_health_check(db: Session = Depends(get_db)):
    """Verifica conexión real a MySQL sin exponer credenciales ni trazas internas."""
    try:
        db.execute(text("SELECT 1"))
        return {"status": "ok", "database": "connected"}
    except SQLAlchemyError:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"status": "degraded", "database": "disconnected"},
        )
