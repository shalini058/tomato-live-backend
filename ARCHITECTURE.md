# Tomato Live - System Architecture

## System Overview

The application follows a modular backend architecture.

FastAPI handles HTTP requests, PostgreSQL stores transactional data,
and Redis handles frequently changing rider location information.

Dispatch runs as a background worker instead of being performed
directly inside an HTTP request.

## Architecture Diagram

```mermaid
flowchart TD
    C[Customer]
    R[Restaurant]
    D[Rider]
    P[Mock Payment Provider]

    C --> API[FastAPI Order API]
    R --> API
    D --> LOC[Location API]
    P --> PAY[Payment Webhook]

    API --> PG[(PostgreSQL)]
    PAY --> PG
    LOC --> REDIS[(Redis GEO)]

    PG --> QUEUE[Dispatch Job Queue]
    QUEUE --> WORKER[Background Dispatch Worker]

    WORKER --> REDIS
    WORKER --> PG

    D --> OFFER[Offer Acceptance API]
    OFFER --> PG

    PG --> SSE[SSE Tracking Gateway]
    REDIS --> SSE
    SSE --> C

    C --> SUPPORT[AI Support API]
    SUPPORT --> PG
    SUPPORT --> REDIS
    SUPPORT --> LLM[Optional OpenAI API]
```

## Database Design

### Users

Stores user identity, role and rider capacity.

### Orders

Stores the customer, restaurant, payment status, order status,
pickup coordinates, destination and assigned rider.

A unique constraint on customer ID and idempotency key prevents
duplicate order creation.

### Dispatch Jobs

Stores pending dispatch tasks and their next execution times.

### Rider Offers

Stores offers, assigned riders, offer status and expiration time.

A partial unique index allows only one pending offer per order.

### Payment Events

Stores processed payment event identifiers to prevent repeated
processing.

## Dispatch Flow

1. The customer creates an order.
2. The payment webhook confirms payment.
3. The restaurant accepts and prepares the order.
4. The restaurant updates the order status to READY.
5. The application inserts a dispatch job in the same database transaction.
6. The background worker reads the job.
7. Redis GEO returns riders ordered by distance.
8. Offline riders and riders without available capacity are excluded.
9. An offer is created for the selected rider.
10. The rider has 30 seconds to accept.
11. If the offer expires, the worker tries another available rider.

## Concurrency Control

Dispatch jobs are selected using:

```sql
SELECT ... FOR UPDATE SKIP LOCKED
```

This allows multiple workers to process different jobs without
processing the same job simultaneously.

During offer acceptance, the application locks the order and rider
records inside a database transaction.

Before assigning an order, the application checks:

- Whether the order is already assigned.
- Whether the offer is still pending.
- Whether the offer has expired.
- Whether the rider is online.
- Whether the rider has available capacity.

If any validation fails, the assignment is rejected.

The order assignment and offer acceptance are committed together.

## Rider Location Storage

Rider location updates are stored in Redis instead of writing every
location ping into PostgreSQL.

Redis GEO supports nearest-rider searches.

The location and online indicators use a 60-second expiration time.

Riders without recent updates are excluded from dispatch.

## Live Tracking

The customer opens a Server-Sent Events connection for their order.

The gateway retrieves current order and rider information and sends
an event when the tracking state changes.

Heartbeat messages keep the connection active.

ETA is based on remaining estimated distance and average rider speed.

## Payment Security

Payment events are authenticated using HMAC-SHA256.

The signature includes the timestamp and raw request body.

The timestamp is checked for freshness, and event IDs are stored
to make webhook processing idempotent.

Repeated valid events are acknowledged without duplicating their effect.

## AI Support

The support module verifies order ownership before accessing
order information.

The LLM, when configured, selects the appropriate support intent.

The application then executes a backend function to retrieve
verified order data.

The final answer is constructed from that data.

Operational delay categories include:

- Payment pending
- Restaurant acceptance pending
- Food preparation
- Rider assignment pending
- Rider offline
- Pickup pending
- Delivery in progress
- Unknown or unavailable information

Delay thresholds are operational estimates rather than confirmed
customer delivery deadlines.

## Scalability Considerations

The current application uses a modular deployment with a background
dispatch worker.

Possible improvements for larger production workloads include:

- Independent dispatch worker deployments
- Partitioning rider data by city
- Redis Pub/Sub or Streams for event-driven tracking updates
- Production database migrations
- Distributed rate limiting
- Real routing and traffic-based ETA
- Monitoring, alerts and automated scaling

## Testing

Integration tests cover authentication, authorization, idempotency,
payment validation, concurrent offer acceptance, capacity limits,
offer expiration, tracking and grounded support.

The simulator supports concurrent orders and periodic rider location
updates to measure backend behavior under load.