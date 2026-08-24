"""The unified "TripHeal" summary returned by the orchestrator.

This is the human- and machine-readable audit record produced after an
autonomous ground-transit repair: it captures the original flight status, the
computed delay, the previous vs. updated transit times for each ground leg, and
the final confirmation status.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.models.flight import FlightStatus


class GroundLegResult(BaseModel):
    """Outcome of rescheduling a single downstream ground-transit leg."""

    provider: str = Field(..., description="Ground provider, e.g. GRAB or KTM.")
    booking_reference: str = Field(..., description="Provider booking/ticket id.")
    status: str = Field(..., description="CONFIRMED, REBOOKED, SKIPPED, or FAILED.")
    previous_time: datetime | None = Field(
        None, description="Pre-disruption pickup/departure time."
    )
    updated_time: datetime | None = Field(
        None, description="Post-repair pickup/departure time."
    )
    detail: str = Field("", description="Human-readable note about the outcome.")
    raw_response: dict[str, Any] | None = Field(
        None, description="Raw provider payload for debugging/audit."
    )


class TripHealSummary(BaseModel):
    """End-to-end result of an autonomous flight-to-ground repair."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "trip_id": "ATLAS7X",
                "generated_at": "2026-09-04T02:35:11+00:00",
                "flight_pnr": "ATLAS7X",
                "flight_number": "MM304",
                "original_flight_status": "DELAYED",
                "scheduled_arrival": "2026-09-04T10:05:00+09:00",
                "updated_eta": "2026-09-04T12:30:00+09:00",
                "delay_minutes": 145,
                "threshold_minutes": 30,
                "repair_triggered": True,
                "ground_legs": [],
                "final_status": "HEALED",
                "notes": "2 of 2 ground legs successfully rescheduled.",
            }
        }
    )

    trip_id: str = Field(..., description="Correlation id (defaults to the PNR).")
    generated_at: datetime = Field(..., description="UTC timestamp of this summary.")

    flight_pnr: str
    flight_number: str
    original_flight_status: FlightStatus
    scheduled_arrival: datetime
    updated_eta: datetime
    delay_minutes: int = Field(..., ge=0)
    threshold_minutes: int = Field(..., ge=0)

    repair_triggered: bool = Field(
        ..., description="Whether the delay crossed the threshold."
    )
    ground_legs: list[GroundLegResult] = Field(
        default_factory=list,
        description="Per-provider reschedule outcomes.",
    )

    final_status: str = Field(
        ...,
        description="HEALED, PARTIAL, NO_ACTION, or FAILED.",
    )
    notes: str = Field("", description="Human-readable summary of the repair.")
