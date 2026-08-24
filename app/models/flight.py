"""Flight-domain models: status snapshots and disruption triggers.

These mirror the shape of an Atlas Flight Sandbox status payload closely enough
to drive the orchestrator, while staying self-contained for local testing.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field


class FlightStatus(str, Enum):
    """Lifecycle states reported by the (mock) Atlas Flight Sandbox."""

    ON_TIME = "ON_TIME"
    DELAYED = "DELAYED"
    CANCELLED = "CANCELLED"
    BOARDING = "BOARDING"
    DEPARTED = "DEPARTED"


class FlightStatusResponse(BaseModel):
    """A normalized snapshot of a single flight leg tied to a PNR."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "pnr": "ATLAS7X",
                "flight_number": "MM304",
                "origin": "NRT",
                "destination": "KIX",
                "status": "DELAYED",
                "scheduled_departure": "2026-09-04T08:30:00+09:00",
                "estimated_departure": "2026-09-04T10:30:00+09:00",
                "scheduled_arrival": "2026-09-04T10:05:00+09:00",
                "estimated_arrival": "2026-09-04T12:30:00+09:00",
                "delay_minutes": 145,
            }
        }
    )

    pnr: str = Field(..., description="Atlas booking reference (record locator).")
    flight_number: str = Field(..., description="Marketing flight number.")
    origin: str = Field(..., description="Departure airport IATA code.")
    destination: str = Field(..., description="Arrival airport IATA code.")
    status: FlightStatus = Field(..., description="Current flight lifecycle state.")

    scheduled_departure: datetime = Field(..., description="Original STD.")
    estimated_departure: datetime = Field(..., description="Current ETD.")
    scheduled_arrival: datetime = Field(..., description="Original STA.")
    estimated_arrival: datetime = Field(..., description="Current ETA.")

    delay_minutes: int = Field(
        0,
        ge=0,
        description="Arrival delay in minutes derived from STA vs. ETA.",
    )


class DisruptionRequest(BaseModel):
    """Payload used to inject / simulate a flight disruption event.

    ``new_eta`` is the newly estimated arrival time. When omitted the Atlas
    service falls back to the flight's currently stored ETA, which lets you
    replay an already-seeded disruption without recomputing times.
    """

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "flight_pnr": "ATLAS7X",
                "new_eta": "2026-09-04T12:30:00+09:00",
            }
        }
    )

    flight_pnr: str = Field(..., description="PNR of the disrupted flight.")
    new_eta: datetime | None = Field(
        None,
        description="Newly estimated arrival time (ISO 8601). Optional.",
    )
