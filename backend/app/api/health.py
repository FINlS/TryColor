from typing import Literal
from uuid import UUID, uuid4

import psycopg
from fastapi import APIRouter, Response
from pydantic import BaseModel

from app.core import readiness
from app.core.config import Settings


class HealthStatus(BaseModel):
    status: Literal["ok"] = "ok"


class ServiceUnavailable(BaseModel):
    code: Literal["service_unavailable"] = "service_unavailable"
    message: str = "A required service is unavailable."
    request_id: UUID


def health_router(settings: Settings) -> APIRouter:
    router = APIRouter(prefix="/health", tags=["health"])

    @router.get("/live", response_model=HealthStatus)
    def live() -> HealthStatus:
        return HealthStatus()

    @router.get(
        "/ready",
        response_model=HealthStatus,
        responses={503: {"model": ServiceUnavailable}},
    )
    def ready(response: Response) -> HealthStatus | Response:
        response.headers["Cache-Control"] = "no-store"
        try:
            readiness.check_database(settings)
            readiness.check_storage(settings)
        except (psycopg.Error, OSError, readiness.SchemaNotReady):
            error = ServiceUnavailable(request_id=uuid4())
            return Response(
                content=error.model_dump_json(),
                status_code=503,
                media_type="application/json",
                headers={"Cache-Control": "no-store", "Retry-After": "3"},
            )
        return HealthStatus()

    return router
