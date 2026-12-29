from fastapi import APIRouter

from app.api.routes.auth import router as auth_router
from app.api.routes.settings import router as settings_router
from app.api.routes.team import router as team_router

router = APIRouter()
router.include_router(auth_router)
router.include_router(team_router)
router.include_router(settings_router)

__all__ = ["auth_router", "router", "settings_router", "team_router"]
