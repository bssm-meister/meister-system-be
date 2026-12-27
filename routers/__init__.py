"""Meister V2 API Routers Package."""

from routers.auth import auth_router
from routers.system import system_router
from routers.uploads import uploads_router
from routers.volunteer_plans import volunteer_plans_router
from routers.volunteer_records import volunteer_records_router

__all__ = ["auth_router", "system_router", "uploads_router", "volunteer_plans_router", "volunteer_records_router"]
