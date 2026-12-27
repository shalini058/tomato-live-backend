import hashlib
import hmac
import json
import random
import time
import uuid

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from datetime import timedelta

import httpx
import pytest

from app.database import SessionLocal
from app.models import RiderOffer, utcnow


BASE_URL = "http://127.0.0.1:8000"
WEBHOOK_SECRET = "whsec_aiopen_r2_test"


@pytest.fixture
def client():

    with httpx.Client(
        base_url=BASE_URL,
        timeout=20
    ) as session:

        yield session


def auth(actor):

    return {
        "Authorization": f"Bearer {actor['token']}"
    }


def create_actors(client, riders=2, capacity=2):

    near = {
        "lat": random.uniform(-50, 50),
        "lng": random.uniform(-150, 150)
    }

    response = client.post(
        "/api/eval/actors",
        json={
            "riders": riders,
            "restaurants": 1,
            "customers": 2,
            "near": near,
            "rider_capacity": capacity
        }
    )

    assert response.status_code in (200, 201), response.text

    actors = response.json()
    actors["near"] = near

    return actors


def order_payload(actors):

    near = actors["near"]

    return {
        "restaurant_id": actors["restaurants"][0]["id"],
        "total": 450,
        "items": [
            {
                "name": "Pizza",
                "quantity": 1,
                "price": 450
            }
        ],
        "dropoff": {
            "lat": near["lat"] + 0.01,
            "lng": near["lng"] + 0.01
        }
    }


def create_order(client, actors):

    headers = auth(actors["customers"][0])

    headers["Idempotency-Key"] = str(uuid.uuid4())

    response = client.post(
        "/api/orders",
        headers=headers,
        json=order_payload(actors)
    )

    assert response.status_code == 201, response.text

    return response.json()


def payment_request(
    client,
    order,
    event_id=None,
    forged=False,
    stale=False
):

    payload = {
        "id": event_id or str(uuid.uuid4()),
        "type": "payment.succeeded",
        "data": {
            "order_id": order["id"],
            "amount": order["total"]
        }
    }

    raw = json.dumps(
        payload,
        separators=(",", ":")
    ).encode()

    timestamp = int(time.time())

    if stale:
        timestamp -= 600

    secret = (
        "incorrect-secret"
        if forged
        else WEBHOOK_SECRET
    )

    signature = hmac.new(
        secret.encode(),
        str(timestamp).encode() + b"." + raw,
        hashlib.sha256
    ).hexdigest()

    return client.post(
        "/api/payments/webhook",
        headers={
            "X-Signature": (
                f"t={timestamp},v1={signature}"
            ),
            "Content-Type": "application/json"
        },
        content=raw
    )


def update_status(client, actor, order_id, status):

    return client.post(
        f"/api/orders/{order_id}/status",
        headers=auth(actor),
        json={"status": status}
    )


def prepare_order(client, actors):

    order = create_order(client, actors)

    payment = payment_request(client, order)

    assert payment.status_code == 200, payment.text

    restaurant = actors["restaurants"][0]

    for status in ["ACCEPTED", "READY"]:

        response = update_status(
            client,
            restaurant,
            order["id"],
            status
        )

        assert response.status_code == 200, response.text

    return order


def rider_ping(client, rider, location):

    response = client.post(
        f"/api/riders/{rider['id']}/location",
        headers=auth(rider),
        json=location
    )

    assert response.status_code == 200, response.text


def get_offers(client, rider):

    response = client.get(
        f"/api/riders/{rider['id']}/offers",
        headers=auth(rider)
    )

    assert response.status_code == 200

    return response.json()["offers"]


def wait_for_offer(client, rider, order_id):

    deadline = time.monotonic() + 10

    while time.monotonic() < deadline:

        for offer in get_offers(client, rider):

            if offer["order_id"] == order_id:

                return offer

        time.sleep(0.25)

    pytest.fail("Expected rider offer was not received")


def accept_offer(client, rider, offer):

    return client.post(
        f"/api/riders/{rider['id']}/offers/"
        f"{offer['offer_id']}/accept",
        headers=auth(rider)
    )


def read_order(client, actors, order_id):

    response = client.get(
        f"/api/orders/{order_id}",
        headers=auth(actors["customers"][0])
    )

    assert response.status_code == 200

    return response.json()


def parallel_requests(function, count):

    barrier = Barrier(count)

    def execute(index):

        barrier.wait(timeout=10)

        return function(index)

    with ThreadPoolExecutor(max_workers=count) as executor:

        return list(
            executor.map(execute, range(count))
        )


def test_authentication_required(client):

    response = client.get("/api/orders/test-id")

    assert response.status_code == 401


def test_customer_cannot_access_other_customer_order(client):

    actors = create_actors(client)

    order = create_order(client, actors)

    response = client.get(
        f"/api/orders/{order['id']}",
        headers=auth(actors["customers"][1])
    )

    assert response.status_code == 403


def test_customer_cannot_accept_order(client):

    actors = create_actors(client)

    order = create_order(client, actors)

    response = update_status(
        client,
        actors["customers"][0],
        order["id"],
        "ACCEPTED"
    )

    assert response.status_code == 403


def test_parallel_idempotent_order_creation(client):

    actors = create_actors(client)

    headers = auth(actors["customers"][0])

    headers["Idempotency-Key"] = str(uuid.uuid4())

    payload = order_payload(actors)

    def submit(index):

        return client.post(
            "/api/orders",
            headers=headers,
            json=payload
        )

    responses = parallel_requests(submit, 8)

    assert all(
        response.status_code in (200, 201)
        for response in responses
    )

    order_ids = {
        response.json()["id"]
        for response in responses
    }

    assert len(order_ids) == 1


def test_illegal_state_transition(client):

    actors = create_actors(client)

    order = create_order(client, actors)

    response = update_status(
        client,
        actors["restaurants"][0],
        order["id"],
        "READY"
    )

    assert response.status_code == 409


def test_payment_required_before_acceptance(client):

    actors = create_actors(client)

    order = create_order(client, actors)

    response = update_status(
        client,
        actors["restaurants"][0],
        order["id"],
        "ACCEPTED"
    )

    assert response.status_code == 409


def test_forged_payment_rejected(client):

    actors = create_actors(client)

    order = create_order(client, actors)

    response = payment_request(
        client,
        order,
        forged=True
    )

    assert response.status_code == 401

    stored = read_order(
        client,
        actors,
        order["id"]
    )

    assert stored["paid"] is False


def test_stale_payment_rejected(client):

    actors = create_actors(client)

    order = create_order(client, actors)

    response = payment_request(
        client,
        order,
        stale=True
    )

    assert response.status_code == 401


def test_payment_webhook_idempotency(client):

    actors = create_actors(client)

    order = create_order(client, actors)

    event_id = str(uuid.uuid4())

    first = payment_request(
        client,
        order,
        event_id=event_id
    )

    duplicate = payment_request(
        client,
        order,
        event_id=event_id
    )

    assert first.status_code == 200

    assert duplicate.status_code in (200, 409)

    stored = read_order(
        client,
        actors,
        order["id"]
    )

    assert stored["paid"] is True


def test_invalid_location_rejected(client):

    actors = create_actors(client)

    rider = actors["riders"][0]

    response = client.post(
        f"/api/riders/{rider['id']}/location",
        headers=auth(rider),
        json={
            "lat": 999,
            "lng": 77
        }
    )

    assert response.status_code == 422


def test_concurrent_offer_acceptance(client):

    actors = create_actors(
        client,
        riders=1,
        capacity=1
    )

    rider = actors["riders"][0]

    order = prepare_order(client, actors)

    offer = wait_for_offer(
        client,
        rider,
        order["id"]
    )

    responses = parallel_requests(
        lambda index: accept_offer(
            client,
            rider,
            offer
        ),
        8
    )

    assert any(
        response.status_code == 200
        for response in responses
    )

    assert all(
        response.status_code in (200, 409)
        for response in responses
    )

    stored = read_order(
        client,
        actors,
        order["id"]
    )

    assert stored["rider_id"] == rider["id"]


def test_capacity_guard_under_parallel_accepts(client):

    actors = create_actors(
        client,
        riders=1,
        capacity=1
    )

    rider = actors["riders"][0]

    first_order = prepare_order(client, actors)

    first_offer = wait_for_offer(
        client,
        rider,
        first_order["id"]
    )

    second_order = prepare_order(client, actors)

    # Deliberately inject another pending offer in the local
    # test database to exercise the final capacity guard.

    with SessionLocal.begin() as db:

        second_offer = RiderOffer(
            order_id=second_order["id"],
            rider_id=rider["id"],
            status="PENDING",
            expires_at=utcnow() + timedelta(seconds=30)
        )

        db.add(second_offer)
        db.flush()

        second_offer_data = {
            "offer_id": second_offer.id,
            "order_id": second_order["id"]
        }

    offers = [
        first_offer,
        second_offer_data
    ]

    responses = parallel_requests(
        lambda index: accept_offer(
            client,
            rider,
            offers[index]
        ),
        2
    )

    assert sorted(
        response.status_code
        for response in responses
    ) == [200, 409]

    orders = [
        read_order(client, actors, first_order["id"]),
        read_order(client, actors, second_order["id"])
    ]

    assigned_count = sum(
        order["rider_id"] == rider["id"]
        for order in orders
    )

    assert assigned_count == 1


def test_offer_expiration_and_reassignment(client):

    actors = create_actors(client)

    first_rider = actors["riders"][0]
    second_rider = actors["riders"][1]

    near = actors["near"]

    rider_ping(
        client,
        first_rider,
        near
    )

    rider_ping(
        client,
        second_rider,
        {
            "lat": near["lat"] + 0.005,
            "lng": near["lng"]
        }
    )

    order = prepare_order(client, actors)

    first_offer = wait_for_offer(
        client,
        first_rider,
        order["id"]
    )

    time.sleep(31)

    expired_response = accept_offer(
        client,
        first_rider,
        first_offer
    )

    assert expired_response.status_code == 409

    second_offer = wait_for_offer(
        client,
        second_rider,
        order["id"]
    )

    accepted = accept_offer(
        client,
        second_rider,
        second_offer
    )

    assert accepted.status_code == 200

    assert accepted.json()["rider_id"] == second_rider["id"]


def test_live_tracking_and_eta(client):

    actors = create_actors(client, riders=1)

    rider = actors["riders"][0]

    order = prepare_order(client, actors)

    offer = wait_for_offer(
        client,
        rider,
        order["id"]
    )

    response = accept_offer(client, rider, offer)

    assert response.status_code == 200

    with client.stream(
        "GET",
        f"/api/orders/{order['id']}/track",
        headers=auth(actors["customers"][0])
    ) as stream:

        assert stream.status_code == 200

        assert "text/event-stream" in (
            stream.headers["content-type"]
        )

        events = stream.iter_lines()

        for line in events:

            if line.startswith("data: "):

                data = json.loads(line[6:])

                assert data["status"] == "READY"

                assert data["rider_id"] == rider["id"]

                assert data["rider_location"] is not None

                assert data["eta_seconds"] >= 0

                break

        else:

            pytest.fail("No tracking event received")


def test_grounded_support_response(client):

    actors = create_actors(client)

    order = create_order(client, actors)

    response = client.post(
        "/api/support/ask",
        headers=auth(actors["customers"][0]),
        json={
            "order_id": order["id"],
            "question": "Where is my order?"
        }
    )

    assert response.status_code == 200

    data = response.json()

    assert data["status"] == "PLACED"

    assert data["delay_reason"] == "PAYMENT_PENDING"

    assert "get_order_context" in data["tools_used"]

    assert data["mode"] in (
        "local_fallback",
        "llm_tool_call"
    )