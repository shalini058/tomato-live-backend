import logging

from datetime import timedelta
from threading import Event

from fastapi import APIRouter, Depends, HTTPException
from redis.exceptions import RedisError
from sqlalchemy import select, func
from sqlalchemy.orm import Session

from app.config import settings
from app.database import SessionLocal, get_db
from app.models import (
    User,
    Order,
    RiderOffer,
    DispatchJob,
    utcnow
)
from app.auth import require_roles
from app.locations import redis_client, rider_is_online
from app.orders import order_json


router = APIRouter(
    prefix="/api/riders",
    tags=["Dispatch"]
)

logger = logging.getLogger(__name__)

ACTIVE_STATUSES = ["READY", "PICKED_UP"]


def active_order_count(db, rider_id):

    return db.scalar(
        select(func.count(Order.id)).where(
            Order.rider_id == rider_id,
            Order.status.in_(ACTIVE_STATUSES)
        )
    ) or 0


def pending_offer_count(db, rider_id):

    return db.scalar(
        select(func.count(RiderOffer.id)).where(
            RiderOffer.rider_id == rider_id,
            RiderOffer.status == "PENDING",
            RiderOffer.expires_at > utcnow()
        )
    ) or 0


def nearest_online_riders(order):

    riders = redis_client.geosearch(
        "riders:geo",
        longitude=order.pickup_lng,
        latitude=order.pickup_lat,
        radius=settings.dispatch_radius_km,
        unit="km",
        sort="ASC"
    )

    if not riders:
        return []

    online_keys = [
        f"rider:online:{rider_id}"
        for rider_id in riders
    ]

    online_values = redis_client.mget(online_keys)

    return [
        rider_id
        for rider_id, online in zip(riders, online_values)
        if online
    ]


def process_dispatch_job(db, job):

    order = db.scalar(
        select(Order)
        .where(Order.id == job.order_id)
        .with_for_update()
    )

    if (
        order is None
        or order.status != "READY"
        or order.rider_id is not None
    ):
        db.delete(job)
        return

    now = utcnow()

    pending_offer = db.scalar(
        select(RiderOffer).where(
            RiderOffer.order_id == order.id,
            RiderOffer.status == "PENDING"
        )
    )

    if pending_offer:

        if pending_offer.expires_at > now:

            job.available_at = pending_offer.expires_at
            return

        pending_offer.status = "EXPIRED"

        db.flush()

    previous_offers = db.scalars(
        select(RiderOffer)
        .where(RiderOffer.order_id == order.id)
        .order_by(RiderOffer.created_at)
    ).all()

    history = {
        offer.rider_id: offer.created_at
        for offer in previous_offers
    }

    candidate_ids = nearest_online_riders(order)

    candidate_ids.sort(
        key=lambda rider_id: (
            rider_id in history,
            history.get(rider_id, now)
        )
    )

    for rider_id in candidate_ids:

        rider = db.scalar(
            select(User)
            .where(
                User.id == rider_id,
                User.role == "rider"
            )
            .with_for_update(skip_locked=True)
        )

        if rider is None:
            continue

        active = active_order_count(db, rider.id)

        reserved = pending_offer_count(db, rider.id)

        if active + reserved >= rider.capacity:
            continue

        if not rider_is_online(rider.id):
            continue

        offered_at = utcnow()

        expiry = offered_at + timedelta(
            seconds=settings.offer_expiry_seconds
        )

        offer = RiderOffer(
            order_id=order.id,
            rider_id=rider.id,
            status="PENDING",
            created_at=offered_at,
            expires_at=expiry
        )

        db.add(offer)

        job.available_at = expiry
        job.attempts += 1

        return

    job.available_at = utcnow() + timedelta(seconds=2)


def process_next_job():

    with SessionLocal.begin() as db:

        job = db.scalar(
            select(DispatchJob)
            .where(
                DispatchJob.available_at <= utcnow()
            )
            .order_by(DispatchJob.available_at)
            .limit(1)
            .with_for_update(skip_locked=True)
        )

        if job is None:
            return False

        process_dispatch_job(db, job)

        return True


def run_dispatch_worker(stop_event: Event):

    logger.info("Dispatch worker started")

    while not stop_event.is_set():

        try:

            processed = process_next_job()

            if not processed:
                stop_event.wait(0.2)

        except Exception:

            logger.exception("Dispatch job failed; retrying")

            stop_event.wait(1)

    logger.info("Dispatch worker stopped")


@router.get("/{rider_id}/offers")
def get_offers(
    rider_id: str,
    user: User = Depends(require_roles("rider")),
    db: Session = Depends(get_db)
):

    if user.id != rider_id:

        raise HTTPException(
            status_code=403,
            detail="Access denied"
        )

    offers = db.scalars(
        select(RiderOffer)
        .join(Order, Order.id == RiderOffer.order_id)
        .where(
            RiderOffer.rider_id == rider_id,
            RiderOffer.status == "PENDING",
            RiderOffer.expires_at > utcnow(),
            Order.status == "READY",
            Order.rider_id.is_(None)
        )
        .order_by(RiderOffer.created_at)
    ).all()

    return {
        "offers": [
            {
                "offer_id": offer.id,
                "order_id": offer.order_id
            }
            for offer in offers
        ]
    }


@router.post("/{rider_id}/offers/{offer_id}/accept")
def accept_offer(
    rider_id: str,
    offer_id: str,
    user: User = Depends(require_roles("rider")),
    db: Session = Depends(get_db)
):

    if user.id != rider_id:

        raise HTTPException(
            status_code=403,
            detail="Access denied"
        )

    order_id = db.scalar(
        select(RiderOffer.order_id).where(
            RiderOffer.id == offer_id,
            RiderOffer.rider_id == rider_id
        )
    )

    if order_id is None:

        raise HTTPException(
            status_code=404,
            detail="Offer not found"
        )

    order = db.scalar(
        select(Order)
        .where(Order.id == order_id)
        .with_for_update()
    )

    offer = db.scalar(
        select(RiderOffer)
        .where(RiderOffer.id == offer_id)
        .with_for_update()
    )

    if order is None or offer is None:

        raise HTTPException(
            status_code=404,
            detail="Order or offer not found"
        )

    if (
        offer.status == "ACCEPTED"
        and order.rider_id == rider_id
    ):

        return order_json(order)

    if offer.status != "PENDING":

        raise HTTPException(
            status_code=409,
            detail="Offer is no longer available"
        )

    if order.rider_id is not None:

        raise HTTPException(
            status_code=409,
            detail="Order already assigned"
        )

    if order.status != "READY":

        raise HTTPException(
            status_code=409,
            detail="Order is not ready"
        )

    rider = db.scalar(
        select(User)
        .where(
            User.id == rider_id,
            User.role == "rider"
        )
        .with_for_update()
    )

    if rider is None:

        raise HTTPException(
            status_code=404,
            detail="Rider not found"
        )

    try:

        online = rider_is_online(rider.id)

    except RedisError:

        raise HTTPException(
            status_code=503,
            detail="Location service unavailable"
        )

    if not online:

        raise HTTPException(
            status_code=409,
            detail="Rider is offline"
        )

    if active_order_count(db, rider.id) >= rider.capacity:

        raise HTTPException(
            status_code=409,
            detail="Rider capacity exceeded"
        )

    now = utcnow()

    if offer.expires_at <= now:

        raise HTTPException(
            status_code=409,
            detail="Offer has expired"
        )

    order.rider_id = rider.id
    order.assigned_at = now
    order.updated_at = now

    offer.status = "ACCEPTED"

    db.commit()

    return order_json(order)