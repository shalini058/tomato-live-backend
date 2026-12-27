import argparse
import asyncio
import hashlib
import hmac
import json
import math
import os
import random
import statistics
import time
import uuid

import httpx


SECRET = os.getenv(
    "PAYMENT_WEBHOOK_SECRET",
    "whsec_aiopen_r2_test"
)


def auth(actor):

    return {
        "Authorization": f"Bearer {actor['token']}"
    }


class Simulator:

    def __init__(self, args):

        self.args = args

        self.near = {
            "lat": random.uniform(20, 35),
            "lng": random.uniform(70, 90)
        }

        self.orders = {}
        self.ready_at = {}
        self.ready_orders = set()
        self.assignments = {}
        self.delivered = set()

        self.latencies = []
        self.errors = []

        self.duplicate_assignments = 0
        self.capacity_violations = 0
        self.offer_conflicts = 0

        self.semaphore = asyncio.Semaphore(20)

    async def request(self, method, path, **kwargs):

        async with self.semaphore:

            return await self.client.request(
                method,
                path,
                **kwargs
            )

    async def setup(self):

        response = await self.request(
            "POST",
            "/api/eval/actors",
            json={
                "riders": self.args.riders,
                "restaurants": 10,
                "customers": min(
                    self.args.orders, 100
                ),
                "near": self.near,
                "rider_capacity": 2
            }
        )

        response.raise_for_status()

        self.actors = response.json()

        print(
            f"Created {len(self.actors['riders'])} riders"
        )

    async def pay_order(self, order):

        payload = {
            "id": str(uuid.uuid4()),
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

        signature = hmac.new(
            SECRET.encode(),
            str(timestamp).encode() + b"." + raw,
            hashlib.sha256
        ).hexdigest()

        response = await self.request(
            "POST",
            "/api/payments/webhook",
            headers={
                "Content-Type": "application/json",
                "X-Signature": (
                    f"t={timestamp},v1={signature}"
                )
            },
            content=raw
        )

        response.raise_for_status()

    async def update_status(
        self,
        order_id,
        actor,
        status
    ):

        response = await self.request(
            "POST",
            f"/api/orders/{order_id}/status",
            headers=auth(actor),
            json={"status": status}
        )

        response.raise_for_status()

        return response.json()

    async def create_order(self, index):

        customer = random.choice(
            self.actors["customers"]
        )

        restaurant = random.choice(
            self.actors["restaurants"]
        )

        headers = auth(customer)

        headers["Idempotency-Key"] = str(uuid.uuid4())

        price = random.randint(150, 750)

        try:

            response = await self.request(
                "POST",
                "/api/orders",
                headers=headers,
                json={
                    "restaurant_id": restaurant["id"],
                    "total": price,
                    "items": [
                        {
                            "name": "Meal",
                            "quantity": 1,
                            "price": price
                        }
                    ],
                    "dropoff": {
                        "lat": self.near["lat"]
                        + random.uniform(-0.02, 0.02),
                        "lng": self.near["lng"]
                        + random.uniform(-0.02, 0.02)
                    }
                }
            )

            response.raise_for_status()

            order = response.json()

            order_id = order["id"]

            self.orders[order_id] = customer

            await self.pay_order(order)

            await self.update_status(
                order_id,
                restaurant,
                "ACCEPTED"
            )

            self.ready_at[order_id] = time.monotonic()

            await self.update_status(
                order_id,
                restaurant,
                "READY"
            )

            self.ready_orders.add(order_id)

        except Exception as error:

            self.errors.append(
                f"Order {index}: {error}"
            )

    async def create_all_orders(self):

        await asyncio.gather(
            *[
                self.create_order(index)
                for index in range(self.args.orders)
            ]
        )

    async def move_riders(self):

        async def ping(rider):

            try:

                response = await self.request(
                    "POST",
                    f"/api/riders/{rider['id']}/location",
                    headers=auth(rider),
                    json={
                        "lat": self.near["lat"]
                        + random.uniform(-0.01, 0.01),
                        "lng": self.near["lng"]
                        + random.uniform(-0.01, 0.01)
                    }
                )

                response.raise_for_status()

            except Exception as error:

                self.errors.append(
                    f"Location update: {error}"
                )

        while True:

            await asyncio.gather(
                *[
                    ping(rider)
                    for rider in self.actors["riders"]
                ]
            )

            await asyncio.sleep(5)

    async def rider_loop(self, rider):

        rider_id = rider["id"]
        capacity = rider["capacity"]

        while True:

            active_orders = []

            try:

                response = await self.request(
                    "GET",
                    f"/api/riders/{rider_id}/offers",
                    headers=auth(rider)
                )

                response.raise_for_status()

                offers = response.json()["offers"]

                for offer in offers:

                    order_id = offer["order_id"]

                    if order_id not in self.orders:
                        continue

                    response = await self.request(
                        "POST",
                        f"/api/riders/{rider_id}/offers/"
                        f"{offer['offer_id']}/accept",
                        headers=auth(rider)
                    )

                    if response.status_code == 409:

                        self.offer_conflicts += 1
                        continue

                    response.raise_for_status()

                    existing = self.assignments.get(
                        order_id
                    )

                    if existing is not None:

                        if existing != rider_id:

                            self.duplicate_assignments += 1

                        continue

                    self.assignments[order_id] = rider_id

                    active_orders.append(order_id)

                    if len(active_orders) > capacity:

                        self.capacity_violations += 1

                    if order_id in self.ready_at:

                        self.latencies.append(
                            time.monotonic()
                            - self.ready_at[order_id]
                        )

                for order_id in active_orders:

                    await self.update_status(
                        order_id,
                        rider,
                        "PICKED_UP"
                    )

                if active_orders:

                    await asyncio.sleep(
                        random.uniform(1, 3)
                    )

                for order_id in active_orders:

                    await self.update_status(
                        order_id,
                        rider,
                        "DELIVERED"
                    )

                    self.delivered.add(order_id)

            except Exception as error:

                self.errors.append(
                    f"Rider {rider_id}: {error}"
                )

            await asyncio.sleep(1)

    async def verify_orders(self):

        async def verify(order_id, customer):

            try:

                response = await self.request(
                    "GET",
                    f"/api/orders/{order_id}",
                    headers=auth(customer)
                )

                response.raise_for_status()

                stored = response.json()

                if order_id in self.delivered:

                    if stored["status"] != "DELIVERED":

                        self.errors.append(
                            f"Incorrect final status: {order_id}"
                        )

                    if (
                        stored["rider_id"]
                        != self.assignments.get(order_id)
                    ):

                        self.duplicate_assignments += 1

            except Exception as error:

                self.errors.append(
                    f"Verification error: {error}"
                )

        await asyncio.gather(
            *[
                verify(order_id, customer)
                for order_id, customer in self.orders.items()
            ]
        )

    def generate_report(self, duration):

        sorted_latencies = sorted(self.latencies)

        p95 = None

        if sorted_latencies:

            index = math.ceil(
                len(sorted_latencies) * 0.95
            ) - 1

            p95 = round(
                sorted_latencies[index], 3
            )

        passed = (
            len(self.delivered) == self.args.orders
            and self.duplicate_assignments == 0
            and self.capacity_violations == 0
            and not self.errors
        )

        report = {
            "requested_orders": self.args.orders,
            "riders": self.args.riders,
            "orders_created": len(self.orders),
            "orders_ready": len(self.ready_orders),
            "orders_assigned": len(self.assignments),
            "orders_delivered": len(self.delivered),
            "duplicate_assignments": (
                self.duplicate_assignments
            ),
            "capacity_violations": (
                self.capacity_violations
            ),
            "offer_conflicts": self.offer_conflicts,
            "average_assignment_seconds": (
                round(
                    statistics.mean(self.latencies), 3
                )
                if self.latencies else None
            ),
            "p95_assignment_seconds": p95,
            "duration_seconds": round(duration, 2),
            "error_count": len(self.errors),
            "errors": self.errors[:20],
            "result": "PASS" if passed else "FAIL"
        }

        with open(
            "simulator_result.json",
            "w",
            encoding="utf-8"
        ) as file:

            json.dump(report, file, indent=4)

        print("\n========== SIMULATION RESULT ==========")

        print(json.dumps(report, indent=4))

        return passed

    async def run(self):

        async with httpx.AsyncClient(
            base_url=self.args.base_url,
            timeout=20,
            limits=httpx.Limits(
                max_connections=40,
                max_keepalive_connections=20
            )
        ) as client:

            self.client = client

            await self.setup()

            start = time.monotonic()

            tasks = [
                asyncio.create_task(
                    self.move_riders()
                )
            ]

            tasks.extend(
                asyncio.create_task(
                    self.rider_loop(rider)
                )
                for rider in self.actors["riders"]
            )

            producer = asyncio.create_task(
                self.create_all_orders()
            )

            tasks.append(producer)

            try:

                while (
                    time.monotonic() - start
                    < self.args.seconds
                ):

                    print(
                        f"Created: {len(self.orders)} | "
                        f"Assigned: {len(self.assignments)} | "
                        f"Delivered: {len(self.delivered)}",
                        flush=True
                    )

                    if (
                        producer.done()
                        and len(self.delivered)
                        == self.args.orders
                    ):

                        break

                    await asyncio.sleep(2)

            finally:

                for task in tasks:

                    task.cancel()

                await asyncio.gather(
                    *tasks,
                    return_exceptions=True
                )

            duration = time.monotonic() - start

            await self.verify_orders()

            return self.generate_report(duration)


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--orders",
        type=int,
        default=200
    )

    parser.add_argument(
        "--riders",
        type=int,
        default=100
    )

    parser.add_argument(
        "--seconds",
        type=int,
        default=120
    )

    parser.add_argument(
        "--base-url",
        default="http://127.0.0.1:8000"
    )

    args = parser.parse_args()

    if not (
        1 <= args.orders <= 1000
        and 1 <= args.riders <= 1000
        and args.seconds > 0
    ):

        parser.error("Invalid simulator parameters")

    passed = asyncio.run(
        Simulator(args).run()
    )

    raise SystemExit(0 if passed else 1)


if __name__ == "__main__":

    main()