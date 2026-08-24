"""Pydantic data models for the NextLeg orchestrator."""

from app.models.db_models import FlightBooking, HotelBooking, User
from app.models.flight import (
    DisruptionRequest,
    FlightStatus,
    FlightStatusResponse,
)
from app.models.schemas import (
    HotelMessagePayload,
    MockHotelResponse,
    NegotiateCheckinRequest,
    NegotiationOutcome,
    NegotiationResult,
    PenaltyBreakdown,
)
from app.models.transit import (
    GrabRescheduleRequest,
    GrabRescheduleResponse,
    KTMRescheduleRequest,
    KTMRescheduleResponse,
)
from app.models.tripheal import (
    GroundLegResult,
    TripHealSummary,
)

__all__ = [
    "DisruptionRequest",
    "FlightStatus",
    "FlightStatusResponse",
    "GrabRescheduleRequest",
    "GrabRescheduleResponse",
    "KTMRescheduleRequest",
    "KTMRescheduleResponse",
    "GroundLegResult",
    "TripHealSummary",
    # Relational ORM models
    "User",
    "FlightBooking",
    "HotelBooking",
    # Hospitality schemas
    "HotelMessagePayload",
    "MockHotelResponse",
    "NegotiateCheckinRequest",
    "NegotiationOutcome",
    "NegotiationResult",
    "PenaltyBreakdown",
]
