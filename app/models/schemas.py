"""Pydantic schemas for the hospitality / hotel domain.

These models are used for request validation, response serialization, and as
typed contracts between the Hospitality Agent and the mock hotel API.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class NegotiationOutcome(str, Enum):
    """Possible outcomes of a late check-in negotiation."""

    APPROVED = "APPROVED"
    ESCALATED = "ESCALATED"
    REJECTED = "REJECTED"


class TravelerType(str, Enum):
    """The four traveler demographics driving the agent routing logic."""

    LEISURE = "leisure"
    BUSINESS = "business"
    STUDENT = "student"
    FAMILY = "family"


# ---------------------------------------------------------------------------
# Request schemas
# ---------------------------------------------------------------------------


class NegotiateCheckinRequest(BaseModel):
    """Payload to trigger the Hospitality Agent's negotiation logic."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "hotel_booking_id": 1,
                "new_flight_eta": "2026-09-04T17:30:00+08:00",
            }
        }
    )

    hotel_booking_id: int = Field(
        ..., description="Primary key of the HotelBooking record."
    )
    new_flight_eta: datetime = Field(
        ..., description="Updated estimated arrival time from the disrupted flight."
    )


# ---------------------------------------------------------------------------
# Response schemas
# ---------------------------------------------------------------------------


class PenaltyBreakdown(BaseModel):
    """Computed cost breakdown for the late check-in."""

    hours_late: float = Field(..., ge=0, description="Delay hours (rounded up).")
    hourly_rate_myr: float = Field(..., ge=0, description="Penalty per hour (MYR).")
    total_penalty_myr: float = Field(..., ge=0, description="Total late fee (MYR).")
    exceeds_no_show_deadline: bool = Field(
        ..., description="True if new ETA is past the no-show cutoff."
    )


class HotelMessagePayload(BaseModel):
    """Structured JSON message the agent sends to the hotel receptionist."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "to": "frontdesk@grandhyattkl.com",
                "subject": "Late Check-In Notification – PNR ATLAS7X",
                "guest_name": "Aiman Hafiz",
                "flight_pnr": "ATLAS7X",
                "original_check_in": "2026-09-04T15:00:00+08:00",
                "new_eta": "2026-09-04T17:30:00+08:00",
                "penalty_authorization": {
                    "hours_late": 2.5,
                    "hourly_rate_myr": 25.0,
                    "total_penalty_myr": 62.5,
                    "exceeds_no_show_deadline": False,
                },
                "room_hold_guarantee": True,
                "message": "...",
            }
        }
    )

    to: str = Field(..., description="Hotel contact email.")
    subject: str = Field(..., description="Email subject line.")
    guest_name: str = Field(..., description="Traveler's full name.")
    flight_pnr: str = Field(..., description="PNR proving the delay.")
    original_check_in: datetime
    new_eta: datetime
    penalty_authorization: PenaltyBreakdown
    room_hold_guarantee: bool = Field(
        ...,
        description="Agent's commitment to pay the penalty to hold the room.",
    )
    message: str = Field(..., description="Formal message body to the hotel.")


class NegotiationResult(BaseModel):
    """Full response returned by the Hospitality Agent after negotiation."""

    outcome: NegotiationOutcome
    hotel_booking_id: int
    hotel_name: str
    guest_name: str
    penalty: PenaltyBreakdown
    hotel_message: HotelMessagePayload
    escalation_note: Optional[str] = Field(
        None,
        description="Set only when outcome is ESCALATED.",
    )
    approval_mode: str = Field(
        "AUTO",
        description=(
            "How the penalty was authorized: AUTO (within the agent's "
            "autonomy budget) or HUMAN_APPROVED (released by a human via "
            "the approval endpoint)."
        ),
    )


# ---------------------------------------------------------------------------
# Mock hotel API models
# ---------------------------------------------------------------------------


class MockHotelResponse(BaseModel):
    """Response from the mock hotel notification endpoint."""

    status: str = Field(..., description="RECEIVED | ERROR")
    message: str
    booking_held: bool = Field(
        ..., description="Whether the room reservation remains active."
    )


# ---------------------------------------------------------------------------
# Airport transit hotel (geographic night fallback)
# ---------------------------------------------------------------------------


class TransitHotelRequest(BaseModel):
    """Request to book an airport transit hotel for a stranded passenger."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "passenger_name": "Aiman Hafiz",
                "contact": "aiman.hafiz@corpmail.my",
                "airport": "KLIA",
                "check_in": "2026-09-06T01:30:00+08:00",
                "reason": "KTM Komuter ceased operations for the night.",
            }
        }
    )

    passenger_name: str = Field(..., description="Guest full name.")
    contact: str = Field(..., description="Guest contact for confirmation.")
    airport: str = Field("KLIA", description="Airport for the transit stay.")
    check_in: datetime = Field(..., description="Requested check-in time.")
    reason: str = Field("", description="Why the overnight stay is required.")


class TransitHotelResponse(BaseModel):
    """Confirmation returned by the mock transit-hotel booking system."""

    booking_id: str
    hotel_name: str
    airport: str
    room: str
    check_in: datetime
    rate_per_night_myr: float = Field(
        ..., description="Transit-room nightly rate in MYR."
    )
    message: str


# ---------------------------------------------------------------------------
# Traveler itinerary (multi-modal dashboard snapshot)
# ---------------------------------------------------------------------------


class TravelerInfo(BaseModel):
    """The active traveler profile driving the dashboard."""

    id: int
    name: str
    contact_email: str
    traveler_type: TravelerType | str = Field(
        ...,
        description=(
            "Canonical persona: leisure | business | student | family "
            "(legacy aliases are accepted and normalized by the agents)."
        ),
    )


class ItineraryFlight(BaseModel):
    """Flight leg with live status mirrored from the Atlas sandbox."""

    pnr: str
    flight_number: str
    origin: str
    destination: str
    status: str = Field(..., description="ON_TIME | DELAYED | CANCELLED")
    scheduled_departure: Optional[datetime] = None
    scheduled_arrival: datetime
    estimated_arrival: datetime
    delay_minutes: int = 0


class ItineraryGrab(BaseModel):
    """Original ride-hailing leg timed off the flight arrival."""

    booking_id: str
    pickup_time: datetime
    pickup_location: str


class ItineraryKtm(BaseModel):
    """Original onward rail leg timed off the flight arrival."""

    ticket_id: str
    train_number: str
    ticket_class: str
    origin: str
    destination: str
    departure_time: datetime


class TransitSegment(BaseModel):
    """One ordered ground-transit segment of the KLIA -> hotel journey.

    Ground transit is returned as an array of these segments
    (``ground_legs: list[TransitSegment]``):

    * ``business`` traveler -> ONE segment: the Executive Grab
      (KLIA -> Hotel).
    * ``student`` traveler -> TWO segments: the KTM train
      (KLIA/KL Sentral -> station) AND the standard last-mile Grab
      (station -> Hotel); the hotel ETA is the arrival of the second
      segment.
    """

    mode: str = Field(..., description="GRAB | KTM.")
    origin: str = Field(..., description="Segment start (pickup point/station).")
    destination: str = Field(..., description="Segment end (station/hotel).")
    time: datetime = Field(
        ..., description="Pickup time (Grab) or departure time (rail)."
    )
    arrival_time: Optional[datetime] = Field(
        None,
        description=(
            "Projected arrival at this segment's destination. On the final "
            "segment this equals the sequentially computed hotel ETA."
        ),
    )
    service_tier: str = Field(
        "",
        description=(
            "Vehicle/service class: EXECUTIVE for business Grab rides, "
            "STANDARD for last-mile rides, ticket class for rail."
        ),
    )
    detail: str = Field("", description="Human-readable note for the segment.")
    last_mile: bool = Field(
        False,
        description="True for the appended station -> hotel connection.",
    )


class ItineraryHotel(BaseModel):
    """Accommodation reservation with its late-arrival penalty rules."""

    booking_id: int
    hotel_name: str
    original_check_in: datetime
    no_show_deadline: datetime
    hourly_late_penalty: float = Field(..., description="MYR per hour late.")
    currency: str = "MYR"


class ItineraryResponse(BaseModel):
    """One traveler's complete multi-modal itinerary.

    Assembled from the relational DB (flight + hotel bookings) and the live
    sandbox store (Grab/KTM ground legs keyed by PNR), with flight times
    refreshed from the Atlas sandbox so delays show up immediately.
    """

    traveler: TravelerInfo
    trip_id: str = Field(..., description="Correlation id / PNR for streams.")
    flight: ItineraryFlight
    grab: Optional[ItineraryGrab] = None
    ktm: Optional[ItineraryKtm] = None
    hotel: Optional[ItineraryHotel] = None
    ground_legs: list[TransitSegment] = Field(
        default_factory=list,
        description=(
            "Assigned ground-transit segments in journey order: one "
            "Executive Grab segment for business travelers, or the KTM "
            "train plus a last-mile standard Grab for students. The hotel "
            "ETA is the arrival_time of the final segment."
        ),
    )
