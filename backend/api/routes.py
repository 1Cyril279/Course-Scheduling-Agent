"""Compose the versioned business routes in their original registration order."""

from fastapi import APIRouter

from backend.api.academic_routes import router as academic_routes_router
from backend.api.auth_routes import router as auth_routes_router
from backend.api.data_import_routes import router as data_import_routes_router
from backend.api.schedule_routes import router as schedule_routes_router
from backend.api.version_routes import _entries_in_local_scope as _entries_in_local_scope
from backend.api.version_routes import _expand_local_scope as _expand_local_scope

# Compatibility for existing internal callers.
from backend.api.version_routes import _version_display_metadata as _version_display_metadata
from backend.api.version_routes import router as version_routes_router

router = APIRouter()
router.include_router(auth_routes_router)
router.include_router(academic_routes_router)
router.include_router(data_import_routes_router)
router.include_router(schedule_routes_router)
router.include_router(version_routes_router)
