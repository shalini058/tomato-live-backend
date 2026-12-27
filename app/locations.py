
import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, AliasChoices

from redis import Redis
from redis.exceptions import RedisError

from app.config import settings
from app.auth import require_roles
from app.models import User


router = APIRouter(
    prefix="/api/riders",
    tags=["Riders"]
)


redis_client = Redis.from_url(
    settings.redis_url,
    decode_responses=True,
    socket_connect_timeout=2,
    socket_timeout=3
)


class LocationUpdate(BaseModel):

    lat: float = Field(
        ge=-85.05112878,
        le=85.05112878,
        validation_alias=AliasChoices(
            "lat", "latitude"
        )
    )

    lng: float = Field(
        ge=-180,
        le=180,
        validation_alias=AliasChoices(
            "lng", "longitude"
        )
    )


def save_rider_location(rider_id, lat, lng):

    location = {
        "lat": lat,
        "lng": lng,
        "updated_at": datetime.now(
            timezone.utc
        ).isoformat()
    }

    with redis_client.pipeline() as pipe:

        pipe.geoadd(
            "riders:geo",
            (lng, lat, rider_id)
        )

        pipe.set(
            f"rider:online:{rider_id}",
            "1",
            ex=settings.rider_offline_seconds
        )

        pipe.set(
            f"rider:location:{rider_id}",
            json.dumps(location),
            ex=settings.rider_offline_seconds
        )

        pipe.execute()

    return location


def get_rider_location(rider_id):

    value = redis_client.get(
        f"rider:location:{rider_id}"
    )

    return json.loads(value) if value else None


def rider_is_online(rider_id):

    return bool(
        redis_client.exists(
            f"rider:online:{rider_id}"
        )
    )


@router.post("/{rider_id}/location")
def update_location(
    rider_id: str,
    body: LocationUpdate,
    user: User = Depends(require_roles("rider"))
):

    if user.id != rider_id:

        raise HTTPException(
            status_code=403,
            detail="Cannot update another rider's location"
        )

    try:

        location = save_rider_location(
            rider_id,
            body.lat,
            body.lng
        )

    except RedisError:

        raise HTTPException(
            status_code=503,
            detail="Location service unavailable"
        )

    return {
        "rider_id": rider_id,
        "online": True,
        **location
    }
