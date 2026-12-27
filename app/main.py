
from contextlib import asynccontextmanager

from fastapi import FastAPI, Depends, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from sqlalchemy import text
from sqlalchemy.orm import Session

from redis.exceptions import RedisError

from app.config import settings
from app.database import Base, engine, get_db
from app.models import User, new_id
from app.schemas import ActorCreate
from app.auth import create_token

from app.orders import router as order_router
from app.payments import router as payment_router

from app.locations import (
    router as location_router,
    save_rider_location,
    redis_client
)


@asynccontextmanager
async def lifespan(app: FastAPI):

    Base.metadata.create_all(bind=engine)

    yield

    redis_client.close()

    engine.dispose()


app = FastAPI(
    title="Tomato Live API",
    description="Order dispatch and real-time delivery tracking backend.",
    version="1.0.0",
    docs_url="/docs",
    lifespan=lifespan
)


app.include_router(order_router)
app.include_router(payment_router)
app.include_router(location_router)


@app.exception_handler(StarletteHTTPException)
async def http_error(request, exc):

    return JSONResponse(
        status_code=exc.status_code,
        headers=exc.headers,
        content={
            "error": {
                "code": f"HTTP_{exc.status_code}",
                "message": exc.detail
            }
        }
    )


@app.exception_handler(RequestValidationError)
async def validation_error(request, exc):

    return JSONResponse(
        status_code=422,
        content={
            "error": {
                "code": "VALIDATION_ERROR",
                "message": "Invalid request data",
                "fields": [
                    ".".join(map(str, error["loc"]))
                    for error in exc.errors()
                ]
            }
        }
    )


@app.exception_handler(Exception)
async def unexpected_error(request, exc):

    return JSONResponse(
        status_code=500,
        content={
            "error": {
                "code": "INTERNAL_ERROR",
                "message": "Unexpected server error"
            }
        }
    )


@app.get("/")
def root():

    return {
        "service": "Tomato Live",
        "version": "1.0.0",
        "documentation": "/docs"
    }


@app.get("/api/health")
def health():

    try:

        with engine.connect() as connection:

            connection.execute(text("SELECT 1"))

        redis_client.ping()

    except Exception:

        raise HTTPException(
            status_code=503,
            detail="Database or Redis unavailable"
        )

    return {
        "status": "healthy",
        "database": "healthy",
        "redis": "healthy"
    }


@app.post("/api/eval/actors", tags=["Evaluation"])
def create_actors(
    body: ActorCreate,
    db: Session = Depends(get_db)
):

    if not settings.enable_eval_hooks:

        raise HTTPException(
            status_code=404,
            detail="Not found"
        )

    output = {
        "riders": [],
        "restaurants": [],
        "customers": []
    }

    created_riders = []

    groups = [
        ("rider", body.riders, "riders"),
        ("restaurant", body.restaurants, "restaurants"),
        ("customer", body.customers, "customers")
    ]

    for role, count, group in groups:

        for _ in range(count):

            user = User(
                id=new_id(),
                role=role,
                capacity=(
                    body.rider_capacity
                    if role == "rider"
                    else 0
                ),
                latitude=body.near.lat,
                longitude=body.near.lng
            )

            db.add(user)

            actor = {
                "id": user.id,
                "token": create_token(user)
            }

            if role == "rider":

                actor["capacity"] = user.capacity

                created_riders.append(user)

            output[group].append(actor)

    db.commit()

    try:

        for rider in created_riders:

            save_rider_location(
                rider.id,
                rider.latitude,
                rider.longitude
            )

    except RedisError:

        raise HTTPException(
            status_code=503,
            detail="Unable to initialize rider locations"
        )

    return output
