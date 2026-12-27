import hashlib
import json

from decimal import Decimal, InvalidOperation

from fastapi import (
    APIRouter, Depends, HTTPException, Header, Response
)
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.auth import current_user, require_roles
from app.database import get_db
from app.models import User, Order, DispatchJob, new_id, utcnow
from app.schemas import OrderCreate, OrderStatusUpdate, Point


router = APIRouter(prefix="/api/orders", tags=["Orders"])


TRANSITIONS = {
    "PLACED": {"ACCEPTED", "CANCELLED"},
    "ACCEPTED": {"READY", "CANCELLED"},
    "READY": {"PICKED_UP"},
    "PICKED_UP": {"DELIVERED"},
    "DELIVERED": set(),
    "CANCELLED": set()
}


def order_json(order):

    return {
        "id": order.id,
        "customer_id": order.customer_id,
        "restaurant_id": order.restaurant_id,
        "rider_id": order.rider_id,
        "status": order.status,
        "total": float(order.total),
        "paid": order.paid,
        "items": order.items,
        "pickup": {
            "lat": order.pickup_lat,
            "lng": order.pickup_lng
        },
        "dropoff": {
            "lat": order.dropoff_lat,
            "lng": order.dropoff_lng
        },
        "created_at": order.created_at,
        "updated_at": order.updated_at
    }


def check_order_access(order, user):

    allowed = (
        user.role == "admin"
        or user.id == order.customer_id
        or user.id == order.restaurant_id
        or user.id == order.rider_id
    )

    if not allowed:

        raise HTTPException(
            status_code=403,
            detail="Order access denied"
        )


def calculate_total(body):

    if body.total is not None:
        return body.total

    try:

        total = Decimal("0.00")

        for item in body.items:

            price = Decimal(str(
                item.get("unit_price", item.get("price"))
            ))

            quantity = Decimal(str(
                item.get("quantity", 1)
            ))

            if (
                not price.is_finite()
                or not quantity.is_finite()
                or price <= 0
                or quantity <= 0
                or quantity != quantity.to_integral_value()
            ):

                raise ValueError()

            total += price * quantity

        if total <= 0 or total > Decimal("9999999999.99"):
            raise ValueError()

        return total.quantize(Decimal("0.01"))

    except (ValueError, InvalidOperation, TypeError):

        raise HTTPException(
            status_code=422,
            detail="Provide a valid total or priced order items"
        )


@router.post("", status_code=201)
def create_order(
    body: OrderCreate,
    response: Response,
    idempotency_key: str = Header(
        alias="Idempotency-Key",
        min_length=1,
        max_length=128
    ),
    user: User = Depends(require_roles("customer")),
    db: Session = Depends(get_db)
):

    if body.customer_id and body.customer_id != user.id:

        raise HTTPException(
            status_code=403,
            detail="Customer identity mismatch"
        )

    request_hash = hashlib.sha256(
        json.dumps(
            body.model_dump(mode="json"),
            sort_keys=True
        ).encode()
    ).hexdigest()

    restaurant = db.get(User, body.restaurant_id)

    if restaurant is None or restaurant.role != "restaurant":

        raise HTTPException(
            status_code=404,
            detail="Restaurant not found"
        )

    total = calculate_total(body)

    if body.dropoff:

        dropoff = body.dropoff

    elif (
        body.dropoff_lat is not None
        or body.dropoff_lng is not None
    ):

        try:

            dropoff = Point(
                lat=body.dropoff_lat,
                lng=body.dropoff_lng
            )

        except ValueError:

            raise HTTPException(
                status_code=422,
                detail="Invalid delivery coordinates"
            )

    else:

        dropoff = Point(
            lat=restaurant.latitude,
            lng=restaurant.longitude
        )

    order_id = new_id()

    statement = insert(Order).values(
        id=order_id,
        customer_id=user.id,
        restaurant_id=restaurant.id,
        status="PLACED",
        total=total,
        items=body.items,
        paid=False,
        pickup_lat=restaurant.latitude,
        pickup_lng=restaurant.longitude,
        dropoff_lat=dropoff.lat,
        dropoff_lng=dropoff.lng,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        created_at=utcnow(),
        updated_at=utcnow()
    ).on_conflict_do_nothing(
        constraint="uq_customer_idempotency"
    ).returning(Order.id)

    created = db.execute(statement).scalar_one_or_none()

    db.commit()

    if created is not None:

        return order_json(
            db.get(Order, created)
        )

    existing = db.scalar(
        select(Order).where(
            Order.customer_id == user.id,
            Order.idempotency_key == idempotency_key
        )
    )

    if existing.request_hash != request_hash:

        raise HTTPException(
            status_code=409,
            detail="Idempotency key reused with different request"
        )

    response.status_code = 200

    return order_json(existing)


@router.get("/{order_id}")
def get_order(
    order_id: str,
    user: User = Depends(current_user),
    db: Session = Depends(get_db)
):

    order = db.get(Order, order_id)

    if order is None:

        raise HTTPException(
            status_code=404,
            detail="Order not found"
        )

    check_order_access(order, user)

    return order_json(order)


@router.post("/{order_id}/status")
def update_order_status(
    order_id: str,
    body: OrderStatusUpdate,
    user: User = Depends(current_user),
    db: Session = Depends(get_db)
):

    order = db.scalar(
        select(Order)
        .where(Order.id == order_id)
        .with_for_update()
    )

    if order is None:

        raise HTTPException(
            status_code=404,
            detail="Order not found"
        )

    check_order_access(order, user)

    new_status = body.status.strip().upper()

    if new_status == "CANCELED":
        new_status = "CANCELLED"

    permitted_roles = {
        "ACCEPTED": {"restaurant", "admin"},
        "READY": {"restaurant", "admin"},
        "PICKED_UP": {"rider", "admin"},
        "DELIVERED": {"rider", "admin"},
        "CANCELLED": {"customer", "restaurant", "admin"}
    }

    if new_status not in permitted_roles:

        raise HTTPException(
            status_code=422,
            detail="Unknown order status"
        )

    if user.role not in permitted_roles[new_status]:

        raise HTTPException(
            status_code=403,
            detail="Role cannot perform this transition"
        )

    if new_status == order.status:

        return order_json(order)

    if new_status not in TRANSITIONS.get(order.status, set()):

        raise HTTPException(
            status_code=409,
            detail=f"Invalid transition from {order.status} to {new_status}"
        )

    if new_status == "ACCEPTED" and not order.paid:

        raise HTTPException(
            status_code=409,
            detail="Payment must succeed before acceptance"
        )

    if new_status in {"PICKED_UP", "DELIVERED"}:

        if order.rider_id is None:

            raise HTTPException(
                status_code=409,
                detail="Order has no assigned rider"
            )

    order.status = new_status
    order.updated_at = utcnow()

    if new_status == "READY":

        order.ready_at = utcnow()

        db.add(
            DispatchJob(
                order_id=order.id,
                available_at=utcnow()
            )
        )

    db.commit()

    return order_json(order)