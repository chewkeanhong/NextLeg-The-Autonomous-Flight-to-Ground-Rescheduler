"""SQLAlchemy ORM models for the NextLeg relational layer.

Tables:
    - **users**: Traveler profiles linked to bookings.
    - **flight_bookings**: Atlas-tracked flight legs with live status.
    - **hotel_bookings**: Accommodation reservations with penalty/no-show rules.

All models inherit from :class:`app.database.Base` so they are automatically
included in ``Base.metadata.create_all``.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Float, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base, TZDateTime


class User(Base):
    """A traveler whose multi-modal itinerary we manage."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    contact_email: Mapped[str] = mapped_column(String(255), nullable=False)
    traveler_type: Mapped[str] = mapped_column(
        String(50), nullable=False, default="leisure",
        comment="leisure | business | student | family",
    )
    auto_approve_limit: Mapped[float] = mapped_column(
        Float, nullable=False, default=50.0,
        comment=(
            "Strict autonomy budget (MYR) for hotel late penalties; the "
            "HospitalityAgent reads this value from SQLite with no fallback"
        ),
    )

    # Relationships: eagerly traverse a user's complete itinerary.
    flight_bookings: Mapped[list["FlightBooking"]] = relationship(
        back_populates="user", cascade="all, delete-orphan", lazy="selectin",
    )
    hotel_bookings: Mapped[list["HotelBooking"]] = relationship(
        back_populates="user", cascade="all, delete-orphan", lazy="selectin",
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<User id={self.id} name={self.name!r}>"


class FlightBooking(Base):
    """An Atlas flight leg bound to a user's itinerary."""

    __tablename__ = "flight_bookings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False,
    )
    pnr: Mapped[str] = mapped_column(String(10), nullable=False, unique=True)
    flight_number: Mapped[str] = mapped_column(
        String(12), nullable=False, default="", comment="Marketing flight number"
    )
    origin: Mapped[str] = mapped_column(String(5), nullable=False, comment="IATA code")
    destination: Mapped[str] = mapped_column(String(5), nullable=False, comment="IATA code")
    scheduled_arrival: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)
    current_status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="ON_TIME",
        comment="ON_TIME | DELAYED | CANCELLED",
    )

    user: Mapped["User"] = relationship(back_populates="flight_bookings")

    def __repr__(self) -> str:  # pragma: no cover
        return f"<FlightBooking pnr={self.pnr!r} {self.origin}->{self.destination}>"


class HotelBooking(Base):
    """An accommodation reservation with late-arrival penalty rules."""

    __tablename__ = "hotel_bookings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False,
    )
    hotel_name: Mapped[str] = mapped_column(String(200), nullable=False)
    contact_email: Mapped[str] = mapped_column(String(255), nullable=False)
    original_check_in: Mapped[datetime] = mapped_column(
        TZDateTime, nullable=False,
    )
    hourly_late_penalty: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0,
        comment="MYR penalty per hour of late arrival",
    )
    no_show_deadline: Mapped[datetime] = mapped_column(
        TZDateTime, nullable=False,
        comment="After this time the booking is auto-cancelled",
    )

    user: Mapped["User"] = relationship(back_populates="hotel_bookings")

    def __repr__(self) -> str:  # pragma: no cover
        return f"<HotelBooking id={self.id} hotel={self.hotel_name!r}>"
