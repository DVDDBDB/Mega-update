import os
import uuid
import datetime as dt
from typing import Optional

import bcrypt
import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .db import db

JWT_SECRET = os.environ.get("JWT_SECRET", "megatronix-vision-erp-secret-key-change-me")
JWT_ALGO = "HS256"

bearer = HTTPBearer(auto_error=False)

ALL_ACTIONS = ["view", "add", "edit", "delete", "export", "email", "approve", "assign", "reassign"]
MODULES = [
    "dashboard", "crm", "customers", "quotations", "proformas", "invoices",
    "purchase_orders", "inventory", "stock_audit", "demos", "repairs", "processing",
    "profitability",
    "analytics", "staff", "settings",
]


def hash_password(pw: str) -> str:
    return bcrypt.hashpw(pw.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(pw: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(pw.encode("utf-8"), hashed.encode("utf-8"))
    except Exception:
        return False


def create_token(user_id: str, remember: bool = False) -> str:
    days = 30 if remember else 1
    payload = {
        "sub": user_id,
        "jti": str(uuid.uuid4()),
        "exp": dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=days),
        "iat": dt.datetime.now(dt.timezone.utc),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGO)


async def get_current_user(cred: Optional[HTTPAuthorizationCredentials] = Depends(bearer)):
    if not cred:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")
    try:
        payload = jwt.decode(cred.credentials, JWT_SECRET, algorithms=[JWT_ALGO])
    except jwt.ExpiredSignatureError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Session expired. Please log in again.")
    except Exception:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid session")
    user = await db.users.find_one({"id": payload["sub"]}, {"_id": 0})
    if not user:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "User not found")
    if not user.get("active", True):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Account is deactivated. Contact your administrator.")
    return user


async def get_permissions(user: dict) -> dict:
    if user.get("role") == "admin":
        return {m: list(ALL_ACTIONS) for m in MODULES}
    role = await db.roles.find_one({"key": user.get("role")}, {"_id": 0}) or {}
    perms = dict(role.get("permissions") or {})
    for m, acts in (user.get("permission_overrides") or {}).items():
        perms[m] = acts
    return perms


def require(module: str, action: str = "view"):
    async def _dep(user: dict = Depends(get_current_user)):
        perms = await get_permissions(user)
        if action not in (perms.get(module) or []):
            raise HTTPException(403, f"You do not have permission to {action} {module.replace('_',' ')}.")
        return user
    return _dep


async def admin_only(user: dict = Depends(get_current_user)):
    if user.get("role") != "admin":
        raise HTTPException(403, "Administrator access required.")
    return user


def scope_filter(user: dict, extra: Optional[dict] = None) -> dict:
    """Record-level access control. Admin sees everything, others only own records."""
    f = dict(extra or {})
    if user.get("role") == "admin":
        return f
    own = {"$or": [{"created_by": user["id"]}, {"assigned_to": user["id"]}]}
    if f:
        return {"$and": [f, own]}
    return own


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def new_id() -> str:
    return str(uuid.uuid4())
