"""Drone data processing / photogrammetry job tracking with real working time,
learned benchmarks and engineer productivity."""
import datetime as dt
from typing import List, Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..ai import ask_json
from ..db import db, next_number
from ..security import new_id, now_iso, require
from ..utils import admin_ids, clean, log, notify

router = APIRouter(tags=["processing"])

TYPES = ["Orthomosaic", "DSM / DTM", "3D model", "Point cloud", "Contour mapping",
         "Volume calculation", "Video / imagery editing", "Report preparation", "Other"]
STAGES = ["Queued", "Data received", "Processing", "Internal QC", "Rework", "Delivered",
          "On hold", "Cancelled"]
DONE = ("Delivered",)
COMPLEXITY = {"Low": 0.85, "Normal": 1.0, "High": 1.25, "Very high": 1.5}
DAY_END_HOUR, DAY_END_MIN = 18, 30      # timers stop by themselves at 6:30 pm, India time
BUSINESS_TZ = ZoneInfo("Asia/Kolkata")
DEFAULT_RATE_HOURS = {                  # fallback hours per size unit before we have history
    "Orthomosaic": 2.5, "DSM / DTM": 3.0, "3D model": 4.0, "Point cloud": 3.5,
    "Contour mapping": 2.0, "Volume calculation": 1.5,
    "Video / imagery editing": 2.0, "Report preparation": 1.5, "Other": 2.0,
}


def scope(user: dict, extra=None) -> dict:
    f = dict(extra or {})
    if user.get("role") in ("admin", "accountant"):
        return f
    own = {"$or": [{"engineer_id": user["id"]}, {"created_by": user["id"]}]}
    return {"$and": [f, own]} if f else own


def size_units(job: dict) -> float:
    """One 'unit' of work: 1 sq km, or 500 images, or 10 GB - whichever is largest."""
    return round(max(float(job.get("area_sqkm") or 0),
                     float(job.get("images") or 0) / 500,
                     float(job.get("size_gb") or 0) / 10, 1.0), 3)


def parse(ts: str):
    try:
        return dt.datetime.fromisoformat(ts)
    except Exception:
        return None


def settle(job: dict) -> dict:
    """Close a timer that was left running past the end of its working day."""
    if not job.get("running") or not job.get("running_since"):
        return job
    start = parse(job["running_since"])
    now = dt.datetime.now(dt.timezone.utc)
    if not start:
        return job
    local_end = start.astimezone(BUSINESS_TZ).replace(hour=DAY_END_HOUR, minute=DAY_END_MIN,
                                                      second=0, microsecond=0)
    cutoff = local_end.astimezone(dt.timezone.utc)
    if cutoff <= start:
        cutoff = start + dt.timedelta(hours=1)
    if now <= cutoff:
        return job
    seconds = max(0, int((cutoff - start).total_seconds()))
    sessions = list(job.get("sessions") or [])
    sessions.append({"start": job["running_since"], "end": cutoff.isoformat(),
                     "seconds": seconds, "auto_stopped": True, "by": job.get("engineer_name")})
    job.update({"sessions": sessions, "running": False, "running_since": "",
                "active_seconds": int(job.get("active_seconds") or 0) + seconds,
                "needs_resume": job.get("stage") not in ("Delivered", "Cancelled", "On hold")})
    return job


async def persist_settle(job: dict) -> dict:
    before = bool(job.get("running"))
    job = settle(job)
    if before and not job.get("running"):
        await db.processing_jobs.update_one({"id": job["id"]}, {"$set": {
            "sessions": job["sessions"], "running": False, "running_since": "",
            "active_seconds": job["active_seconds"], "needs_resume": job["needs_resume"]}})
    return job


def live_seconds(job: dict) -> int:
    base = int(job.get("active_seconds") or 0)
    if job.get("running") and job.get("running_since"):
        start = parse(job["running_since"])
        if start:
            base += max(0, int((dt.datetime.now(dt.timezone.utc) - start).total_seconds()))
    return base


async def benchmarks() -> dict:
    """Hours per size unit for each service type, learned from delivered jobs."""
    s = await db.settings.find_one({"_id": "app"}, {"_id": 0, "processing": 1}) or {}
    saved = ((s.get("processing") or {}).get("benchmarks") or {})
    learned = {}
    async for j in db.processing_jobs.find({"stage": {"$in": list(DONE)}},
                                           {"_id": 0, "service_type": 1, "active_seconds": 1,
                                            "area_sqkm": 1, "images": 1, "size_gb": 1,
                                            "complexity": 1}):
        hours = (j.get("active_seconds") or 0) / 3600
        units = size_units(j)
        if hours <= 0 or units <= 0:
            continue
        factor = COMPLEXITY.get(j.get("complexity") or "Normal", 1.0)
        learned.setdefault(j.get("service_type") or "Other", []).append(hours / units / factor)
    out = {}
    for t in TYPES:
        vals = sorted(learned.get(t) or [])
        if vals:
            mid = vals[len(vals) // 2]
            out[t] = {"hours_per_unit": round(mid, 2), "samples": len(vals), "source": "history"}
        elif saved.get(t):
            out[t] = {"hours_per_unit": round(float(saved[t]), 2), "samples": 0, "source": "admin"}
        else:
            out[t] = {"hours_per_unit": DEFAULT_RATE_HOURS[t], "samples": 0, "source": "default"}
    return out


def expected_hours(job: dict, marks: dict) -> float:
    if float(job.get("expected_hours") or 0) > 0:
        return round(float(job["expected_hours"]), 2)
    rate = (marks.get(job.get("service_type") or "Other") or {}).get(
        "hours_per_unit", DEFAULT_RATE_HOURS["Other"])
    factor = COMPLEXITY.get(job.get("complexity") or "Normal", 1.0)
    return round(max(0.5, rate * size_units(job) * factor), 2)


def score(job: dict, marks: dict) -> dict:
    """Efficiency that respects data size, complexity, rework and delivery date."""
    active = live_seconds(job) / 3600
    allowed = expected_hours(job, marks)
    time_score = min(1.5, allowed / active) if active > 0.02 else (1.0 if job.get("stage") in DONE else 0)
    rework = int(job.get("rework_count") or 0)
    rework_factor = max(0.6, 1 - 0.12 * rework)
    late_days = 0
    if job.get("due_date"):
        end = (job.get("delivered_at") or now_iso())[:10]
        try:
            late_days = max(0, (dt.date.fromisoformat(end) - dt.date.fromisoformat(job["due_date"][:10])).days)
        except Exception:
            late_days = 0
    delay_factor = 1.0 if late_days == 0 else (0.9 if late_days <= 3 else 0.8)
    eff = round(100 * time_score * rework_factor * delay_factor) if active > 0.02 else 0
    return {"active_hours": round(active, 2), "expected_hours": allowed,
            "size_units": size_units(job), "late_days": late_days,
            "rework_count": rework, "efficiency": eff,
            "throughput": round(size_units(job) / active, 2) if active > 0.02 else 0}


class JobIn(BaseModel):
    lead_id: Optional[str] = ""
    customer_name: str = ""
    company: Optional[str] = ""
    project_name: str = ""
    service_type: str = "Orthomosaic"
    engineer_id: Optional[str] = ""
    images: float = 0
    size_gb: float = 0
    area_sqkm: float = 0
    sensor: Optional[str] = ""
    complexity: str = "Normal"
    expected_hours: float = 0
    due_date: Optional[str] = ""
    input_notes: Optional[str] = ""
    output_format: Optional[str] = ""
    priority: Optional[str] = "Normal"


@router.get("/processing/meta")
async def meta(user: dict = Depends(require("processing", "view"))):
    engineers = await db.users.find({"active": True, "role": {"$in": ["engineer", "admin", "staff"]}},
                                    {"_id": 0, "id": 1, "name": 1}).to_list(50)
    return {"types": TYPES, "stages": STAGES, "complexity": list(COMPLEXITY),
            "engineers": engineers, "benchmarks": await benchmarks(),
            "day_end": f"{DAY_END_HOUR:02d}:{DAY_END_MIN:02d}"}


@router.get("/processing")
async def list_jobs(user: dict = Depends(require("processing", "view")),
                    q: Optional[str] = None, stage: Optional[str] = None,
                    engineer: Optional[str] = None, service_type: Optional[str] = None):
    f = {}
    if stage == "open":
        f["stage"] = {"$nin": ["Delivered", "Cancelled"]}
    elif stage and stage != "all":
        f["stage"] = stage
    if engineer and engineer != "all":
        f["engineer_id"] = engineer
    if service_type and service_type != "all":
        f["service_type"] = service_type
    if q:
        f["$or"] = [{k: {"$regex": q, "$options": "i"}} for k in
                    ("number", "customer_name", "company", "project_name")]
    rows = await db.processing_jobs.find(scope(user, f), {"_id": 0, "history": 0}) \
        .sort("created_at", -1).to_list(300)
    marks = await benchmarks()
    out = []
    for r in rows:
        r = await persist_settle(r)
        out.append({**r, **score(r, marks)})
    return out


@router.get("/processing/pending-resume")
async def pending_resume(user: dict = Depends(require("processing", "view"))):
    """Jobs whose timer was auto-stopped at the end of the day - asked about at next login."""
    rows = await db.processing_jobs.find(
        scope(user, {"stage": {"$nin": ["Delivered", "Cancelled"]}}), {"_id": 0, "history": 0}).to_list(200)
    out = []
    for r in rows:
        r = await persist_settle(r)
        if r.get("needs_resume") and r.get("engineer_id") == user["id"]:
            out.append({"id": r["id"], "number": r["number"], "project_name": r.get("project_name"),
                        "customer_name": r.get("customer_name"), "stage": r.get("stage"),
                        "active_hours": round(live_seconds(r) / 3600, 2)})
    return out


@router.get("/processing/analytics")
async def analytics(user: dict = Depends(require("processing", "view")),
                    date_from: Optional[str] = None, date_to: Optional[str] = None):
    f = {}
    if date_from or date_to:
        rng = {}
        if date_from:
            rng["$gte"] = date_from
        if date_to:
            rng["$lte"] = date_to
        f["created_at"] = rng
    rows = await db.processing_jobs.find(scope(user, f), {"_id": 0, "history": 0}).to_list(1000)
    marks = await benchmarks()
    jobs = []
    for r in rows:
        r = await persist_settle(r)
        jobs.append({**r, **score(r, marks)})
    today = dt.date.today().isoformat()

    def blank(name):
        return {"name": name, "jobs": 0, "delivered": 0, "active_hours": 0, "expected_hours": 0,
                "rework": 0, "late": 0, "units": 0, "efficiency": 0, "_scored": []}

    people, types, months, projects = {}, {}, {}, {}
    for j in jobs:
        p = people.setdefault(j.get("engineer_id") or "-", blank(j.get("engineer_name") or "Unassigned"))
        t = types.setdefault(j.get("service_type") or "Other", blank(j.get("service_type") or "Other"))
        m = months.setdefault((j.get("created_at") or "")[:7], blank((j.get("created_at") or "")[:7]))
        pr = projects.setdefault(j.get("project_name") or j.get("number"),
                                 {"name": j.get("project_name") or j.get("number"),
                                  "customer_name": j.get("customer_name"), "jobs": 0, "active_hours": 0})
        for b in (p, t, m):
            b["jobs"] += 1
            if j["active_hours"] > 0.02:
                b["_scored"].append(j["efficiency"])
            b["active_hours"] = round(b["active_hours"] + j["active_hours"], 2)
            b["expected_hours"] = round(b["expected_hours"] + j["expected_hours"], 2)
            b["rework"] += j["rework_count"]
            b["units"] = round(b["units"] + j["size_units"], 2)
            if j.get("stage") in DONE:
                b["delivered"] += 1
            if j["late_days"] > 0:
                b["late"] += 1
        pr["jobs"] += 1
        pr["active_hours"] = round(pr["active_hours"] + j["active_hours"], 2)

    def finish(b):
        scored = b.pop("_scored", [])
        b["efficiency"] = round(sum(scored) / len(scored)) if scored else 0
        b["rework_pct"] = round(100 * b["rework"] / b["jobs"], 1) if b["jobs"] else 0
        b["avg_hours"] = round(b["active_hours"] / b["jobs"], 2) if b["jobs"] else 0
        return b

    delivered = [j for j in jobs if j.get("stage") in DONE]
    pending = [j for j in jobs if j.get("stage") not in ("Delivered", "Cancelled")]
    delayed = [j for j in pending if j.get("due_date") and j["due_date"][:10] < today]
    return {
        "kpis": {
            "jobs": len(jobs), "delivered": len(delivered), "pending": len(pending),
            "delayed": len(delayed),
            "active_hours": round(sum(j["active_hours"] for j in jobs), 2),
            "rework_pct": round(100 * sum(1 for j in jobs if j["rework_count"]) / len(jobs), 1) if jobs else 0,
            "avg_efficiency": round(sum(j["efficiency"] for j in delivered) / len(delivered)) if delivered else 0,
            "running": len([j for j in jobs if j.get("running")]),
        },
        "engineers": sorted([finish(v) for v in people.values()], key=lambda x: -x["efficiency"]),
        "types": sorted([finish(v) for v in types.values()], key=lambda x: -x["jobs"]),
        "trend": [finish(v) for v in sorted(months.values(), key=lambda x: x["name"]) if v["name"]],
        "projects": sorted(projects.values(), key=lambda x: -x["active_hours"])[:12],
        "delayed_jobs": [{"id": j["id"], "number": j["number"], "project_name": j.get("project_name"),
                          "customer_name": j.get("customer_name"), "engineer_name": j.get("engineer_name"),
                          "due_date": j.get("due_date"), "stage": j.get("stage"),
                          "late_days": (dt.date.fromisoformat(today) - dt.date.fromisoformat(j["due_date"][:10])).days}
                         for j in delayed],
        "benchmarks": marks,
        "formula": ("Efficiency = 100 x (expected hours / active hours) x rework factor x delay factor. "
                    "Expected hours come from your own delivered jobs for that service type "
                    "(hours per sq km / 500 images / 10 GB), multiplied by the complexity factor "
                    "(Low 0.85, Normal 1, High 1.25, Very high 1.5). Every rework round costs 12% "
                    "(floor 60%) and a late delivery 10% (20% beyond three days). Waiting or machine "
                    "crunch time is never counted because the timer is paused."),
    }


@router.get("/processing/insights")
async def insights(user: dict = Depends(require("processing", "view")), refresh: bool = False):
    cached = await db.ai_insights.find_one({"_id": "processing"}, {"_id": 0})
    if cached and not refresh:
        return cached
    data = await analytics(user)
    out = await ask_json(
        "You are an operations analyst for a drone survey and data processing company in India. "
        "Reply with ONLY a JSON object, no prose and no markdown fences.",
        f"""Review this data processing performance summary and give management a short, fair reading.
Be careful not to judge an engineer only on raw hours: account for data size (size units),
job complexity, rework and delays.

KPIs: {data['kpis']}
Per engineer: {data['engineers']}
Per service type: {data['types']}
Monthly trend: {data['trend']}
Learned benchmarks (hours per size unit): {data['benchmarks']}

Reply exactly in this shape:
{{
  "headline": "one sentence on overall throughput and efficiency",
  "observations": ["3 to 5 short factual points, name engineers or job types where relevant"],
  "watch_outs": ["1 to 3 risks such as delays, rework or an unrealistic benchmark"],
  "recommendations": ["2 to 4 practical actions"],
  "suggested_benchmarks": {{"Orthomosaic": 0}},
  "suggested_kpis": ["2 to 4 KPIs worth tracking next, given this data"]
}}
For suggested_benchmarks give hours per size unit only for the service types where the current
benchmark looks wrong, otherwise return an empty object.""",
        session=f"processing-insights-{user['id']}")
    if not out:
        raise HTTPException(503, "The AI analyst is not available right now. The dashboard numbers above are live.")
    out["generated_at"] = now_iso()
    out["generated_by"] = user.get("name")
    await db.ai_insights.update_one({"_id": "processing"}, {"$set": out}, upsert=True)
    return out


class BenchmarkIn(BaseModel):
    benchmarks: dict


@router.post("/processing/benchmarks")
async def save_benchmarks(body: BenchmarkIn, user: dict = Depends(require("settings", "edit"))):
    clean_marks = {k: float(v) for k, v in (body.benchmarks or {}).items() if k in TYPES and float(v) > 0}
    await db.settings.update_one({"_id": "app"}, {"$set": {"processing.benchmarks": clean_marks}})
    await log(user, "update", "processing", "Updated processing benchmarks", ", ".join(clean_marks))
    return await benchmarks()


@router.post("/processing")
async def create_job(body: JobIn, user: dict = Depends(require("processing", "add"))):
    if not body.project_name.strip():
        raise HTTPException(400, "Give the project a name.")
    eng_id = body.engineer_id or user["id"]
    eng = await db.users.find_one({"id": eng_id}, {"_id": 0, "name": 1}) or {}
    job = body.model_dump()
    job.update({
        "id": new_id(), "number": await next_number("processing_job"), "stage": "Queued",
        "engineer_id": eng_id, "engineer_name": eng.get("name") or user["name"],
        "sessions": [], "active_seconds": 0, "running": False, "running_since": "",
        "needs_resume": False, "rework": [], "rework_count": 0,
        "output_link": "", "output_notes": "", "delivered_at": "",
        "created_by": user["id"], "created_by_name": user["name"],
        "created_at": now_iso(), "updated_at": now_iso(),
        "history": [{"action": "Job created", "note": body.project_name, "by": user["name"], "at": now_iso()}],
    })
    await db.processing_jobs.insert_one(dict(job))
    await log(user, "create", "processing", f"Created processing job {job['number']}", job["number"])
    if eng_id != user["id"]:
        await notify(eng_id, "New processing job",
                     f"{job['number']} - {job['project_name']} has been assigned to you.", "info",
                     "/app/processing")
    return clean({**job, **score(job, await benchmarks())})


@router.get("/processing/{jid}")
async def get_job(jid: str, user: dict = Depends(require("processing", "view"))):
    job = await db.processing_jobs.find_one(scope(user, {"id": jid}), {"_id": 0})
    if not job:
        raise HTTPException(404, "Job not found or you do not have access to it.")
    job = await persist_settle(job)
    return {**job, **score(job, await benchmarks())}


@router.patch("/processing/{jid}")
async def update_job(jid: str, body: JobIn, user: dict = Depends(require("processing", "edit"))):
    old = await db.processing_jobs.find_one(scope(user, {"id": jid}), {"_id": 0})
    if not old:
        raise HTTPException(404, "Job not found or you do not have access to it.")
    upd = body.model_dump()
    if body.engineer_id and body.engineer_id != old.get("engineer_id"):
        eng = await db.users.find_one({"id": body.engineer_id}, {"_id": 0, "name": 1}) or {}
        upd["engineer_name"] = eng.get("name") or old.get("engineer_name")
    upd["updated_at"] = now_iso()
    await db.processing_jobs.update_one({"id": jid}, {"$set": upd, "$push": {"history": {
        "action": "Job details updated", "note": "", "by": user["name"], "at": now_iso()}}})
    await log(user, "update", "processing", f"Updated {old.get('number')}", old.get("number"))
    return await get_job(jid, user)


class TimerIn(BaseModel):
    action: str                      # start | pause | finish
    note: Optional[str] = ""


@router.post("/processing/{jid}/timer")
async def timer(jid: str, body: TimerIn, user: dict = Depends(require("processing", "edit"))):
    job = await db.processing_jobs.find_one(scope(user, {"id": jid}), {"_id": 0})
    if not job:
        raise HTTPException(404, "Job not found or you do not have access to it.")
    job = await persist_settle(job)
    now = now_iso()
    if body.action == "start":
        if job.get("running"):
            raise HTTPException(400, "The timer is already running for this job.")
        upd = {"running": True, "running_since": now, "needs_resume": False, "updated_at": now}
        if job.get("stage") in ("Queued", "Data received"):
            upd["stage"] = "Processing"
        if not job.get("first_started_at"):
            upd["first_started_at"] = now
        await db.processing_jobs.update_one({"id": jid}, {"$set": upd, "$push": {"history": {
            "action": "Work started", "note": body.note or "", "by": user["name"], "at": now}}})
    elif body.action in ("pause", "finish"):
        if not job.get("running"):
            if body.action == "pause":
                raise HTTPException(400, "The timer is not running.")
            seconds = 0
        else:
            start = parse(job["running_since"])
            seconds = max(0, int((dt.datetime.now(dt.timezone.utc) - start).total_seconds())) if start else 0
        upd = {"running": False, "running_since": "", "needs_resume": False,
               "active_seconds": int(job.get("active_seconds") or 0) + seconds, "updated_at": now}
        push = {"history": {"action": "Work paused" if body.action == "pause" else "Processing finished",
                            "note": body.note or "", "by": user["name"], "at": now}}
        if seconds:
            push["sessions"] = {"start": job.get("running_since"), "end": now, "seconds": seconds,
                                "auto_stopped": False, "by": user["name"]}
        if body.action == "finish":
            upd["stage"] = "Internal QC"
        await db.processing_jobs.update_one({"id": jid}, {"$set": upd, "$push": push})
    else:
        raise HTTPException(400, "Unknown timer action.")
    return await get_job(jid, user)


class StageIn(BaseModel):
    stage: str
    note: Optional[str] = ""
    output_link: Optional[str] = ""
    output_notes: Optional[str] = ""


@router.post("/processing/{jid}/stage")
async def set_stage(jid: str, body: StageIn, user: dict = Depends(require("processing", "edit"))):
    if body.stage not in STAGES:
        raise HTTPException(400, "Unknown stage.")
    job = await db.processing_jobs.find_one(scope(user, {"id": jid}), {"_id": 0})
    if not job:
        raise HTTPException(404, "Job not found or you do not have access to it.")
    job = await persist_settle(job)
    upd = {"stage": body.stage, "updated_at": now_iso()}
    if body.output_link:
        upd["output_link"] = body.output_link
    if body.output_notes:
        upd["output_notes"] = body.output_notes
    if body.stage == "Delivered":
        upd["delivered_at"] = now_iso()
        upd["running"] = False
        if job.get("running") and job.get("running_since"):
            start = parse(job["running_since"])
            secs = max(0, int((dt.datetime.now(dt.timezone.utc) - start).total_seconds())) if start else 0
            upd["active_seconds"] = int(job.get("active_seconds") or 0) + secs
            upd["running_since"] = ""
    await db.processing_jobs.update_one({"id": jid}, {"$set": upd, "$push": {"history": {
        "action": f"Stage set to {body.stage}", "note": body.note or "",
        "by": user["name"], "at": now_iso()}}})
    await log(user, "update", "processing", f"{job.get('number')} moved to {body.stage}", job.get("number"))
    if body.stage == "Delivered":
        await notify(list({job.get("created_by")} | set(await admin_ids())), "Processing delivered",
                     f"{job.get('number')} - {job.get('project_name')} has been delivered.",
                     "success", "/app/processing")
    return await get_job(jid, user)


class ReworkIn(BaseModel):
    reason: str
    raised_by: Optional[str] = "Internal QC"


@router.post("/processing/{jid}/rework")
async def add_rework(jid: str, body: ReworkIn, user: dict = Depends(require("processing", "edit"))):
    job = await db.processing_jobs.find_one(scope(user, {"id": jid}), {"_id": 0})
    if not job:
        raise HTTPException(404, "Job not found or you do not have access to it.")
    if not body.reason.strip():
        raise HTTPException(400, "Write what has to be corrected.")
    entry = {"reason": body.reason, "raised_by": body.raised_by or "Internal QC",
             "by": user["name"], "at": now_iso()}
    await db.processing_jobs.update_one({"id": jid}, {
        "$set": {"stage": "Rework", "updated_at": now_iso()},
        "$inc": {"rework_count": 1},
        "$push": {"rework": entry, "history": {"action": "Rework raised", "note": body.reason,
                                               "by": user["name"], "at": now_iso()}}})
    await notify(job.get("engineer_id"), "Rework raised",
                 f"{job.get('number')}: {body.reason}", "warning", "/app/processing")
    return await get_job(jid, user)


class TimeIn(BaseModel):
    hours: float
    note: Optional[str] = ""


@router.post("/processing/{jid}/log-time")
async def log_time(jid: str, body: TimeIn, user: dict = Depends(require("processing", "edit"))):
    """Manual entry for work done away from the app - kept separate on the timeline."""
    job = await db.processing_jobs.find_one(scope(user, {"id": jid}), {"_id": 0})
    if not job:
        raise HTTPException(404, "Job not found or you do not have access to it.")
    seconds = int(max(0.0, float(body.hours)) * 3600)
    if seconds <= 0:
        raise HTTPException(400, "Enter how many hours to add.")
    now = now_iso()
    await db.processing_jobs.update_one({"id": jid}, {
        "$inc": {"active_seconds": seconds}, "$set": {"updated_at": now},
        "$push": {"sessions": {"start": now, "end": now, "seconds": seconds,
                               "manual": True, "by": user["name"]},
                  "history": {"action": f"Added {body.hours} hour(s) manually",
                              "note": body.note or "", "by": user["name"], "at": now}}})
    return await get_job(jid, user)


@router.delete("/processing/{jid}")
async def delete_job(jid: str, user: dict = Depends(require("processing", "delete"))):
    job = await db.processing_jobs.find_one(scope(user, {"id": jid}), {"_id": 0})
    if not job:
        raise HTTPException(404, "Job not found or you do not have access to it.")
    await db.processing_jobs.delete_one({"id": jid})
    await log(user, "delete", "processing", f"Deleted {job.get('number')}", job.get("number"))
    return {"ok": True}
