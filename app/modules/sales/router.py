from fastapi import APIRouter

from app.modules.sales.masters_router import carriers_router, marketplaces_router
from app.modules.sales.sales_router import router as sales_router

router = APIRouter()
router.include_router(marketplaces_router)
router.include_router(carriers_router)
router.include_router(sales_router)

__all__ = ["carriers_router", "marketplaces_router", "router", "sales_router"]
