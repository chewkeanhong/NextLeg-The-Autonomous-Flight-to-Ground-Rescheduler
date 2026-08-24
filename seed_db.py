"""Database seeding script for NextLeg.

Creates all tables and populates the SQLite database with 2 realistic traveler
profiles flying into KLIA (Kuala Lumpur International Airport) with hotel
bookings in KL and Seremban, respectively.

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
        # User 1: Aiman Hafiz – Business traveler, Singapore → KL
        # ------------------------------------------------------------------
        user1 = User(
            name="Aiman Hafiz",
            contact_email="aiman.hafiz@corpmail.my",
            traveler_type="business",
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
            # Logical chain: 15:00 arrival + 40m immigration/baggage Grab
            # pickup + ~60m KLIA->KL drive = 16:40 planned hotel arrival.
            original_check_in=datetime(2026, 9, 5, 16, 40, tzinfo=_MYT),
            hourly_late_penalty=35.00,  # MYR per hour
            no_show_deadline=datetime(2026, 9, 5, 23, 0, tzinfo=_MYT),
        )
        user1.flight_bookings.append(flight1)
        user1.hotel_bookings.append(hotel1)
        session.add(user1)

        # ------------------------------------------------------------------
        # User 2: Priya Nair – Student traveler, Jakarta → KLIA, hotel in
        #          Seremban (cheaper regional accommodation).
        # ------------------------------------------------------------------
        user2 = User(
            name="Priya Nair",
            contact_email="priya.nair@student.um.edu.my",
            traveler_type="student",
        )
        flight2 = FlightBooking(
            pnr="ATLASKL2",
            flight_number="OD321",
            origin="CGK",
            destination="KUL",
            scheduled_arrival=datetime(2026, 9, 5, 18, 30, tzinfo=_MYT),
            current_status="ON_TIME",
        )
        hotel2 = HotelBooking(
            hotel_name="Royale Bintang Seremban",
            contact_email="reservations@royalebintangseremban.com",
            # Logical chain: 18:30 arrival + 45m Grab to KL Sentral + ~75m
            # transfer/KTM ride = 21:00 planned hotel arrival in Seremban.
            original_check_in=datetime(2026, 9, 5, 21, 0, tzinfo=_MYT),
            hourly_late_penalty=20.00,  # MYR per hour (budget hotel)
            # Strict regional-hotel policy: unclaimed rooms release early, so
            # larger simulated delays push this case into escalation.
            no_show_deadline=datetime(2026, 9, 5, 22, 0, tzinfo=_MYT),
        )
        user2.flight_bookings.append(flight2)
        user2.hotel_bookings.append(hotel2)
        session.add(user2)

        await session.commit()

    print("[OK] Database seeded successfully with 2 travelers:")
    print("  1. Aiman Hafiz  - SIN->KUL, Grand Hyatt KL (business)")
    print("  2. Priya Nair   - CGK->KUL, Royale Bintang Seremban (student)")
    print()
    print("Demo scenarios (auto-injected by the environment simulator):")
    print("  * ATLASKL1 45-120 min delay -> late fee negotiation (APPROVED)")
    print("  * ATLASKL2 45-120 min delay -> can breach the 22:00 no-show")
    print("    cutoff and ESCALATE to protect the Seremban booking")


if __name__ == "__main__":
    asyncio.run(seed())
