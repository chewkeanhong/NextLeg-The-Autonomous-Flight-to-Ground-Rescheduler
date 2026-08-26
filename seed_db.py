"""Database seeding script for NextLeg.

Creates all tables and populates the SQLite database with the single demo
traveler flying into KLIA (Kuala Lumpur International Airport) with a hotel
booking in KL.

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
        # The single demo traveler: Aiman Hafiz - Business, Singapore -> KL
        # ------------------------------------------------------------------
        user1 = User(
            name="Aiman Hafiz",
            contact_email="aiman.hafiz@corpmail.my",
            traveler_type="business",
            # Strict autonomy budget read from SQLite by the HospitalityAgent.
            auto_approve_limit=100.0,
        )
        flight1 = FlightBooking(
            pnr="ATLASKL1",
            flight_number="MH603",
            origin="SIN",
            destination="KUL",
            scheduled_arrival=datetime(2026, 9, 5, 15, 0, tzinfo=_MYT),
            current_status="ON_TIME",
        )
        hotel1 = HotelBooking(
            hotel_name="Grand Hyatt Kuala Lumpur",
            contact_email="frontdesk@grandhyattkl.com",
            # Chronological ground chain off the 15:00 arrival: 15:40 KTM
            # from KLIA -> 16:10 KL Sentral -> 16:30 last-mile Grab ->
            # ~16:40 at the hotel + 10m lobby walk = 16:50 check-in.
            original_check_in=datetime(2026, 9, 5, 16, 50, tzinfo=_MYT),
            hourly_late_penalty=35.00,  # MYR per hour
            no_show_deadline=datetime(2026, 9, 5, 23, 0, tzinfo=_MYT),
        )
        user1.flight_bookings.append(flight1)
        user1.hotel_bookings.append(hotel1)
        session.add(user1)

        await session.commit()

    print("[OK] Database seeded successfully with the single demo traveler:")
    print("  1. Aiman Hafiz  - SIN->KUL, Grand Hyatt KL (business)")
    print()
    print("Demo scenario (auto-injected by the environment simulator):")
    print("  * ATLASKL1 45-120 min delay -> autonomous reschedule + late")
    print("    fee negotiation against the MYR 100.00 auto-approve limit")


if __name__ == "__main__":
    asyncio.run(seed())
