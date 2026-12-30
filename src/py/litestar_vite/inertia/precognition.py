"""Precognition support for real-time form validation.

Precognition is a Laravel protocol for running server-side validation without
executing handler side effects. This module provides Litestar integration.

Usage:
    1. Enable in config: ``InertiaConfig(precognition=True)``
    2. Add ``@precognition`` decorator to route handlers

The plugin automatically handles validation failures (422 responses).
The decorator prevents handler execution on successful validation (204 responses).

See: https://laravel.com/docs/precognition

Note on Rate Limiting:
    Real-time validation can result in many requests. Laravel has no official
    rate limiting solution for Precognition. Consider:
    - Throttling Precognition requests separately from normal requests
    - Using debounce on the frontend (laravel-precognition libraries do this)
    - Implementing custom rate limiting that checks for Precognition header
"""

import re
from enum import Enum
from functools import wraps
from typing import TYPE_CHECKING, Any, cast

from litestar import MediaType, Response
from litestar.exceptions import ValidationException
from litestar.status_codes import HTTP_204_NO_CONTENT, HTTP_422_UNPROCESSABLE_ENTITY

from litestar_vite.inertia._utils import InertiaHeaders

if TYPE_CHECKING:
    from collections.abc import Callable

    from litestar import Request

__all__ = (
    "PrecognitionResponse",
    "create_precognition_exception_handler",
    "normalize_validation_errors",
    "precognition",
)


_ARRAY_INDEX_RE = re.compile(r"\[(\d+)\]")


def _normalize_validation_key(key: str) -> str:
    """Convert bracketed array-index paths to Laravel dot notation.

    Args:
        key: Raw Litestar validation field path such as ``items[0].email``.

    Returns:
        Dot-delimited field path with repeated, leading, and trailing dots removed.
    """
    dotted = _ARRAY_INDEX_RE.sub(r".\1", key)
    return re.sub(r"\.{2,}", ".", dotted).strip(".")


def normalize_validation_errors(exc: ValidationException, validate_only: "set[str] | None" = None) -> "dict[str, Any]":
    """Normalize Litestar validation errors to Laravel format.

    Laravel's Precognition protocol expects errors in this format:
    ```json
    {
        "message": "The given data was invalid.",
        "errors": {
            "email": ["The email field is required."],
            "password": ["The password must be at least 8 characters."]
        }
    }
    ```

    Structured error entries are read from ``exc.extra`` first (used by real
    Litestar 2 and 3 validation failures) before falling back to legacy list
    ``exc.detail`` values and string ``exc.detail`` messages under ``_root``.

    Args:
        exc: The ValidationException from Litestar.
        validate_only: If provided, only include errors for these fields.
            Both dot and bracket array-index notation are accepted.

    Returns:
        A dict in Laravel's validation error format.
    """
    errors: "dict[str, list[str]]" = {}
    normalized_only = {_normalize_validation_key(field) for field in validate_only} if validate_only else None

    raw_errors: "list[Any] | None" = None
    if isinstance(exc.extra, list) and exc.extra:
        raw_errors = exc.extra
    elif isinstance(exc.detail, list):  # pyright: ignore[reportUnnecessaryIsInstance]
        raw_errors = exc.detail

    if raw_errors is not None:
        for error in raw_errors:
            if isinstance(error, dict):
                error_dict = cast("dict[str, Any]", error)
                raw_key = str(error_dict.get("key", ""))
                key = _normalize_validation_key(raw_key) if raw_key else ""
                message = str(error_dict.get("message", str(error_dict)))
                raw_source = error_dict.get("source", "")
                source = str(raw_source.value) if isinstance(raw_source, Enum) else str(raw_source)

                if source and key:
                    field_name = f"{source}.{key}" if source != "body" else key
                elif key:
                    field_name = key
                else:
                    field_name = "_root"

                if normalized_only and field_name not in normalized_only:
                    continue

                if field_name not in errors:
                    errors[field_name] = []
                errors[field_name].append(message)
    elif isinstance(exc.detail, str) and exc.detail:  # pyright: ignore[reportUnnecessaryIsInstance]
        errors["_root"] = [exc.detail]

    return {"message": "The given data was invalid.", "errors": errors}


class PrecognitionResponse(Response[Any]):
    """Response for successful Precognition validation.

    Returns 204 No Content with Precognition-Success header.
    """

    def __init__(self) -> None:
        super().__init__(
            content=None, status_code=HTTP_204_NO_CONTENT, headers={InertiaHeaders.PRECOGNITION_SUCCESS.value: "true"}
        )


def create_precognition_exception_handler(
    *, fallback_handler: "Callable[[Request[Any, Any, Any], ValidationException], Response[Any]] | None" = None
) -> "Callable[[Request[Any, Any, Any], ValidationException], Response[Any]]":
    """Create an exception handler for ValidationException that supports Precognition.

    This handler checks if the request is a Precognition request and returns
    errors in Laravel's format. For non-Precognition requests, it either uses
    the fallback handler or returns Litestar's default format.

    Args:
        fallback_handler: Optional handler for non-Precognition requests.
            If not provided, returns a standard JSON error response.

    Returns:
        An exception handler function suitable for Litestar's exception_handlers.
    """

    def handler(request: "Request[Any, Any, Any]", exc: ValidationException) -> "Response[Any]":
        precognition_header = request.headers.get(InertiaHeaders.PRECOGNITION.value.lower())
        is_precognition = precognition_header == "true"

        if is_precognition:
            validate_only_header = request.headers.get(InertiaHeaders.PRECOGNITION_VALIDATE_ONLY.value.lower())
            validate_only = (
                {field.strip() for field in validate_only_header.split(",") if field.strip()}
                if validate_only_header
                else None
            )

            error_data = normalize_validation_errors(exc, validate_only)

            if validate_only and not error_data["errors"]:
                return PrecognitionResponse()

            return Response(
                content=error_data,
                status_code=HTTP_422_UNPROCESSABLE_ENTITY,
                media_type=MediaType.JSON,
                headers={InertiaHeaders.PRECOGNITION.value: "true"},
            )

        if fallback_handler is not None:
            return fallback_handler(request, exc)

        return Response(
            content={
                "status_code": HTTP_422_UNPROCESSABLE_ENTITY,
                "detail": "Validation failed",
                "extra": exc.extra if exc.extra is not None else (exc.detail or []),
            },
            status_code=HTTP_422_UNPROCESSABLE_ENTITY,
            media_type=MediaType.JSON,
        )

    return handler


def precognition(fn: "Callable[..., Any]") -> "Callable[..., Any]":
    """Decorator to enable Precognition on a route handler.

    When a Precognition request passes DTO validation, this decorator
    returns a 204 No Content response instead of executing the handler body.
    This prevents side effects (database writes, emails, etc.) during validation.

    Args:
        fn: The route handler function to wrap.

    Returns:
        A wrapped handler that short-circuits on valid Precognition requests.

    Example:
        ```python
        from litestar import Request, post
        from litestar.params import JSONBody
        from litestar_vite.inertia import precognition, InertiaRedirect

        @post("/users")
        @precognition
        async def create_user(request: Request, data: JSONBody[UserDTO]) -> InertiaRedirect:
            user = await User.create(**data.dict())
            return InertiaRedirect(request, f"/users/{user.id}")
        ```

    Note:
        - Validation errors are handled by the exception handler (automatic)
        - This decorator handles the success case (prevents handler execution)
        - The decorator checks for Precognition header AFTER DTO validation
    """
    import asyncio
    import inspect

    @wraps(fn)
    def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
        request = _find_request(args, kwargs)  # pyright: ignore[reportUnknownVariableType]

        if request is not None:
            precognition_header = request.headers.get(InertiaHeaders.PRECOGNITION.value.lower())
            if precognition_header == "true":
                return PrecognitionResponse()

        return fn(*args, **kwargs)

    @wraps(fn)
    async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
        request = _find_request(args, kwargs)  # pyright: ignore[reportUnknownVariableType]

        if request is not None:
            precognition_header = request.headers.get(InertiaHeaders.PRECOGNITION.value.lower())
            if precognition_header == "true":
                return PrecognitionResponse()

        result = fn(*args, **kwargs)
        if asyncio.iscoroutine(result):
            return await result
        return result

    if inspect.iscoroutinefunction(fn):
        return async_wrapper
    return sync_wrapper


def _find_request(args: tuple[Any, ...], kwargs: "dict[str, Any]") -> "Request[Any, Any, Any] | None":  # pyright: ignore[reportUnknownParameterType]
    """Find Request object in function arguments.

    Args:
        args: Positional arguments to the handler.
        kwargs: Keyword arguments to the handler.

    Returns:
        The Request object if found, otherwise None.
    """
    from litestar import Request

    from litestar_vite.inertia.middleware import get_current_inertia_request

    if "request" in kwargs:
        req = kwargs["request"]
        if isinstance(req, Request):  # pyright: ignore[reportUnknownVariableType]
            return req  # pyright: ignore[reportUnknownVariableType]

    for arg in args:
        if isinstance(arg, Request):  # pyright: ignore[reportUnknownVariableType]
            return arg  # pyright: ignore[reportUnknownVariableType]

    return get_current_inertia_request()
