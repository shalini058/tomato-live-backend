
import hashlib
import hmac
import time
import re

from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.models import Order, PaymentEvent, utcnow


router = APIRouter(
    prefix="/api/payments",
    tags=["Payments"]
)

SIGNATURE_TOLERANCE_SECONDS = 300


class PaymentData(BaseModel):

    order_id: str = Field(min_length=1, max_length=36)

    amount: Decimal = Field(
        gt=0,
        max_digits=12,
        decimal_places=2
    )


class PaymentWebhook(BaseModel):

    id: str = Field(min_length=1, max_length=200)

    type: Literal["payment.succeeded"]

    data: PaymentData


def verify_signature(raw_body, signature):

    if not signature:

        raise HTTPException(
            status_code=401,
            detail="Missing payment signature"
        )

    try:

        values = {}

        for part in signature.split(","):

            key, value = part.strip().split("=", 1)

            if key in values:
                raise ValueError()

            values[key] = value

        timestamp_text = values["t"]
        received_signature = values["v1"]

        if not timestamp_text.isdigit():
            raise ValueError()

        if not re.fullmatch(
            r"[a-fA-F0-9]{64}",
            received_signature
        ):
            raise ValueError()

        timestamp = int(timestamp_text)

    except (ValueError, KeyError):

        raise HTTPException(
            status_code=401,
            detail="Invalid signature format"
        )

    if abs(time.time() - timestamp) > SIGNATURE_TOLERANCE_SECONDS:

        raise HTTPException(
            status_code=401,
            detail="Webhook timestamp expired or invalid"
        )

    signed_payload = (
        timestamp_text.encode("utf-8")
        + b"."
        + raw_body
    )

    expected_signature = hmac.new(
        settings.payment_webhook_secret.encode("utf-8"),
        signed_payload,
        hashlib.sha256
    ).hexdigest()

    if not hmac.compare_digest(
        expected_signature,
        received_signature.lower()
    ):

        raise HTTPException(
            status_code=401,
            detail="Invalid payment signature"
        )


async def read_webhook(request: Request):

    raw_body = await request.body()

    if len(raw_body) > 65536:

        raise HTTPException(
            status_code=413,
            detail="Webhook payload too large"
        )

    verify_signature(
        raw_body,
        request.headers.get("X-Signature")
    )

    try:

        return PaymentWebhook.model_validate_json(raw_body)

    except ValidationError:

        raise HTTPException(
            status_code=422,
            detail="Invalid payment event"
        )


@router.post("/webhook")
def payment_webhook(
    event: PaymentWebhook = Depends(read_webhook),
    db: Session = Depends(get_db)
):

    order = db.scalar(
        select(Order)
        .where(Order.id == event.data.order_id)
        .with_for_update()
    )

    if order is None:

        raise HTTPException(
            status_code=404,
            detail="Order not found"
        )

    existing = db.get(PaymentEvent, event.id)

    if existing is not None:

        if (
            existing.order_id != order.id
            or existing.amount != event.data.amount
        ):

            raise HTTPException(
                status_code=409,
                detail="Conflicting payment event ID"
            )

        return {
            "received": True,
            "duplicate": True,
            "order_id": order.id
        }

    if event.data.amount != order.total:

        raise HTTPException(
            status_code=409,
            detail="Payment amount does not match order total"
        )

    if order.status == "CANCELLED":

        raise HTTPException(
            status_code=409,
            detail="Cannot process payment for cancelled order"
        )

    statement = insert(PaymentEvent).values(
        id=event.id,
        order_id=order.id,
        amount=event.data.amount,
        created_at=utcnow()
    ).on_conflict_do_nothing(
        index_elements=["id"]
    ).returning(PaymentEvent.id)

    inserted = db.execute(statement).scalar_one_or_none()

    if inserted is None:

        existing = db.get(PaymentEvent, event.id)

        if (
            existing.order_id != order.id
            or existing.amount != event.data.amount
        ):

            raise HTTPException(
                status_code=409,
                detail="Conflicting payment event ID"
            )

        return {
            "received": True,
            "duplicate": True,
            "order_id": order.id
        }

    already_paid = order.paid

    if not already_paid:

        order.paid = True
        order.paid_at = utcnow()
        order.updated_at = utcnow()

    db.commit()

    return {
        "received": True,
        "duplicate": already_paid,
        "order_id": order.id,
        "payment_status": "succeeded"
    }
