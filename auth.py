from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Header, HTTPException

from .firebase_auth import (
    AdminRequired,
    AuthError,
    AuthRequired,
    AuthUser,
    verify_id_token,
)


def _bearer_token(authorization: str | None) -> str:
    value = (authorization or "").strip()
    if not value:
        raise AuthRequired("Sign in to continue.")
    scheme, _, token = value.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise AuthRequired("Use a Firebase ID token in the Authorization header.")
    return token.strip()


def require_user(
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> AuthUser:
    try:
        return verify_id_token(_bearer_token(authorization))
    except AuthError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": exc.message},
        ) from exc


def require_admin(
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> AuthUser:
    user = require_user(authorization)
    if not user.is_admin:
        raise HTTPException(
            status_code=403,
            detail={
                "code": AdminRequired.code,
                "message": "This account is not allowed into the admin room.",
            },
        )
    return user


CurrentUser = Annotated[AuthUser, Depends(require_user)]
AdminUser = Annotated[AuthUser, Depends(require_admin)]
