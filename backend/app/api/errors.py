from uuid import UUID, uuid4

import psycopg
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel


class ErrorResponse(BaseModel):
    code: str
    message: str
    request_id: UUID


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, headers: dict[str, str] | None = None):
        self.status = status
        self.code = code
        self.message = message
        self.headers = headers or {}


def unauthorized() -> ApiError:
    return ApiError(401, "invalid_credentials", "Invalid credentials or inactive session.", {"WWW-Authenticate": "Bearer"})


def error_models(*statuses: int) -> dict:
    return {status: {"model": ErrorResponse} for status in statuses}


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def api_error(request: Request, error: ApiError) -> JSONResponse:
        body = ErrorResponse(code=error.code, message=error.message, request_id=uuid4())
        return JSONResponse(body.model_dump(mode="json"), error.status, {"Cache-Control": "no-store", **error.headers})

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, error: RequestValidationError) -> JSONResponse:
        return await api_error(request, ApiError(422, "invalid_request", "One or more request fields are invalid."))

    @app.exception_handler(psycopg.OperationalError)
    async def database_unavailable(request: Request, error: psycopg.OperationalError) -> JSONResponse:
        return await api_error(request, ApiError(503, "service_unavailable", "A required service is unavailable.", {"Retry-After": "3"}))
