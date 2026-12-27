import json
import os
import logging

import httpx

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, AliasChoices
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import current_user
from app.database import get_db, SessionLocal
from app.models import Order, User, utcnow
from app.tracking import tracking_snapshot


router = APIRouter(
    prefix="/api/support",
    tags=["AI Support"]
)

logger = logging.getLogger(__name__)


class SupportRequest(BaseModel):

    order_id: str | None = Field(
        default=None,
        max_length=100
    )

    question: str = Field(
        min_length=1,
        max_length=1000,
        validation_alias=AliasChoices(
            "question",
            "message"
        )
    )


def elapsed_seconds(timestamp):

    if timestamp is None:
        return 0

    return max(
        0,
        int((utcnow() - timestamp).total_seconds())
    )


def classify_delay(order, tracking):

    status = order.status

    if status == "DELIVERED":

        return {
            "reason": "DELIVERED",
            "description": "The order has been delivered.",
            "is_delayed": False
        }

    if status in ("CANCELLED", "CANCELED"):

        return {
            "reason": "CANCELLED",
            "description": "The order was cancelled.",
            "is_delayed": False
        }

    if not order.paid:

        return {
            "reason": "PAYMENT_PENDING",
            "description": "Payment confirmation is pending.",
            "is_delayed": elapsed_seconds(
                order.created_at
            ) > 300
        }

    if status == "PLACED":

        return {
            "reason": "RESTAURANT_ACCEPTANCE_PENDING",
            "description": (
                "The restaurant has not accepted "
                "the order yet."
            ),
            "is_delayed": elapsed_seconds(
                order.paid_at or order.created_at
            ) > 600
        }

    if status == "ACCEPTED":

        return {
            "reason": "FOOD_PREPARATION",
            "description": (
                "The restaurant is preparing the order."
            ),
            "is_delayed": elapsed_seconds(
                order.updated_at
            ) > 1200
        }

    if status == "READY" and not order.rider_id:

        return {
            "reason": "RIDER_ASSIGNMENT_PENDING",
            "description": (
                "Food is ready. Rider assignment "
                "is still pending."
            ),
            "is_delayed": elapsed_seconds(
                order.ready_at
            ) > 60
        }

    if tracking["rider_online"] is False:

        return {
            "reason": "RIDER_OFFLINE",
            "description": (
                "No recent rider location update "
                "is available."
            ),
            "is_delayed": None
        }

    if tracking["rider_online"] is None:

        return {
            "reason": "LOCATION_UNAVAILABLE",
            "description": (
                "The rider's current location "
                "cannot be confirmed."
            ),
            "is_delayed": None
        }

    if status == "READY":

        return {
            "reason": "PICKUP_PENDING",
            "description": (
                "A rider is assigned but pickup "
                "has not been confirmed."
            ),
            "is_delayed": elapsed_seconds(
                order.assigned_at
            ) > 600
        }

    if status == "PICKED_UP":

        return {
            "reason": "DELIVERY_IN_PROGRESS",
            "description": (
                "The rider has picked up the order. "
                "Delivery is in progress."
            ),
            "is_delayed": elapsed_seconds(
                order.updated_at
            ) > 1800
        }

    return {
        "reason": "UNKNOWN",
        "description": "The delay reason cannot be confirmed.",
        "is_delayed": None
    }


def get_order_context(order_id):

    with SessionLocal() as db:

        order = db.get(Order, order_id)

        if order is None:

            raise HTTPException(
                status_code=404,
                detail="Order not found"
            )

        tracking = tracking_snapshot(order)

        delay = classify_delay(
            order,
            tracking
        )

        return {
            "order_id": order.id,
            "status": order.status,
            "paid": order.paid,
            "rider_assigned": order.rider_id is not None,
            "eta_seconds": tracking["eta_seconds"],
            "eta_minutes": tracking["eta_minutes"],
            "delay": delay
        }


def fallback_intent(question):

    question = question.lower()

    delay_words = [
        "late",
        "delay",
        "why",
        "waiting",
        "slow",
        "taking so long"
    ]

    if any(word in question for word in delay_words):
        return "delay"

    return "status"


def choose_support_intent(question):

    api_key = os.getenv("OPENAI_API_KEY")

    if not api_key:

        return fallback_intent(question), "local_fallback"

    model = os.getenv(
        "OPENAI_MODEL",
        "gpt-5.4-mini"
    )

    tools = [
        {
            "type": "function",
            "name": "get_order_context",
            "description": (
                "Retrieve verified order status "
                "or operational delay information."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "intent": {
                        "type": "string",
                        "enum": ["status", "delay"]
                    }
                },
                "required": ["intent"],
                "additionalProperties": False
            },
            "strict": True
        }
    ]

    try:

        response = httpx.post(
            "https://api.openai.com/v1/responses",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json"
            },
            json={
                "model": model,
                "instructions": (
                    "You are an order support assistant. "
                    "Choose the correct intent using "
                    "the provided function. "
                    "Never invent order information."
                ),
                "input": question,
                "tools": tools,
                "tool_choice": {
                    "type": "function",
                    "name": "get_order_context"
                },
                "parallel_tool_calls": False,
                "max_output_tokens": 300,
                "store": False
            },
            timeout=12
        )

        response.raise_for_status()

        for item in response.json().get("output", []):

            if (
                item.get("type") == "function_call"
                and item.get("name") == "get_order_context"
            ):

                arguments = json.loads(
                    item["arguments"]
                )

                intent = arguments.get("intent")

                if intent in ("status", "delay"):

                    return intent, "llm_tool_call"

    except (httpx.HTTPError, ValueError, KeyError, TypeError):

        logger.warning(
            "AI service unavailable; using local support"
        )

    return fallback_intent(question), "local_fallback"


def build_answer(context, intent):

    status = context["status"]

    answer = f"Your current order status is {status}. "

    if intent == "delay":

        answer += context["delay"]["description"] + " "

        delayed = context["delay"]["is_delayed"]

        if delayed is True:

            answer += (
                "This stage has exceeded our "
                "operational waiting threshold. "
            )

        elif delayed is False:

            answer += (
                "No operational delay has been "
                "confirmed at this stage. "
            )

        else:

            answer += (
                "The available information is "
                "insufficient to confirm a delay. "
            )

    else:

        answer += context["delay"]["description"] + " "

    if context["eta_minutes"] is not None:

        if status != "DELIVERED":

            answer += (
                f"Estimated delivery time: "
                f"{context['eta_minutes']} minutes."
            )

    elif status not in (
        "DELIVERED",
        "CANCELLED",
        "CANCELED"
    ):

        answer += (
            "A reliable ETA is not currently available."
        )

    return answer.strip()


@router.post("/ask")
def ask_support(
    payload: SupportRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db)
):

    if user.role not in ("customer", "admin"):

        raise HTTPException(
            status_code=403,
            detail="Access denied"
        )

    if payload.order_id:

        order = db.get(Order, payload.order_id)

    elif user.role == "customer":

        order = db.scalar(
            select(Order)
            .where(Order.customer_id == user.id)
            .order_by(Order.created_at.desc())
            .limit(1)
        )

    else:

        raise HTTPException(
            status_code=400,
            detail="Order ID required"
        )

    if order is None:

        raise HTTPException(
            status_code=404,
            detail="Order not found"
        )

    if (
        user.role == "customer"
        and order.customer_id != user.id
    ):

        raise HTTPException(
            status_code=403,
            detail="Access denied"
        )

    order_id = order.id

    db.close()

    intent, mode = choose_support_intent(
        payload.question
    )

    context = get_order_context(order_id)

    return {
        "answer": build_answer(context, intent),
        "order_id": order_id,
        "status": context["status"],
        "delay_reason": context["delay"]["reason"],
        "is_delayed": context["delay"]["is_delayed"],
        "eta_minutes": context["eta_minutes"],
        "mode": mode,
        "tools_used": ["get_order_context"]
    }