from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, EmailStr, Field

from ..db import db
from ..emailer import send_email
from ..security import (ALL_ACTIONS, MODULES, admin_only, get_current_user,
                        hash_password, new_id, now_iso)
from ..utils import clean, log, notify

router = APIRouter(tags=["staff"])


class StaffIn(BaseModel):
    name: str
    email: EmailStr
    phone: Optional[str] = ""
    designation: Optional[str] = ""
    department: Optional[str] = ""
    role: str = "sales"
    password: str = Field(min_length=8)
    permission_overrides: Optional[dict] = None
    monthly_target: Optional[float] = 0
    monthly_salary: Optional[float] = 0
    active: bool = True
    send_credentials: bool = True


class StaffUpdate(BaseModel):
    name: Optional[str] = None
    phone: Optional[str] = None
    designation: Optional[str] = None
    department: Optional[str] = None
    role: Optional[str] = None
    active: Optional[bool] = None
    permission_overrides: Optional[dict] = None
    monthly_target: Optional[float] = None
    monthly_salary: Optional[float] = None


@router.get("/staff")
async def list_staff(user: dict = Depends(admin_only)):
    users = await db.users.find({}, {"_id": 0, "password": 0}).sort("created_at", -1).to_list(500)
    return users


@router.get("/staff/assignable")
async def assignable(user: dict = Depends(get_current_user)):
    """Salespeople a lead can be assigned to - available to admin and telecallers."""
    users = await db.users.find({"role": {"$in": ["sales", "admin"]}, "active": True},
                                {"_id": 0, "id": 1, "name": 1, "role": 1, "email": 1}).to_list(200)
    return users


@router.post("/staff")
async def create_staff(body: StaffIn, user: dict = Depends(admin_only)):
    if await db.users.find_one({"email": body.email.lower()}):
        raise HTTPException(400, "A user with this email already exists.")
    doc = {
        "id": new_id(), "name": body.name, "email": body.email.lower(),
        "password": hash_password(body.password), "role": body.role,
        "designation": body.designation, "department": body.department, "phone": body.phone,
        "active": body.active, "verified": True, "avatar": "", "theme": "light",
        "created_at": now_iso(), "last_login": None,
        "monthly_target": body.monthly_target or 0,
        "monthly_salary": body.monthly_salary or 0,
        "permission_overrides": body.permission_overrides or {},
    }
    await db.users.insert_one(dict(doc))
    await log(user, "create", "staff", f"Created staff account {body.name}", body.email)
    if body.send_credentials:
        await send_email(
            [body.email], "Your Megatronix Vision account is ready",
            f"<p>Hello {body.name},</p><p>An account has been created for you.</p>"
            f"<p><b>Email:</b> {body.email}<br/><b>Temporary password:</b> {body.password}</p>"
            f"<p>Please sign in and change your password from My Profile.</p>",
            kind="credentials")
    doc.pop("password")
    return clean(doc)


@router.patch("/staff/{uid}")
async def update_staff(uid: str, body: StaffUpdate, user: dict = Depends(admin_only)):
    old = await db.users.find_one({"id": uid}, {"_id": 0})
    if not old:
        raise HTTPException(404, "Staff member not found.")
    upd = {k: v for k, v in body.model_dump().items() if v is not None}
    if upd:
        await db.users.update_one({"id": uid}, {"$set": upd})
    if "active" in upd:
        await notify(uid, "Account " + ("activated" if upd["active"] else "deactivated"),
                     f"Your account was {'activated' if upd['active'] else 'deactivated'} by an administrator.",
                     "warning" if not upd["active"] else "success")
    await log(user, "update", "staff", f"Updated staff {old.get('name')}", old.get("email"),
              [{"field": k, "from": old.get(k), "to": v} for k, v in upd.items() if not isinstance(v, dict)])
    u = await db.users.find_one({"id": uid}, {"_id": 0, "password": 0})
    return u


class ResetPwIn(BaseModel):
    password: str = Field(min_length=8)
    notify_user: bool = True


@router.post("/staff/{uid}/reset-password")
async def admin_reset_password(uid: str, body: ResetPwIn, user: dict = Depends(admin_only)):
    target = await db.users.find_one({"id": uid})
    if not target:
        raise HTTPException(404, "Staff member not found.")
    await db.users.update_one({"id": uid}, {"$set": {"password": hash_password(body.password)}})
    await log(user, "update", "staff", f"Reset password for {target.get('name')}", target.get("email"))
    if body.notify_user:
        await send_email([target["email"]], "Your password has been reset",
                         f"<p>Hello {target.get('name')},</p><p>Your password was reset by an administrator.</p>"
                         f"<p><b>New password:</b> {body.password}</p><p>Please change it after signing in.</p>",
                         kind="password_reset")
    return {"ok": True, "message": "Password reset successfully."}


@router.delete("/staff/{uid}")
async def revoke(uid: str, user: dict = Depends(admin_only)):
    target = await db.users.find_one({"id": uid})
    if not target:
        raise HTTPException(404, "Staff member not found.")
    if target.get("role") == "admin" and await db.users.count_documents({"role": "admin", "active": True}) <= 1:
        raise HTTPException(400, "You cannot revoke the only active administrator.")
    await db.users.update_one({"id": uid}, {"$set": {"active": False}})
    await log(user, "delete", "staff", f"Revoked access for {target.get('name')}", target.get("email"))
    return {"ok": True}


# ---------------- Roles ----------------
class RoleIn(BaseModel):
    key: Optional[str] = None
    name: str
    description: Optional[str] = ""
    permissions: dict = {}


@router.get("/roles")
async def list_roles(user: dict = Depends(get_current_user)):
    return await db.roles.find({}, {"_id": 0}).to_list(100)


@router.get("/roles/meta")
async def roles_meta(user: dict = Depends(get_current_user)):
    return {"modules": MODULES, "actions": ALL_ACTIONS}


@router.post("/roles")
async def create_role(body: RoleIn, user: dict = Depends(admin_only)):
    key = (body.key or body.name).lower().replace(" ", "_")
    if await db.roles.find_one({"key": key}):
        raise HTTPException(400, "A role with this name already exists.")
    doc = {"key": key, "name": body.name, "description": body.description,
           "permissions": body.permissions, "system": False, "created_at": now_iso()}
    await db.roles.insert_one(dict(doc))
    await log(user, "create", "settings", f"Created role {body.name}", key)
    return clean(doc)


@router.patch("/roles/{key}")
async def update_role(key: str, body: RoleIn, user: dict = Depends(admin_only)):
    r = await db.roles.find_one({"key": key})
    if not r:
        raise HTTPException(404, "Role not found.")
    await db.roles.update_one({"key": key}, {"$set": {
        "name": body.name, "description": body.description, "permissions": body.permissions}})
    await log(user, "update", "settings", f"Updated permissions for role {body.name}", key)
    return await db.roles.find_one({"key": key}, {"_id": 0})


@router.delete("/roles/{key}")
async def delete_role(key: str, user: dict = Depends(admin_only)):
    r = await db.roles.find_one({"key": key})
    if not r:
        raise HTTPException(404, "Role not found.")
    if r.get("system"):
        raise HTTPException(400, "System roles cannot be deleted.")
    if await db.users.count_documents({"role": key}):
        raise HTTPException(400, "This role is assigned to staff members. Reassign them first.")
    await db.roles.delete_one({"key": key})
    await log(user, "delete", "settings", f"Deleted role {r.get('name')}", key)
    return {"ok": True}
