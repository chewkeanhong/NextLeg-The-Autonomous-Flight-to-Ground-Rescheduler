"""Human-in-the-loop approval routes (cost-bounded autonomy).

When the Hospitality Agent pauses because a penalty exceeds its autonomy
budget, the dashboard surfaces a ``REQUIRES_HUMAN_APPROVAL`` event. The
"Approve & Pay" action posts here, which releases the paused agent so it can
finalize the hotel negotiation.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field

from app.services.approval_gate import approval_gate

router = APIRouter(prefix="/api/agent", tags=["agent-approval"])


class ApprovePenaltyRequest(BaseModel):
    """Human approval for a paused high-penalty negotiation."""

    model_config = ConfigDict(
        json_schema_extra={"example": {"hotel_booking_id": 1}}
    )

    hotel_booking_id: int = Field(
        ..., description="Hotel booking whose paused negotiation to release."
    )


class ApprovePenaltyResponse(BaseModel):
    """Confirmation that the paused agent was released."""

    approved: bool
    hotel_booking_id: int
    message: str


@router.post(
    "/approve-penalty",
    response_model=ApprovePenaltyResponse,
    summary="Approve a high penalty and resume the paused Hospitality Agent",
)
async def approve_penalty(request: ApprovePenaltyRequest) -> ApprovePenaltyResponse:
    """Release the agent execution paused for this hotel booking.

    Returns 404 when no negotiation is currently awaiting approval for the
    given booking (nothing to unpause).
    """

    released = approval_gate.approve(request.hotel_booking_id)
    if not released:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                f"No pending approval for hotel booking "
                f"{request.hotel_booking_id}."
            ),
        )

    return ApprovePenaltyResponse(
        approved=True,
        hotel_booking_id=request.hotel_booking_id,
        message=(
            "Penalty approved. The Hospitality Agent has resumed and will "
            "finalize the late check-in negotiation with the hotel."
        ),
    )


@router.get(
    "/pending-approvals",
    summary="List hotel bookings with paused agent executions",
)
async def pending_approvals() -> dict[str, list[int]]:
    """Expose the currently paused negotiations (useful for demos/debug)."""

    return {"pending_hotel_booking_ids": approval_gate.pending_ids()}


class PendingApprovalResponse(BaseModel):
    """A genuinely still-open approval request, in the same shape the
    REQUIRES_HUMAN_APPROVAL stream event carries."""

    type: str = "REQUIRES_HUMAN_APPROVAL"
    hotel_booking_id: int
    hotel_name: str
    penalty_amount: float
    currency: str
    limit: float


@router.get(
    "/pending-approval/{trip_id}",
    response_model=PendingApprovalResponse | None,
    summary="Check whether trip_id has a genuinely still-open approval request",
)
async def pending_approval_for_trip(
    trip_id: str,
) -> PendingApprovalResponse | None:
    """Definitive "is anything actually still paused?" check for a trip.

    A REQUIRES_HUMAN_APPROVAL stream event only reaches a client that is
    connected at the moment it fires; one that connects afterward sees it
    only as replayed history (which must NOT reopen the approval modal, in
    case it was already resolved), or misses it entirely if it was never
    connected at all - e.g. it was on the Settings page when a profile
    change triggered the re-plan that produced it. Callers should use this
    endpoint (typically once, right after opening/reopening the trip
    stream) to recover a request that is still genuinely open regardless of
    how it was missed, rather than relying on having seen the live event.
    """

    found = approval_gate.find_by_trip(trip_id)
    if found is None:
        return None
    hotel_booking_id, entry = found
    return PendingApprovalResponse(
        hotel_booking_id=hotel_booking_id,
        hotel_name=entry.hotel_name,
        penalty_amount=entry.penalty_amount,
        currency=entry.currency,
        limit=entry.limit,
    )
