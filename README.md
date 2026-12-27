# Tomato Live Backend

Tomato Live is a food delivery backend focused on order management,
rider assignment and real-time order tracking.

The main purpose of this project is to assign orders to nearby riders
while making sure an order is not assigned twice and a rider does not
exceed their delivery capacity.

## Tech Stack

- Python 3.12
- FastAPI
- PostgreSQL
- SQLAlchemy
- Redis GEO
- JWT Authentication
- Server-Sent Events (SSE)
- OpenAI API integration
- Docker and Docker Compose
- Pytest

## Features

- Role-based authentication for customers, restaurants, riders and admins
- Idempotent order creation
- Order status transition validation
- Signed payment webhook verification
- Nearby rider selection using Redis GEO
- Background dispatch through a database-backed queue
- Automatic offer expiration after 30 seconds
- Rider offline detection after 60 seconds
- Capacity enforcement using database row locking
- Live order tracking with estimated delivery time
- Order support using verified backend data
- Automated integration tests and a concurrent simulator

## Project Structure

```text
tomato-live-backend/
├── app/
│   ├── main.py
│   ├── runtime.py
│   ├── config.py
│   ├── database.py
│   ├── models.py
│   ├── schemas.py
│   ├── auth.py
│   ├── orders.py
│   ├── payments.py
│   ├── locations.py
│   ├── dispatch.py
│   └── tracking.py
│   └── support.py
├── tests/
│   └── test_integration.py
├── scripts/
│   └── simulator.py
├── Dockerfile
├── requirements.txt
├── README.md
└── ARCHITECTURE.md
```

## Running Locally

Requirements:

- Docker
- Docker Compose

Create a local `.env` file using `.env.example` as a reference.

Configure the PostgreSQL credentials, JWT secret and test webhook
secret. Enable evaluation hooks for local testing.

Start the application:

```bash
docker compose up --build -d
```

Swagger documentation:

http://localhost:8000/docs

View application logs:

```bash
docker compose logs -f api
```

## API Endpoints

| Method | Endpoint | Description |
|---|---|---|
| POST | /api/orders | Create an order |
| GET | /api/orders/{id} | Fetch order details |
| POST | /api/orders/{id}/status | Update order status |
| POST | /api/riders/{id}/location | Update rider location |
| GET | /api/riders/{id}/offers | Get pending offers |
| POST | /api/riders/{id}/offers/{offerId}/accept | Accept an offer |
| GET | /api/orders/{id}/track | Live SSE tracking |
| POST | /api/payments/webhook | Process payment events |
| POST | /api/support/ask | Order support |
| POST | /api/eval/actors | Create evaluation actors |

## Authentication

Protected endpoints require a JWT bearer token:

```text
Authorization: Bearer <token>
```

The evaluation endpoint provides test actor IDs and tokens when
ENABLE_EVAL_HOOKS is enabled.

## Order Lifecycle

```text
PLACED -> ACCEPTED -> READY -> PICKED_UP -> DELIVERED
```

Cancellation is allowed during the supported early order stages.

An order cannot move to ACCEPTED until payment is confirmed.

Order creation also requires an Idempotency-Key header.

## Payment Webhook

The mock payment provider sends a signed payment event.

The backend validates the HMAC-SHA256 signature using the raw
request body and timestamp.

Duplicate payment event IDs do not repeat payment processing.

Forged and stale signatures are rejected.

The evaluation webhook secret must be configured according to
the challenge requirements.

## Live Tracking

Customers can subscribe to their own orders using:

```bash
curl -N \
  -H "Authorization: Bearer YOUR_TOKEN" \
  http://localhost:8000/api/orders/ORDER_ID/track
```

The stream returns order status, rider location and ETA.

ETA is calculated using the Haversine distance formula,
an assumed average rider speed and a road-distance adjustment.

## AI Support

The support endpoint answers order-related questions such as:

- Where is my order?
- Why is my order late?

It retrieves the actual order information from the backend.

When OPENAI_API_KEY is configured, an LLM selects the support
tool through function calling.

The response is generated using verified order data.

If the external AI service is not available, the application
uses a local rule-based fallback. The response identifies
which mode was used.

## Testing

Run the integration tests against the local environment:

```bash
docker compose exec -T api python -m pytest tests/test_integration.py -v
```

Local test result:

- Total tests: 15
- Passed: 15
- Failed: 0
- Execution time: 37.37 seconds

## Simulator

Run 200 orders with 100 simulated riders:

```bash
docker compose exec -T api python scripts/simulator.py --orders 200 --riders 100 --seconds 120
```

For a larger evaluation-style workload:

```bash
docker compose exec -T api python scripts/simulator.py --orders 300 --riders 100 --seconds 120
```

The simulator reports assignment latency, completed orders,
duplicate assignments, capacity violations and errors.

Results are saved in simulator_result.json inside the container.

## Limitations

- ETA does not include real-time traffic information.
- Payments use a mock provider.
- SSE uses periodic database and Redis checks.
- The evaluator's test hooks are not intended for real customer data.
- Results from local testing do not establish production-scale capacity.

## Author

Kumari Shalini Dwivedi