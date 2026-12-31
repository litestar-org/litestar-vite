"""Request-scoped transient state and redirect session persistence for Inertia shared props, flash, and errors."""

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

from litestar.exceptions import ImproperlyConfiguredException

if TYPE_CHECKING:
    from litestar.connection import ASGIConnection


logger = logging.getLogger("litestar_vite")

_TRANSIENT_STATE_SCOPE_KEY = "_litestar_vite_inertia_shared"
_PROP_CACHE_SCOPE_KEY = "_litestar_vite_inertia_prop_cache"
MAX_SESSION_FLASH_MESSAGES = 20


def _empty_shared() -> "dict[str, Any]":
    return {}


def _empty_flash() -> "dict[str, list[str]]":
    return {}


def _empty_errors() -> "dict[str, str]":
    return {}


@dataclass
class InertiaTransientState:
    """Current-request state staged by Inertia helpers (`share`, `flash`, `error`, `clear_history`)."""

    shared: dict[str, Any] = field(default_factory=_empty_shared)
    """Shared prop key-value pairs staged for the current request via `share()`."""
    flash: dict[str, list[str]] = field(default_factory=_empty_flash)
    """Flash messages grouped by category staged via `flash()`."""
    errors: dict[str, str] = field(default_factory=_empty_errors)
    """Validation error messages keyed by field name staged via `error()`."""
    clear_history: bool = False
    """Whether `clear_history()` was called to clear encrypted browser history on the next response."""


@dataclass(frozen=True)
class RedirectStatePersistence:
    """Result of attempting to persist transient Inertia state across a redirect."""

    had_pending: bool
    """Whether any transient state (`shared`, `flash`, `errors`, `clear_history`) was pending before redirect."""
    persisted: bool
    """Whether the pending transient state was written to the session store."""
    dropped_keys: tuple[str, ...] = ()
    """Shared prop keys dropped because their values could not be serialized into the session."""


def _scope(connection: "ASGIConnection[Any, Any, Any, Any]") -> "dict[str, Any]":
    scope = getattr(connection, "scope", None)
    if not isinstance(scope, dict):
        msg = "Inertia transient state requires a mutable ASGI scope."
        raise ImproperlyConfiguredException(msg)
    return cast("dict[str, Any]", scope)


def _scope_state(connection: "ASGIConnection[Any, Any, Any, Any]") -> "dict[str, Any]":
    scope = _scope(connection)
    raw_state = scope.get("state")
    if raw_state is None:
        state_dict: dict[str, Any] = {}
        scope["state"] = state_dict
        return state_dict
    if isinstance(raw_state, dict):
        return cast("dict[str, Any]", raw_state)
    msg = "Inertia transient state requires scope['state'] to be a mutable dict."
    raise ImproperlyConfiguredException(msg)


def _existing_scope_state(connection: "ASGIConnection[Any, Any, Any, Any]") -> "dict[str, Any] | None":
    raw_state = _scope(connection).get("state")
    return cast("dict[str, Any]", raw_state) if isinstance(raw_state, dict) else None


def get_prop_eval_cache(connection: "ASGIConnection[Any, Any, Any, Any]") -> "dict[int, tuple[Any, Any]]":
    """Return the per-request prop evaluation cache attached to ``scope['state']``."""
    scope_state = _scope_state(connection)
    cache = scope_state.get(_PROP_CACHE_SCOPE_KEY)
    if not isinstance(cache, dict):
        cache = {}
        scope_state[_PROP_CACHE_SCOPE_KEY] = cache
    return cast("dict[int, tuple[Any, Any]]", cache)


def get_transient_state(connection: "ASGIConnection[Any, Any, Any, Any]") -> InertiaTransientState:
    """Return the connection's transient state, creating it when absent."""
    scope_state = _scope_state(connection)
    state = scope_state.get(_TRANSIENT_STATE_SCOPE_KEY)
    if not isinstance(state, InertiaTransientState):
        state = InertiaTransientState()
    scope_state[_TRANSIENT_STATE_SCOPE_KEY] = state
    return state


def peek_transient_state(connection: "ASGIConnection[Any, Any, Any, Any]") -> "InertiaTransientState | None":
    """Return transient state without creating or consuming it."""
    scope_state = _existing_scope_state(connection)
    if scope_state is None:
        return None
    state = scope_state.get(_TRANSIENT_STATE_SCOPE_KEY)
    return state if isinstance(state, InertiaTransientState) else None


def consume_transient_state(connection: "ASGIConnection[Any, Any, Any, Any]") -> InertiaTransientState:
    """Remove and return all transient state from the connection."""
    scope_state = _existing_scope_state(connection)
    state = scope_state.pop(_TRANSIENT_STATE_SCOPE_KEY, None) if scope_state is not None else None
    return state if isinstance(state, InertiaTransientState) else InertiaTransientState()


def _discard_empty_state(connection: "ASGIConnection[Any, Any, Any, Any]", state: InertiaTransientState) -> None:
    if state.shared or state.flash or state.errors or state.clear_history:
        return
    scope_state = _existing_scope_state(connection)
    if scope_state is not None and scope_state.get(_TRANSIENT_STATE_SCOPE_KEY) is state:
        scope_state.pop(_TRANSIENT_STATE_SCOPE_KEY, None)


def stage_shared(connection: "ASGIConnection[Any, Any, Any, Any]", key: str, value: Any) -> None:
    """Stage one raw shared prop for the current response."""
    get_transient_state(connection).shared[key] = value


def stage_flash(connection: "ASGIConnection[Any, Any, Any, Any]", message: str, category: str = "info") -> None:
    """Append one flash message for the current response."""
    get_transient_state(connection).flash.setdefault(category, []).append(message)


def stage_error(connection: "ASGIConnection[Any, Any, Any, Any]", key: str, message: str) -> None:
    """Stage one validation error for the current response."""
    get_transient_state(connection).errors[key] = message


def stage_clear_history(connection: "ASGIConnection[Any, Any, Any, Any]") -> None:
    """Mark the current response as clearing encrypted browser history."""
    get_transient_state(connection).clear_history = True


def consume_shared(connection: "ASGIConnection[Any, Any, Any, Any]") -> "dict[str, Any]":
    """Consume current-request shared props."""
    state = peek_transient_state(connection)
    if state is None:
        return {}
    shared = state.shared
    state.shared = {}
    _discard_empty_state(connection, state)
    return shared


def consume_flash(connection: "ASGIConnection[Any, Any, Any, Any]") -> "dict[str, list[str]]":
    """Consume current-request flash messages."""
    state = peek_transient_state(connection)
    if state is None:
        return {}
    flash = state.flash
    state.flash = {}
    _discard_empty_state(connection, state)
    return flash


def consume_errors(connection: "ASGIConnection[Any, Any, Any, Any]") -> "dict[str, str]":
    """Consume current-request validation errors."""
    state = peek_transient_state(connection)
    if state is None:
        return {}
    errors = state.errors
    state.errors = {}
    _discard_empty_state(connection, state)
    return errors


def consume_clear_history(connection: "ASGIConnection[Any, Any, Any, Any]") -> bool:
    """Consume the current-request clear-history flag."""
    state = peek_transient_state(connection)
    if state is None:
        return False
    clear_history = state.clear_history
    state.clear_history = False
    _discard_empty_state(connection, state)
    return clear_history


def _session(connection: "ASGIConnection[Any, Any, Any, Any]") -> "dict[str, Any] | None":
    session = _scope(connection).get("session")
    return cast("dict[str, Any]", session) if isinstance(session, dict) else None


def _warn_redirect_state_loss(result: RedirectStatePersistence) -> None:
    if not result.had_pending or result.persisted:
        return
    if result.dropped_keys:
        logger.warning(
            "Inertia redirect dropped shared prop(s) that cannot be materialized synchronously: %s. "
            "Async shared props cannot cross redirects; return a direct Inertia response or share serializable values.",
            ", ".join(result.dropped_keys),
        )
        return
    logger.warning(
        "Inertia redirect could not persist staged state because this request has no writable Litestar session. "
        "Ensure the configured Litestar session middleware covers this route."
    )


def has_redirect_state_transport(connection: "ASGIConnection[Any, Any, Any, Any]") -> bool:
    """Return whether this request exposes a writable session transport."""
    return _session(connection) is not None


def persist_transient_state_for_redirect(connection: "ASGIConnection[Any, Any, Any, Any]") -> RedirectStatePersistence:
    """Persist supported transient state into the session handoff keys."""
    state = peek_transient_state(connection)
    had_pending = bool(state and (state.shared or state.flash or state.errors or state.clear_history))
    if not had_pending or state is None:
        return RedirectStatePersistence(had_pending=False, persisted=False)

    session = _session(connection)
    if session is None:
        consume_transient_state(connection)
        result = RedirectStatePersistence(had_pending=True, persisted=False)
        _warn_redirect_state_loss(result)
        return result

    from litestar_vite.inertia.helpers import (
        _UNMATERIALIZABLE_SHARED,  # pyright: ignore[reportPrivateUsage]
        _materialize_shared_value,  # pyright: ignore[reportPrivateUsage]
    )

    dropped_keys: list[str] = []
    if state.shared:
        eval_cache = get_prop_eval_cache(connection)
        raw_session_shared: Any = session.setdefault("_shared", {})
        session_shared = cast("dict[str, Any]", raw_session_shared) if isinstance(raw_session_shared, dict) else {}
        if session_shared is not raw_session_shared:
            session["_shared"] = session_shared
        for key, value in state.shared.items():
            materialized = _materialize_shared_value(value, cache=eval_cache)
            if materialized is _UNMATERIALIZABLE_SHARED:
                dropped_keys.append(key)
                continue
            session_shared[key] = materialized

    if state.flash:
        raw_messages: Any = session.get("_messages")
        session_messages: list[dict[str, str]] = (
            list(cast("list[dict[str, str]]", raw_messages)) if isinstance(raw_messages, list) else []
        )
        for category, messages in state.flash.items():
            for message in messages:
                if category == "error":
                    session_messages = [
                        item
                        for item in session_messages
                        if not (item.get("category") == "error" and item.get("message") == message)
                    ]
                session_messages.append({"category": category, "message": message})
        if len(session_messages) > MAX_SESSION_FLASH_MESSAGES:
            session["_messages"] = session_messages[-MAX_SESSION_FLASH_MESSAGES:]
        else:
            session["_messages"] = session_messages

    if state.errors:
        raw_errors: Any = session.setdefault("_errors", {})
        session_errors = cast("dict[str, str]", raw_errors) if isinstance(raw_errors, dict) else {}
        if session_errors is not raw_errors:
            session["_errors"] = session_errors
        session_errors.update(state.errors)

    if state.clear_history:
        session["_inertia_clear_history"] = True

    consume_transient_state(connection)
    dropped = tuple(dropped_keys)
    result = RedirectStatePersistence(had_pending=True, persisted=not dropped, dropped_keys=dropped)
    _warn_redirect_state_loss(result)
    return result
