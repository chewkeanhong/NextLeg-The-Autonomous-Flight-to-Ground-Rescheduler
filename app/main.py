"""FastAPI application entry point for NextLeg.

Run locally with:

    uvicorn app.main:app --reload

Then open http://127.0.0.1:8000/docs for interactive Swagger docs.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import FastAPI

from app.config import settings
from app.database import init_db
from app.routers import (
    approval_router,
    atlas_live_router,
    environment_router,
    events_router,
    grab_router,
    hospitality_router,
    itinerary_router,
    ktm_router,
    orchestrator_router,
    simulation_router,
)
from app.services.environment_simulation import shutdown_scheduler, start_scheduler


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Application lifespan: initialize DB and background simulator."""
    await init_db()
    if settings.SIMULATION_ENABLED:
        start_scheduler()
    yield
    shutdown_scheduler()


app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    description=(
        "Autonomous Flight-to-Ground Rescheduler. An APScheduler background "
        "worker simulates environmental disruptions and drives a multi-agent "
        "cascade (transit repair + hotel late check-in negotiation) with "
        "live reasoning streamed over WebSocket."
    ),
    lifespan=lifespan,
)

# Register routers: the orchestrator/Atlas routes plus the mock provider APIs,
# the autonomous simulation trigger, the environment simulator, the real-time
# event streams, the Hospitality Agent endpoints, the human-in-the-loop
# approval gate, and the dashboard itinerary snapshot.
app.include_router(orchestrator_router)
app.include_router(grab_router)
app.include_router(ktm_router)
app.include_router(simulation_router)
app.include_router(environment_router)
app.include_router(events_router)
app.include_router(hospitality_router)
app.include_router(approval_router)
app.include_router(itinerary_router)
app.include_router(atlas_live_router)


@app.get("/health", tags=["system"], summary="Liveness/readiness probe")
async def health() -> dict[str, str]:
    """Simple health check for load balancers and demos."""

    return {
        "status": "ok",
        "service": settings.APP_NAME,
        "version": settings.APP_VERSION,
    }
