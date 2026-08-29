"""Database seeding script for NextLeg.

Creates all tables and populates the SQLite database with the single demo
traveler (Aiman Hafiz), flying LHR->SIN with a hotel booking in KL. His
already-booked onward SIN->SZB connecting flight and its live Atlas
rebooking live in app/services/mock_store.py's ATLASKL1 fixture, not here -
SQLite only tracks the CURRENT leg (the environment simulator disrupts it,
and app/services/agent_engine.py's _persist_rebooked_flight permanently
updates this same row to OD817 once stage 1's rebooking is confirmed).

Run standalone:
    python seed_db.py

Or import and call :func:`seed` programmatically.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from app.database import Base, async_session_factory, engine
from app.models.db_models import FlightBooking, HotelBooking, User

# Malaysia Time (UTC+8)
_MYT = timezone(timedelta(hours=8))


async def seed() -> None:
    """Drop-and-recreate all tables, then insert seed data."""

    # Recreate schema from scratch (safe for dev/demo).
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)

    async with async_session_factory() as session:
        # ------------------------------------------------------------------
        # The single demo traveler: Aiman Hafiz - Business, London -> KL
        # (via Singapore, connecting onward to Subang)
        # ------------------------------------------------------------------
        user1 = User(
            name="Aiman Hafiz",
            contact_email="aiman.hafiz@corpmail.my",
            traveler_type="business",
            # Strict autonomy budget read from SQLite by the HospitalityAgent.
            auto_approve_limit=100.0,
        )
        # The tracked leg starts as the INBOUND long-haul flight (LHR->SIN) -
        # the one the environment simulator's stage-1 trigger disrupts.
        # app/services/agent_engine.py permanently rewrites this SAME row to
        # OD817 once the missed-connection rebooking is confirmed, so the
        # Live Itinerary panel picks up the new flight automatically on its
        # next fetch - no separate PNR involved.
        flight1 = FlightBooking(
            pnr="ATLASKL1",
            flight_number="SQ322",
            origin="LHR",
            destination="SIN",
            scheduled_arrival=datetime(2026, 9, 4, 9, 30, tzinfo=_MYT),
            current_status="ON_TIME",
        )
        hotel1 = HotelBooking(
            hotel_name="Grand Hyatt Kuala Lumpur",
            contact_email="frontdesk@grandhyattkl.com",
            # Baseline plan assuming the ORIGINAL onward connection (TR474,
            # landing SZB 13:10) makes it on time: 13:10 + 30m immigration +
            # 10m baggage => 13:50 ground-ready -> Grab -> ~41m real driving
            # time (SZB -> Grand Hyatt KL, OSRM) + 10m lobby walk => ~14:41
            # check-in. Stage 1's missed connection (rebooked onto OD817,
            # 21:00 arrival) blows well past this baseline, which is exactly
            # what drives the HospitalityAgent's late-checkin negotiation.
            original_check_in=datetime(2026, 9, 4, 14, 41, tzinfo=_MYT),
            hourly_late_penalty=35.00,  # MYR per hour
            no_show_deadline=datetime(2026, 9, 4, 23, 0, tzinfo=_MYT),
        )
        user1.flight_bookings.append(flight1)
        user1.hotel_bookings.append(hotel1)
        session.add(user1)

        await session.commit()

    print("[OK] Database seeded successfully with the single demo traveler:")
    print("  1. Aiman Hafiz  - LHR->SIN (SQ322), connecting SIN->SZB (TR474),")
    print("     Grand Hyatt KL (business)")
    print()
    print("Demo scenario (auto-injected by the environment simulator):")
    print("  * Stage 1 (~5s after connect): SQ322 delayed -> misses booked")
    print("    TR474 -> real Atlas Sandbox rebooking onto OD817 (persisted:")
    print("    this row becomes OD817 from then on) -> ground transit +")
    print("    late-checkin negotiation replanned off OD817's SZB arrival")
    print("  * Stage 2 (~30s after stage 1 completes): a second delay lands")
    print("    on OD817 itself -> ground transit + hotel reschedule again")


if __name__ == "__main__":
    asyncio.run(seed())
