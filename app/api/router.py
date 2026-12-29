from fastapi import APIRouter, Depends, status
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.modules.audit.router import router as audit_router
from app.modules.catalog.router import router as catalog_router
from app.modules.fulfillment.router import router as fulfillment_router
from app.modules.identity.router import router as identity_router
from app.modules.notifications.router import router as notifications_router
from app.modules.sales.router import router as sales_router

api_router = APIRouter()
api_router.include_router(identity_router)
api_router.include_router(catalog_router)
api_router.include_router(sales_router)
api_router.include_router(fulfillment_router)
api_router.include_router(notifications_router)
api_router.include_router(audit_router)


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
