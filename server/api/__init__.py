"""API routers aggregation."""

from fastapi import APIRouter

from .areas import router as areas_router
from .auth import router as auth_router
from .chat import router as chat_router
from .config import router as config_router
from .custom_fields import router as custom_fields_router
from .drafts import router as drafts_router
from .field_preferences import router as field_preferences_router
from .groups import router as groups_router
from .homebox import router as homebox_router
from .inventory_progress import router as inventory_progress_router
from .inventory_schema import router as inventory_schema_router
from .inventory_search import router as inventory_search_router
from .items import router as items_router
from .llm_profiles import router as llm_profiles_router
from .locations import router as locations_router
from .logs import router as logs_router
from .mcp import router as mcp_router
from .packing import router as packing_router
from .qr import router as qr_router
from .saves import router as saves_router
from .stock import router as stock_router
from .tags import router as tags_router
from .tools.vision import router as vision_router

# Main API router
api_router = APIRouter(prefix="/api")

# Include all sub-routers
api_router.include_router(auth_router, tags=["auth"])
api_router.include_router(chat_router, tags=["chat"])
api_router.include_router(config_router, tags=["config"])
api_router.include_router(custom_fields_router, tags=["settings"])
api_router.include_router(drafts_router, tags=["drafts"])
api_router.include_router(areas_router, tags=["packing"])
api_router.include_router(packing_router, tags=["packing"])
api_router.include_router(saves_router, tags=["drafts"])
api_router.include_router(inventory_progress_router, tags=["inventory"])
api_router.include_router(inventory_schema_router, tags=["settings"])
api_router.include_router(field_preferences_router, tags=["settings"])
api_router.include_router(groups_router, tags=["groups"])
api_router.include_router(homebox_router, tags=["homebox"])
api_router.include_router(llm_profiles_router, tags=["llm"])
api_router.include_router(locations_router, tags=["locations"])
api_router.include_router(tags_router, tags=["tags"])
api_router.include_router(inventory_search_router, tags=["inventory"])
api_router.include_router(stock_router, tags=["inventory"])
api_router.include_router(items_router, tags=["items"])
api_router.include_router(logs_router, tags=["logs"])
api_router.include_router(mcp_router, tags=["mcp"])
api_router.include_router(qr_router, tags=["qr"])
api_router.include_router(vision_router, prefix="/tools/vision", tags=["vision"])

__all__ = ["api_router"]
