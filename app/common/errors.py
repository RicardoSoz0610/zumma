"""One error format for every response that is not a success."""

import logging
import traceback

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from starlette.exceptions import HTTPException

logger = logging.getLogger(__name__)

DATABASE_UNAVAILABLE = (OperationalError, InterfaceError, PoolTimeoutError)


class ErrorDetail(BaseModel):
    type: str
    code: str
    message: str
    param: str | None
    request_id: str


class ErrorBody(BaseModel):
    error: ErrorDetail


class ApiError(Exception):
    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        param: str | None = None,
        type: str = "invalid_request_error",
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.message = message
        self.param = param
        self.type = type
        self.headers = headers


def error_response(request: Request, error: ApiError) -> JSONResponse:
    body = ErrorBody(
        error=ErrorDetail(
            type=error.type,
            code=error.code,
            message=error.message,
            param=error.param,
            request_id=request.state.request_id,
        )
    )
    return JSONResponse(body.model_dump(), status_code=error.status, headers=error.headers)


def from_validation(error: RequestValidationError) -> ApiError:
    """Explains the first problem. It never repeats the value, which can be fiscal data."""
    problem = error.errors()[0]
    kind, location = problem["type"], problem["loc"]
    param = str(location[1]) if len(location) > 1 and location[0] != "path" else None

    if kind == "json_invalid":
        return ApiError(400, "json_invalid", "The body is not valid JSON.")
    if param is None and kind == "value_error":
        return ApiError(400, "body_invalid", f"{problem['msg'].removeprefix('Value error, ')}.")
    if param is None:
        return ApiError(
            400, "body_invalid", "Send a JSON object with Content-Type: application/json."
        )
    if kind == "missing":
        return ApiError(400, "parameter_missing", f"{param} is required.", param=param)
    if kind == "extra_forbidden":
        return ApiError(400, "parameter_unknown", "This parameter does not exist.", param=param)
    if param == "amount" and kind.startswith("int"):
        message = "amount must be an integer in cents. For $1,249.90 send 124990."
        return ApiError(400, "parameter_invalid_integer", message, param=param)
    reason = problem["msg"].removeprefix("Value error, ")
    return ApiError(400, "parameter_invalid", f"{param} is not valid: {reason}.", param=param)


def from_exception(error: Exception) -> ApiError:
    """For errors nobody expected. The client learns nothing about our internals."""
    # The message of a database error can contain fiscal data, so we log only type and place.
    place = "".join(traceback.format_tb(error.__traceback__))
    logger.error("unexpected %s\n%s", type(error).__name__, place)
    if isinstance(error, DATABASE_UNAVAILABLE):
        message = "We cannot process the request right now. Send it again."
        return ApiError(503, "service_unavailable", message, type="api_error")
    message = "Something failed on our side. Send the request again."
    return ApiError(500, "internal_error", message, type="api_error")


def add_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def api_error(request: Request, error: ApiError) -> JSONResponse:
        return error_response(request, error)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, error: RequestValidationError) -> JSONResponse:
        return error_response(request, from_validation(error))

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, error: HTTPException) -> JSONResponse:
        code = {404: "resource_missing", 405: "method_not_allowed"}.get(
            error.status_code, "body_invalid"
        )
        return error_response(
            request, ApiError(error.status_code, code, f"{error.detail}.", headers=error.headers)
        )
