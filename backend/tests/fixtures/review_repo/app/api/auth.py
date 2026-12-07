import hmac

from fastapi import Header, HTTPException

from app import config


def require_user(authorization: str = Header(default="")) -> str:
    if not authorization.startswith("Bearer "):
        raise HTTPException(401, "missing token")
    return authorization.removeprefix("Bearer ")


def require_admin(x_admin_token: str = Header(default="")) -> None:
    if not config.ADMIN_TOKEN or not hmac.compare_digest(x_admin_token, config.ADMIN_TOKEN):
        raise HTTPException(403, "admin only")
