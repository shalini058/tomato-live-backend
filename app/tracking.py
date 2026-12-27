import asyncio
import json
import math
import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
from redis.exceptions import RedisError

from app.database import SessionLocal, get_db
from app.models import Order, User
from app.auth import current_user
from app.locations import get_rider_location


router = APIRouter(
    prefix="/api/orders",
    tags=["Live Tracking"]
)

logger = logging.getLogger(__name__)

AVERAGE_SPEED_KMH = 25
ROAD_DISTANCE_FACTOR = 1.3

TERMINAL_STATUSES = ["DELIVERED", "CANCELLED"]


def distance_km(lat1, lng1, lat2, lng2):

    radius = 6371

    lat1 = math.radians(lat1)
    lat2 = math.radians(lat2)

    delta_lat = lat2 - lat1
    delta_lng = math.radians(lng2 - lng1)

    a = (
        math.sin(delta_lat / 2) ** 2
        + math.cos(lat1)
        * math.cos(lat2)
        * math.sin(delta_lng / 2) ** 2
    )

    a = min(1.0, max(0.0, a))

    return radius * 2 * math.asin(math.sqrt(a))


def calculate_eta(order, location):

    if order.status == "DELIVERED":
        return 0

    if order.status == "CANCELLED":
        return None

    if not location:
        return None

    lat = location["lat"]
    lng = location["lng"]

    if order.status == "READY":

        pickup_distance = distance_km(
            lat,
            lng,
            order.pickup_lat,
            order.pickup_lng
        )

        delivery_distance = distance_km(
            order.pickup_lat,
            order.pickup_lng,
            order.dropoff_lat,
            order.dropoff_lng
        )

        total_distance = (
            pickup_distance + delivery_distance
        )

    elif order.status == "PICKED_UP":

        total_distance = distance_km(
            lat,
            lng,
            order.dropoff_lat,
            order.dropoff_lng
        )

    else:
        return None

    road_distance = total_distance * ROAD_DISTANCE_FACTOR

    eta_seconds = round(
        road_distance / AVERAGE_SPEED_KMH * 3600
    )

    return max(0, eta_seconds)


def tracking_snapshot(order):

    location = None
    rider_online = None

    if (
        order.rider_id
        and order.status not in TERMINAL_STATUSES
    ):

        try:

            location = get_rider_location(
                order.rider_id
            )

            rider_online = location is not None

        except RedisError:

            logger.warning(
                "Rider location temporarily unavailable"
            )

    eta_seconds = calculate_eta(order, location)

    return {
        "order_id": order.id,
        "status": order.status,
        "paid": order.paid,
        "rider_id": order.rider_id,
        "rider_online": rider_online,
        "rider_location": location,
        "location": location,
        "eta_seconds": eta_seconds,
        "eta_minutes": (
            math.ceil(eta_seconds / 60)
            if eta_seconds is not None
            else None
        ),
        "eta_method": "distance_based_estimate",
        "updated_at": order.updated_at.isoformat()
    }


def read_tracking_snapshot(order_id):

    with SessionLocal() as db:

        order = db.get(Order, order_id)

        if order is None:
            return None

        return tracking_snapshot(order)


@router.get("/{order_id}/track")
def track_order(
    order_id: str,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db)
):

    order = db.get(Order, order_id)

    if order is None:

        raise HTTPException(
            status_code=404,
            detail="Order not found"
        )

    authorized = (
        user.role == "admin"
        or (
            user.role == "customer"
            and order.customer_id == user.id
        )
    )

    if not authorized:

        raise HTTPException(
            status_code=403,
            detail="Access denied"
        )

    initial_snapshot = tracking_snapshot(order)

    db.close()

    async def event_stream():

        previous = None
        snapshot = initial_snapshot
        heartbeat = 0

        yield "retry: 2000\n\n"

        while not await request.is_disconnected():

            if snapshot is None:
                break

            payload = json.dumps(snapshot)

            if payload != previous:

                yield f"event: tracking\ndata: {payload}\n\n"

                previous = payload
                heartbeat = 0

            else:

                heartbeat += 1

                if heartbeat >= 10:

                    yield ": heartbeat\n\n"

                    heartbeat = 0

            if snapshot["status"] in TERMINAL_STATUSES:
                break

            await asyncio.sleep(1)

            try:

                snapshot = await asyncio.to_thread(
                    read_tracking_snapshot,
                    order_id
                )

            except Exception:

                logger.exception("Tracking update failed")

                yield (
                    'event: error\n'
                    'data: {"message":"Tracking temporarily unavailable"}\n\n'
                )

                await asyncio.sleep(2)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no"
        }
    )