"""Manual trigger for the autonomous environment simulator.

The main flow is the scripted, two-stage story that arms itself on first
dashboard connection (see environment_simulation.py's module docstring) -
no manual trigger needed. This router exposes a SEPARATE, purely on-demand
escape hatch, never auto-armed, so it can never race that sequence:

* ``POST /api/simulate/environment`` - force-run one extra disruption now.
  A disruption is guaranteed if the trip is still eligible (probability gate
  bypassed), so the full agent reasoning cascade streams immediately.
* ``POST /api/simulate/environment/reset`` - the dashboard's RESET button:
  restore the trip to on-time and re-arm stage 1.
* ``GET /api/simulate/environment/status`` - inspect scheduler + disruption state.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from app.config import settings
from app.services.environment_simulation import (
    DISRUPTED_PNRS,
    STAGE1_DELAY_SECONDS,
    scheduler,
    reset_demo_trip,
    run_environment_scan,
)

logger = logging.getLogger("nextleg.simulation")

router = APIRouter(prefix="/api/simulate", tags=["simulation"])


class EnvironmentScanResponse(BaseModel):
    """Result of a manually triggered environment scan."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "disrupted": True,
                "pnr": "ATLASKL1",
                "cause": "ATC ground stop issued for arrival airport",
                "delay_minutes": 87,
                "stream_ws": "/api/ws/trip-stream/ATLASKL1",
            }
        }
    )

    disrupted: bool = Field(..., description="Whether a flight was disrupted.")
    pnr: str | None = Field(None, description="Disrupted flight's PNR.")
    cause: str | None = Field(None, description="Selected disruption cause.")
    delay_minutes: int | None = Field(None, description="Injected delay (min).")
    reason: str | None = Field(
        None, description="Why no disruption occurred, if applicable."
    )
    stream_ws: str | None = Field(
        None, description="WebSocket stream for the disrupted trip."
    )


class EnvironmentStatusResponse(BaseModel):
    """Snapshot of the background simulator's state."""

    scheduler_running: bool
    scan_interval_seconds: int
    disruption_probability: float
    disrupted_pnrs: list[str]


@router.post(
    "/environment",
    response_model=EnvironmentScanResponse,
    summary="Force-run one autonomous environment scan (demo trigger)",
)
async def trigger_environment_scan() -> EnvironmentScanResponse:
    """Immediately run the environmental reasoning + agent cascade.

    Bypasses the probability gate so a demo reliably produces a disruption
    whenever any flight is still eligible. The full reasoning trace is
    broadcast to the trip's WebSocket stream in real time.
    """

    result = await run_environment_scan(force=True)

    if not result.get("disrupted"):
        return EnvironmentScanResponse(
            disrupted=False, reason=result.get("reason")
        )

    pnr = result["pnr"]
    logger.info("Manual environment scan disrupted pnr=%s", pnr)
    return EnvironmentScanResponse(
        disrupted=True,
        pnr=pnr,
        cause=result.get("cause"),
        delay_minutes=result.get("delay_minutes"),
        stream_ws=f"/api/ws/trip-stream/{pnr}",
    )


class ResetResponse(BaseModel):
    """Result of a demo reset."""

    reset: bool
    pnr: str
    next_disruption_seconds: int = Field(
        ...,
        description=(
            "Stage 1 (the missed-connection real-Atlas rebooking) fires "
            "this many seconds from now - identical to a cold process "
            "start. Stage 2 (the weather reschedule) follows ~30s after "
            "stage 1 actually finishes, not on a fixed clock."
        ),
    )


@router.post(
    "/environment/reset",
    response_model=ResetResponse,
    summary="Reset the demo trip to on-time and re-arm the two-stage demo",
)
async def reset_environment() -> ResetResponse:
    """Reproduce a cold start without restarting the backend.

    Clears all disruption state (SQLite status, sandbox data, cached plan,
    event history) back to a pristine on-time trip, and re-arms stage 1 so
    it fires again in ``STAGE1_DELAY_SECONDS``. No further action is
    needed; the dashboard's DISRUPTION_DETECTED overlay raises on its own
    when each stage fires.
    """

    result = await reset_demo_trip()
    return ResetResponse(
        **result,
        next_disruption_seconds=STAGE1_DELAY_SECONDS,
    )


@router.get(
    "/environment/status",
    response_model=EnvironmentStatusResponse,
    summary="Inspect the environment simulator state",
)
async def environment_status() -> EnvironmentStatusResponse:
    """Return scheduler health and which PNRs have already been disrupted."""

    return EnvironmentStatusResponse(
        scheduler_running=scheduler.running,
        scan_interval_seconds=settings.SIMULATION_SCAN_INTERVAL_SECONDS,
        disruption_probability=settings.SIMULATION_DISRUPTION_PROBABILITY,
        disrupted_pnrs=sorted(DISRUPTED_PNRS),
    )
