from datetime import datetime, timezone, timedelta

import jwt

from fastapi import Depends, HTTPException
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.models import User


bearer = HTTPBearer(auto_error=False)


def create_token(user: User):

    now = datetime.now(timezone.utc)

    payload = {
        "sub": user.id,
        "role": user.role,
        "iat": now,
        "exp": now + timedelta(
            minutes=settings.jwt_expiry_minutes
        )
    }

    return jwt.encode(
        payload,
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm
    )


def current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db)
):

    if credentials is None:

        raise HTTPException(
            status_code=401,
            detail="Authentication required"
        )

    try:

        payload = jwt.decode(
            credentials.credentials,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            options={
                "require": ["sub", "role", "exp", "iat"]
            }
        )

    except jwt.PyJWTError:

        raise HTTPException(
            status_code=401,
            detail="Invalid or expired token"
        )

    user = db.get(User, payload["sub"])

    if user is None or user.role != payload["role"]:

        raise HTTPException(
            status_code=401,
            detail="Invalid user"
        )

    return user


def require_roles(*roles):

    def check_role(user: User = Depends(current_user)):

        if user.role not in roles:

            raise HTTPException(
                status_code=403,
                detail="Permission denied"
            )

        return user

    return check_role