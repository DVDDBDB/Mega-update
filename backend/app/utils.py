from .db import db
from .security import new_id, now_iso


async def log(user: dict, action: str, module: str, record: str, ref: str = "", changes=None):
    await db.activity_logs.insert_one({
        "id": new_id(), "user_id": user.get("id"), "user_name": user.get("name"),
        "user_email": user.get("email"), "user_role": user.get("role"),
        "action": action, "module": module, "record": record, "ref": ref,
        "changes": changes or [], "created_at": now_iso(),
    })


def diff(old: dict, new: dict, fields=None):
    out = []
    for k, v in (new or {}).items():
        if fields and k not in fields:
            continue
        ov = (old or {}).get(k)
        if ov != v and not isinstance(v, (list, dict)):
            out.append({"field": k, "from": ov, "to": v})
    return out


async def notify(user_ids, title: str, body: str, kind: str = "info", link: str = ""):
    if isinstance(user_ids, str):
        user_ids = [user_ids]
    for uid in set([u for u in user_ids if u]):
        await db.notifications.insert_one({
            "id": new_id(), "user_id": uid, "title": title, "body": body,
            "kind": kind, "link": link, "read": False, "created_at": now_iso(),
        })


async def admin_ids():
    return [u["id"] async for u in db.users.find({"role": "admin"}, {"id": 1})]


def public_base(request) -> str:
    """Where the customer's browser can reach this app: the calling app's own origin."""
    origin = (request.headers.get("x-app-origin") or "").strip().rstrip("/")
    if origin.startswith("http"):
        return origin
    fwd_host = request.headers.get("x-forwarded-host") or request.headers.get("host") or ""
    proto = request.headers.get("x-forwarded-proto") or "https"
    if fwd_host:
        return f"{proto}://{fwd_host.split(',')[0].strip()}"
    return str(request.base_url).rstrip("/")


def clean(d: dict) -> dict:
    d = dict(d or {})
    d.pop("_id", None)
    return d
