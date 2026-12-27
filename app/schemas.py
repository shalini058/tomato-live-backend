from decimal import Decimal
from pydantic import BaseModel, Field, AliasChoices


class Point(BaseModel):

    lat: float = Field(
        ge=-85.05112878,
        le=85.05112878
    )

    lng: float = Field(ge=-180, le=180)


class ActorCreate(BaseModel):

    riders: int = Field(default=0, ge=0, le=1000)

    restaurants: int = Field(default=0, ge=0, le=1000)

    customers: int = Field(default=0, ge=0, le=1000)

    near: Point

    rider_capacity: int = Field(default=2, ge=1, le=20)


class OrderCreate(BaseModel):

    restaurant_id: str = Field(min_length=1, max_length=36)

    customer_id: str | None = None

    total: Decimal | None = Field(
        default=None,
        gt=0,
        max_digits=12,
        decimal_places=2,
        validation_alias=AliasChoices("total", "amount")
    )

    items: list[dict] = Field(
        default_factory=list,
        max_length=100
    )

    dropoff: Point | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "dropoff",
            "delivery_location",
            "dropoff_location",
            "destination"
        )
    )

    dropoff_lat: float | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "dropoff_lat", "delivery_lat"
        )
    )

    dropoff_lng: float | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "dropoff_lng", "delivery_lng"
        )
    )


class OrderStatusUpdate(BaseModel):

    status: str = Field(min_length=1, max_length=20)