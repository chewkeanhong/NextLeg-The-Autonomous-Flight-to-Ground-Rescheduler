"""Disruption simulation trigger.

``POST /api/simulate/disruption`` injects a mock delay against a seeded PNR and
kicks off the full autonomous agent loop, so the whole pipeline can be exercised
instantly from curl/Postman or a frontend demo button.

Two execution modes:
    * ``wait=true``  (default) - await the loop and return the final
      :class:`PassengerTripState` (including the full action log).
    * ``wait=false`` - schedule the loop as a background task and return an ack
      immediately, so a client already connected to the event stream watches the
      agent reason in real time.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import update

from app.database import async_session_factory
from app.models.agent_state import PassengerTripState
from app.models.db_models import User
from app.services.agent_engine import run_trip_agent_loop
from app.services.atlas_service import FlightNotFoundError, atlas_service
from app.services.environment_simulation import DISRUPTED_PNRS, replan_trip
from app.services.traveler_prefs import get_prefs, update_prefs

logger = logging.getLogger("nextleg.simulation")

router = APIRouter(prefix="/api/simulate", tags=["simulation"])


class DisruptionSimulationRequest(BaseModel):
    """Inject a delay (in minutes) against a seeded PNR."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "pnr": "ATLAS7X",
                "delay_minutes": 90,
                "force_ktm_soldout": False,
                "wait": True,
            }
        }
    )

    pnr: str = Field(..., description="Seeded PNR to disrupt.")
    delay_minutes: int = Field(
        ..., ge=0, description="Arrival delay to inject, relative to schedule."
    )
    force_ktm_soldout: bool = Field(
        False,
        description="Force the KTM leg to fail so the coach/bus fallback runs.",
    )
    wait: bool = Field(
        True,
        description="Await the agent loop (True) or run it in the background.",
    )


class SimulationAck(BaseModel):
    """Ack returned when the loop is dispatched in the background."""

    trip_id: str
    delay_minutes: int
    accepted: bool = True
    stream_ws: str
    stream_sse: str
    message: str


@router.post(
    "/disruption",
    summary="Inject a flight delay and trigger the autonomous agent loop",
)
async def simulate_disruption(
    request: DisruptionSimulationRequest,
) -> PassengerTripState | SimulationAck:
    """Apply the delay to the sandbox, then run (or schedule) the agent loop."""

    try:
        # Read the flight to compute an absolute ETA from the relative delay.
        current = await atlas_service.get_flight_status(request.pnr)
        new_eta = current.scheduled_arrival + timedelta(minutes=request.delay_minutes)
        await atlas_service.simulate_delay(request.pnr, new_eta)
    except FlightNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc

    logger.info(
        "Simulated %s min delay on PNR=%s (new ETA %s)",
        request.delay_minutes,
        request.pnr,
        new_eta.isoformat(),
    )

    if request.wait:
        return await run_trip_agent_loop(
            request.pnr, force_ktm_soldout=request.force_ktm_soldout
        )

    # Fire-and-forget: the loop publishes to the event bus for live streaming.
    asyncio.create_task(
        run_trip_agent_loop(
            request.pnr, force_ktm_soldout=request.force_ktm_soldout
        )
    )
    return SimulationAck(
        trip_id=request.pnr,
        delay_minutes=request.delay_minutes,
        stream_ws=f"/api/ws/trip-stream/{request.pnr}",
        stream_sse=f"/api/events/trip-stream/{request.pnr}",
        message="Agent loop dispatched; subscribe to the stream for live traces.",
    )


class TravelerPrefsRequest(BaseModel):
    """Configuration saved from the dashboard Settings page."""

    traveler_type: str | None = Field(
        None, description="Frontend profile class (e.g. business_executive)."
    )
    auto_approve_limit: float | None = Field(
        None, ge=0, description="Hotel penalty autonomy budget in MYR."
    )
    replan: bool = Field(
        True,
        description=(
            "Re-plan already-disrupted trips with the new configuration. "
            "Sync-only clients (e.g. the dashboard pushing its panel values "
            "on mount) pass False so no re-plan is triggered."
        ),
    )


@router.post(
    "/traveler-prefs",
    summary="Save dashboard traveler configuration and re-plan disrupted trips",
)
async def save_traveler_prefs(request: TravelerPrefsRequest) -> dict:
    """Persist the Settings page configuration and trigger a re-plan.

    The overrides are consulted by every subsequent pipeline run; trips that
    were already disrupted are re-planned in the background so the dashboard
    raises a fresh disruption overlay and adjusts ground transit + hotel
    check-in to the new configuration.
    """

    prefs = update_prefs(
        traveler_type=request.traveler_type,
        auto_approve_limit=request.auto_approve_limit,
    )

    # The HospitalityAgent reads the autonomy budget strictly from SQLite
    # (the active user's auto_approve_limit - no fallback), so the saved
    # limit is persisted onto the traveler records; the Settings page
    # configures the autonomy budget for the whole demo pipeline.
    if request.auto_approve_limit is not None:
        async with async_session_factory() as session:
            await session.execute(
                update(User).values(
                    auto_approve_limit=request.auto_approve_limit
                )
            )
            await session.commit()

    replanned: list[str] = []
    if request.replan:
        for pnr in sorted(DISRUPTED_PNRS):
            asyncio.create_task(replan_trip(pnr))
            replanned.append(pnr)

    logger.info(
        "Traveler prefs saved: profile=%s limit=%s replanned=%s",
        prefs.traveler_type,
        prefs.auto_approve_limit,
        replanned or "-",
    )
    return {
        "traveler_type": prefs.traveler_type,
        "auto_approve_limit": prefs.auto_approve_limit,
        "replanned_pnrs": replanned,
    }


@router.get(
    "/traveler-prefs",
    summary="Read the current effective traveler configuration",
)
async def read_traveler_prefs() -> dict:
    """Effective configuration the autonomous pipeline will apply.

    Fields are ``null`` until a dashboard has pushed its Settings values; the
    pipeline then falls back to its compiled defaults.
    """

    prefs = get_prefs()
    return {
        "traveler_type": prefs.traveler_type,
        "auto_approve_limit": prefs.auto_approve_limit,
        "replanned_pnrs": [],
    }
