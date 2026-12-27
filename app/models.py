from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import (
    String, Integer, Float, Boolean, Numeric,
    DateTime, JSON, ForeignKey, UniqueConstraint,
    Index, text
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


def new_id():
    return str(uuid4())


def utcnow():
    return datetime.now(timezone.utc)


class User(Base):

    __tablename__ = "users"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=new_id
    )

    role: Mapped[str] = mapped_column(
        String(20), nullable=False, index=True
    )

    capacity: Mapped[int] = mapped_column(
        Integer, default=0
    )

    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)

    created_at = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class Order(Base):

    __tablename__ = "orders"

    __table_args__ = (
        UniqueConstraint(
            "customer_id",
            "idempotency_key",
            name="uq_customer_idempotency"
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=new_id
    )

    customer_id: Mapped[str] = mapped_column(
        ForeignKey("users.id"), index=True
    )

    restaurant_id: Mapped[str] = mapped_column(
        ForeignKey("users.id"), index=True
    )

    rider_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id"), index=True
    )

    status: Mapped[str] = mapped_column(
        String(20), default="PLACED", index=True
    )

    total = mapped_column(Numeric(12, 2), nullable=False)

    items = mapped_column(JSON, default=list)

    paid: Mapped[bool] = mapped_column(
        Boolean, default=False
    )

    pickup_lat: Mapped[float] = mapped_column(Float)
    pickup_lng: Mapped[float] = mapped_column(Float)

    dropoff_lat: Mapped[float] = mapped_column(Float)
    dropoff_lng: Mapped[float] = mapped_column(Float)

    idempotency_key: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64))

    created_at = mapped_column(
        DateTime(timezone=True), default=utcnow
    )

    updated_at = mapped_column(
        DateTime(timezone=True), default=utcnow
    )

    paid_at = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    ready_at = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    assigned_at = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class DispatchJob(Base):

    __tablename__ = "dispatch_jobs"

    order_id: Mapped[str] = mapped_column(
        ForeignKey("orders.id"), primary_key=True
    )

    available_at = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )

    attempts: Mapped[int] = mapped_column(
        Integer, default=0
    )


class RiderOffer(Base):

    __tablename__ = "rider_offers"

    __table_args__ = (
        Index(
            "uq_pending_offer_per_order",
            "order_id",
            unique=True,
            postgresql_where=text("status = 'PENDING'")
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=new_id
    )

    order_id: Mapped[str] = mapped_column(
        ForeignKey("orders.id"), index=True
    )

    rider_id: Mapped[str] = mapped_column(
        ForeignKey("users.id"), index=True
    )

    status: Mapped[str] = mapped_column(
        String(20), default="PENDING"
    )

    created_at = mapped_column(
        DateTime(timezone=True), default=utcnow
    )

    expires_at = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class PaymentEvent(Base):

    __tablename__ = "payment_events"

    id: Mapped[str] = mapped_column(
        String(200), primary_key=True
    )

    order_id: Mapped[str] = mapped_column(
        ForeignKey("orders.id"), index=True
    )

    amount = mapped_column(Numeric(12, 2))

    created_at = mapped_column(
        DateTime(timezone=True), default=utcnow
    )