from fastapi import APIRouter

from app.api.routes.ai_templates import router as ai_templates_router
from app.api.routes.attributes import router as attributes_router
from app.api.routes.folders import router as folders_router
from app.api.routes.photos import router as photos_router
from app.api.routes.products import router as products_router

router = APIRouter()
router.include_router(products_router)
router.include_router(attributes_router)
router.include_router(ai_templates_router)
router.include_router(folders_router)
router.include_router(photos_router)

__all__ = [
    "ai_templates_router",
    "attributes_router",
    "folders_router",
    "photos_router",
    "products_router",
    "router",
]
