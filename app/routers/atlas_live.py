"""Routes surfacing the real (non-mock) Atlas Flight Booking CLI connection.

Every other router in this app talks to :mod:`app.services.mock_store`, the
in-memory ground-transit sandbox. This one is a thin passthrough to the
actual, authorized ``atlas-flight`` CLI (:mod:`app.services.atlas_cli`) so
the dashboard - and anyone reviewing the API - can see a live status straight
from Atlas rather than trust a label.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, status

from app.services import atlas_cli

router = APIRouter(prefix="/api/atlas", tags=["atlas-live"])


@router.get(
    "/status",
    summary="Live Atlas CLI authorization/ticketing status (not a mock)",
)
async def atlas_live_status() -> dict:
    """Passthrough of ``atlas-flight auth status --json``.

    A 200 with ``data.authenticated=true`` and ``data.ticketing_available
    =true`` means :class:`app.services.agent_engine.FlightRebookingAgent`
    can place real (Sandbox) orders right now. A 503 means the CLI is
    missing/unauthorized on this host - the agent will still run, but will
    degrade every rebooking attempt to an ``UNAVAILABLE`` outcome instead of
    raising.
    """

    try:
        return await atlas_cli.auth_status()
    except atlas_cli.AtlasCliUnavailable as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
