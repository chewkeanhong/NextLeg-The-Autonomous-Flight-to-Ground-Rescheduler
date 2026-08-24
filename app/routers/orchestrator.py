"""Orchestrator and Atlas-facing routes.

These endpoints expose the autonomous repair flow plus a couple of convenience
routes for inspecting and simulating flight status directly against the sandbox.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, status

from app.models.flight import DisruptionRequest, FlightStatusResponse
from app.models.tripheal import TripHealSummary
from app.services.atlas_service import FlightNotFoundError, atlas_service
from app.services.orchestrator import orchestrator

router = APIRouter(prefix="/api", tags=["orchestrator"])


@router.get(
    "/flights/{pnr}/status",
    response_model=FlightStatusResponse,
    summary="Read the current Atlas sandbox status for a PNR",
)
async def get_flight_status(pnr: str) -> FlightStatusResponse:
    """Return the normalized flight status for ``pnr``."""

    try:
        return await atlas_service.get_flight_status(pnr)
    except FlightNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc


@router.post(
    "/disruptions",
    response_model=TripHealSummary,
    summary="Handle a flight disruption and autonomously repair ground transit",
)
async def handle_disruption(request: DisruptionRequest) -> TripHealSummary:
    """Entry point for the multi-agent repair.

    Applies the (optional) new ETA to the sandbox, and when the delay crosses
    the threshold, concurrently reschedules the linked Grab and KTM legs. Always
    returns a unified :class:`TripHealSummary`.
    """

    try:
        return await orchestrator.handle_flight_disruption(
            flight_pnr=request.flight_pnr,
            new_eta=request.new_eta,
        )
    except FlightNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
