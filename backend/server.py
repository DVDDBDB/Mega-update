import logging
import os

from dotenv import load_dotenv
from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware

load_dotenv()

from app.db import ensure_indexes  # noqa: E402
from app.routers import (  # noqa: E402
    admin, audits, auth, crm, demos, docs, inventory, processing, profit, repairs, staff,
)
from app.seed import seed  # noqa: E402

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("erp")

app = FastAPI(title="Megatronix Vision ERP & CRM API")
api = APIRouter(prefix="/api")


@api.get("/")
async def root():
    return {"message": "Megatronix Vision ERP & CRM API", "status": "ok"}


api.include_router(auth.router)
api.include_router(staff.router)
api.include_router(crm.router)
api.include_router(docs.router)
api.include_router(inventory.router)
api.include_router(audits.router)
api.include_router(demos.router)
api.include_router(repairs.router)
api.include_router(processing.router)
api.include_router(profit.router)
api.include_router(admin.router)
app.include_router(api)

app.add_middleware(
    CORSMiddleware,
    allow_origins=os.environ.get("CORS_ORIGINS", "*").split(","),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
async def startup():
    try:
        await ensure_indexes()
        await seed()
        logger.info("Database ready and seeded.")
    except Exception as e:  # pragma: no cover
        logger.exception("Startup error: %s", e)
