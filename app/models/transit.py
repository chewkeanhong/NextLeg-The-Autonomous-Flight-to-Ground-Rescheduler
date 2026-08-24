"""Downstream ground-transit models for the mock Grab and KTM providers.

Each provider has a request model (what the orchestrator agent sends) and a
response model (what the mock provider confirms). Keeping these strongly typed
lets FastAPI validate the mock endpoints and auto-document them.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

# ---------------------------------------------------------------------------
# Grab (ride-hailing)
# ---------------------------------------------------------------------------


class GrabRescheduleRequest(BaseModel):
    """Request to move a Grab ride to a new pickup time."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "ride_booking_id": "GRAB-88213",
                "new_pickup_time": "2026-09-04T13:00:00+09:00",
                "pickup_location": "KIX Terminal 1 Arrivals",
                "passenger_name": "A. Traveler",
            }
        }
    )

    ride_booking_id: str = Field(..., description="Existing Grab booking id.")
    new_pickup_time: datetime = Field(..., description="Requested new pickup time.")
    pickup_location: str | None = Field(
        None, description="Optional pickup point; unchanged if omitted."
    )
    passenger_name: str | None = Field(None, description="Passenger display name.")
    service_tier: str | None = Field(
        None,
        description=(
            "Requested vehicle class, e.g. EXECUTIVE for business travelers. "
            "Standard tier is used when omitted."
        ),
    )
    night_fare: bool = Field(
        False,
        description=(
            "Request night-fare pricing (midnight surcharge) for late-night "
            "fallback transfers."
        ),
    )


class GrabRescheduleResponse(BaseModel):
    """Confirmation returned by the mock Grab dispatch system."""

    ride_booking_id: str
    status: str = Field(..., description="Rebooking status, e.g. CONFIRMED.")
    driver_dispatch_window_start: datetime
    driver_dispatch_window_end: datetime
    pickup_location: str
    service_tier: str = Field(
        "STANDARD", description="Confirmed vehicle class for the ride."
    )
    night_fare_applied: bool = Field(
        False, description="True when night-fare (midnight surcharge) pricing applies."
    )
    message: str


# ---------------------------------------------------------------------------
# KTM (rail)
# ---------------------------------------------------------------------------


class KTMRescheduleRequest(BaseModel):
    """Request to rebook a KTM rail ticket onto a later train."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "ticket_id": "KTM-55127",
                "origin": "KL Sentral",
                "destination": "Gemas",
                "passenger_name": "A. Traveler",
                "passenger_count": 1,
                "earliest_departure": "2026-09-04T14:00:00+08:00",
            }
        }
    )

    ticket_id: str = Field(..., description="Existing KTM ticket id.")
    origin: str = Field(..., description="Boarding station.")
    destination: str = Field(..., description="Alighting station.")
    passenger_name: str | None = Field(None, description="Lead passenger name.")
    passenger_count: int = Field(1, ge=1, description="Number of passengers.")
    earliest_departure: datetime | None = Field(
        None,
        description="Passenger cannot board before this time (usually new ETA).",
    )
    concession: str | None = Field(
        None,
        description=(
            "Fare concession category to apply, e.g. STUDENT. When set the "
            "rebooking is priced at the discounted concession fare."
        ),
    )


class KTMRescheduleResponse(BaseModel):
    """Confirmation returned by the mock KTM rebooking system."""

    ticket_id: str
    status: str = Field(..., description="Rebooking status, e.g. REBOOKED.")
    origin: str
    destination: str
    train_number: str = Field(..., description="Assigned train service number.")
    new_departure_time: datetime
    new_arrival_time: datetime
    coach: str
    seat: str
    concession_applied: bool = Field(
        False, description="True when a concession fare (e.g. student) was applied."
    )
    message: str
