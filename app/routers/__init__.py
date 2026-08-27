"""FastAPI routers for NextLeg."""

from app.routers.approval import router as approval_router
from app.routers.atlas_live import router as atlas_live_router
from app.routers.environment import router as environment_router
from app.routers.events import router as events_router
from app.routers.hospitality import router as hospitality_router
from app.routers.itinerary import router as itinerary_router
from app.routers.mock_grab import router as grab_router
from app.routers.mock_ktm import router as ktm_router
from app.routers.orchestrator import router as orchestrator_router
from app.routers.simulation import router as simulation_router

__all__ = [
    "approval_router",
    "atlas_live_router",
    "environment_router",
    "events_router",
    "grab_router",
    "hospitality_router",
    "itinerary_router",
    "ktm_router",
    "orchestrator_router",
    "simulation_router",
]
