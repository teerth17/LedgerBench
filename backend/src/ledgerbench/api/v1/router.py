"""Route registration for API version 1."""

from fastapi import APIRouter

from ledgerbench.api.v1.endpoints.exports import router as exports_router
from ledgerbench.api.v1.endpoints.health import router as health_router
from ledgerbench.api.v1.endpoints.readiness import router as readiness_router
from ledgerbench.api.v1.endpoints.replays import router as replays_router
from ledgerbench.api.v1.endpoints.runs import router as runs_router
from ledgerbench.api.v1.endpoints.scenarios import router as scenarios_router
from ledgerbench.api.v1.endpoints.suites import router as suites_router

router = APIRouter()
router.include_router(exports_router)
router.include_router(health_router)
router.include_router(readiness_router)
router.include_router(replays_router)
router.include_router(runs_router)
router.include_router(scenarios_router)
router.include_router(suites_router)
