"""Request-scoped transient state and redirect persistence for Inertia shared props, flash, and errors."""

import base64
import binascii
import hashlib
import hmac
import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

from litestar.datastructures import Cookie
from litestar.exceptions import ImproperlyConfiguredException, SerializationException
from litestar.serialization import decode_json, encode_json

from litestar_vite._compat import get_plugin
from litestar_vite.inertia.plugin import InertiaPlugin

if TYPE_CHECKING:
    from litestar.connection import ASGIConnection


logger = logging.getLogger("litestar_vite")

_TRANSIENT_STATE_SCOPE_KEY = "_litestar_vite_inertia_shared"
_PROP_CACHE_SCOPE_KEY = "_litestar_vite_inertia_prop_cache"
_REDIRECT_COOKIE_STATE_KEY = "_litestar_vite_inertia_cookie_state"
_REDIRECT_COOKIE_CLEAR_KEY = "_litestar_vite_inertia_clear_cookie"
_REDIRECT_COOKIE_NAME = "_inertia_state"
_REDIRECT_COOKIE_TTL_SECONDS = 60
_REDIRECT_COOKIE_MAX_FUTURE_SKEW_SECONDS = 5
_MAX_REDIRECT_COOKIE_BYTES = 3800
_REDIRECT_COOKIE_DOMAIN_PREFIX = b"litestar-vite:inertia-redirect:"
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
    """Whether the pending transient state was written to the redirect transport."""
    dropped_keys: tuple[str, ...] = ()
    """Shared prop keys dropped because their values could not be serialized or exceeded cookie size limits."""
    cookie: "Cookie | None" = None
    """Signed redirect cookie to attach to the redirect response when cookie transport is active."""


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


def _resolve_redirect_cookie_key(connection: "ASGIConnection[Any, Any, Any, Any]") -> "bytes | None":
    app = getattr(connection, "app", None)
    if app is None:
        return None
    inertia_plugin = get_plugin(app, InertiaPlugin)
    if inertia_plugin is None:
        return None
    secret = inertia_plugin.config.redirect_cookie_secret
    if not isinstance(secret, (str, bytes)) or not secret:
        return None
    secret_bytes = secret.encode("utf-8") if isinstance(secret, str) else secret
    return hashlib.sha256(_REDIRECT_COOKIE_DOMAIN_PREFIX + secret_bytes).digest()


def _is_secure_request(connection: "ASGIConnection[Any, Any, Any, Any]") -> bool:
    return _scope(connection).get("scheme") == "https"


def _build_redirect_cookie(value: str, *, secure: bool, max_age: int) -> Cookie:
    return Cookie(
        key=_REDIRECT_COOKIE_NAME,
        value=value,
        max_age=max_age,
        expires=0 if max_age == 0 else None,
        path="/",
        httponly=True,
        secure=secure,
        samesite="lax",
    )


def _encode_redirect_cookie(payload: "dict[str, Any]", key: bytes) -> str:
    body_b64 = base64.urlsafe_b64encode(encode_json(payload)).rstrip(b"=")
    digest = hmac.new(key, body_b64, hashlib.sha256).digest()
    sig_b64 = base64.urlsafe_b64encode(digest).rstrip(b"=")
    return f"{body_b64.decode('ascii')}.{sig_b64.decode('ascii')}"


def _decode_redirect_cookie(raw_value: str, key: bytes) -> "dict[str, Any] | None":
    body_str, sep, sig_str = raw_value.partition(".")
    if not sep or not body_str or not sig_str or "." in sig_str:
        return None
    try:
        body_bytes = body_str.encode("ascii")
        sig_bytes = sig_str.encode("ascii")
        expected_sig = base64.urlsafe_b64encode(hmac.new(key, body_bytes, hashlib.sha256).digest()).rstrip(b"=")
        if not hmac.compare_digest(expected_sig, sig_bytes):
            return None
        padded = body_bytes + b"=" * (-len(body_bytes) % 4)
        decoded: Any = decode_json(base64.urlsafe_b64decode(padded))
    except (UnicodeEncodeError, ValueError, binascii.Error, SerializationException):
        return None
    if not isinstance(decoded, dict):
        return None
    decoded_dict = cast("dict[str, Any]", decoded)
    ts = decoded_dict.get("ts")
    now = int(time.time())
    if (
        not isinstance(ts, int)
        or isinstance(ts, bool)
        or ts < now - _REDIRECT_COOKIE_TTL_SECONDS
        or ts > now + _REDIRECT_COOKIE_MAX_FUTURE_SKEW_SECONDS
    ):
        return None
    return decoded_dict


def _state_from_cookie_payload(payload: "dict[str, Any]") -> InertiaTransientState:
    state = InertiaTransientState()
    raw_shared = payload.get("s")
    if isinstance(raw_shared, dict):
        state.shared = dict(cast("dict[str, Any]", raw_shared))
    raw_messages = payload.get("m")
    if isinstance(raw_messages, list):
        for item in cast("list[Any]", raw_messages):
            if isinstance(item, dict):
                item_dict = cast("dict[str, Any]", item)
                category = item_dict.get("category")
                message = item_dict.get("message")
                if isinstance(category, str) and isinstance(message, str):
                    state.flash.setdefault(category, []).append(message)
    raw_errors = payload.get("e")
    if isinstance(raw_errors, dict):
        state.errors = {str(k): str(v) for k, v in cast("dict[Any, Any]", raw_errors).items() if isinstance(k, str)}
    if payload.get("c") is True:
        state.clear_history = True
    return state


def _load_redirect_cookie_state(connection: "ASGIConnection[Any, Any, Any, Any]") -> "InertiaTransientState | None":
    existing_scope_state = _existing_scope_state(connection)
    if existing_scope_state is not None and _REDIRECT_COOKIE_STATE_KEY in existing_scope_state:
        cached = existing_scope_state[_REDIRECT_COOKIE_STATE_KEY]
        return cached if isinstance(cached, InertiaTransientState) else None

    cookies = getattr(connection, "cookies", None)
    raw_cookie: Any = (
        cast("Mapping[str, Any]", cookies).get(_REDIRECT_COOKIE_NAME) if isinstance(cookies, Mapping) else None
    )
    if not isinstance(raw_cookie, str) or not raw_cookie:
        return None

    key = _resolve_redirect_cookie_key(connection)
    if key is None:
        return None

    decoded = _decode_redirect_cookie(raw_cookie, key)
    cookie_state = _state_from_cookie_payload(decoded) if decoded is not None else InertiaTransientState()
    scope_state = _scope_state(connection)
    scope_state[_REDIRECT_COOKIE_STATE_KEY] = cookie_state
    scope_state[_REDIRECT_COOKIE_CLEAR_KEY] = True
    return cookie_state


def peek_redirect_cookie_shared(connection: "ASGIConnection[Any, Any, Any, Any]") -> "Mapping[str, Any]":
    """Return unconsumed shared props carried in the signed redirect cookie without consuming them."""
    cookie_state = _load_redirect_cookie_state(connection)
    return cookie_state.shared if cookie_state is not None else {}


def consume_redirect_cookie_props(
    connection: "ASGIConnection[Any, Any, Any, Any]",
) -> "tuple[dict[str, Any], dict[str, str], list[dict[str, str]]]":
    """Consume shared props, errors, and flash messages carried in the signed redirect cookie."""
    cookie_state = _load_redirect_cookie_state(connection)
    if cookie_state is None:
        return {}, {}, []
    shared = cookie_state.shared
    cookie_state.shared = {}
    errors = cookie_state.errors
    cookie_state.errors = {}
    messages = [
        {"category": category, "message": message}
        for category, items in cookie_state.flash.items()
        for message in items
    ]
    cookie_state.flash = {}
    return shared, errors, messages


def consume_redirect_cookie_clear_history(connection: "ASGIConnection[Any, Any, Any, Any]") -> bool:
    """Consume the clear-history flag carried in the signed redirect cookie."""
    cookie_state = _load_redirect_cookie_state(connection)
    if cookie_state is None:
        return False
    clear_history = cookie_state.clear_history
    cookie_state.clear_history = False
    return clear_history


def consume_redirect_cookie_clear(connection: "ASGIConnection[Any, Any, Any, Any]") -> "Cookie | None":
    """Return a clearing Set-Cookie when an incoming redirect cookie was processed on this request."""
    scope_state = _existing_scope_state(connection)
    if scope_state is None or not scope_state.pop(_REDIRECT_COOKIE_CLEAR_KEY, False):
        return None
    scope_state.pop(_REDIRECT_COOKIE_STATE_KEY, None)
    return _build_redirect_cookie("", secure=_is_secure_request(connection), max_age=0)


def _merge_flash_messages(
    existing: "list[dict[str, str]]", staged: "Mapping[str, list[str]]"
) -> "list[dict[str, str]]":
    messages = list(existing)
    for category, items in staged.items():
        for message in items:
            if category == "error":
                messages = [
                    item
                    for item in messages
                    if not (item.get("category") == "error" and item.get("message") == message)
                ]
            messages.append({"category": category, "message": message})
    if len(messages) > MAX_SESSION_FLASH_MESSAGES:
        return messages[-MAX_SESSION_FLASH_MESSAGES:]
    return messages


def _warn_redirect_state_loss(result: RedirectStatePersistence) -> None:
    if not result.had_pending or result.persisted:
        return
    if result.dropped_keys:
        logger.warning(
            "Inertia redirect dropped shared prop(s) that could not be persisted: %s. "
            "Async shared props cannot cross redirects; return a direct Inertia response or share smaller serializable values.",
            ", ".join(result.dropped_keys),
        )
        return
    logger.warning(
        "Inertia redirect could not persist staged state because this request has no writable Litestar session "
        "or redirect_cookie_secret. Configure InertiaConfig.redirect_cookie_secret or ensure the configured "
        "Litestar session middleware covers this route."
    )


def has_redirect_state_transport(connection: "ASGIConnection[Any, Any, Any, Any]") -> bool:
    """Return whether this request exposes a redirect cookie or writable session transport."""
    return _resolve_redirect_cookie_key(connection) is not None or _session(connection) is not None


def _build_redirect_cookie_payload(
    connection: "ASGIConnection[Any, Any, Any, Any]",
    incoming: "InertiaTransientState | None",
    local: "InertiaTransientState | None",
) -> "tuple[bool, dict[str, Any], list[str]]":
    shared_raw: dict[str, Any] = {}
    errors: dict[str, str] = {}
    messages: list[dict[str, str]] = []
    clear_history = False

    for source in (incoming, local):
        if source is None:
            continue
        shared_raw.update(source.shared)
        errors.update(source.errors)
        messages = _merge_flash_messages(messages, source.flash)
        clear_history = clear_history or source.clear_history

    had_pending = bool(shared_raw or messages or errors or clear_history)
    if not had_pending:
        return False, {}, []

    from litestar_vite.inertia.helpers import (
        _UNMATERIALIZABLE_SHARED,  # pyright: ignore[reportPrivateUsage]
        _materialize_shared_value,  # pyright: ignore[reportPrivateUsage]
    )

    dropped_keys: list[str] = []
    serializable_shared: dict[str, Any] = {}
    if shared_raw:
        eval_cache = get_prop_eval_cache(connection)
        for key, value in shared_raw.items():
            materialized = _materialize_shared_value(value, cache=eval_cache)
            if materialized is _UNMATERIALIZABLE_SHARED:
                dropped_keys.append(key)
                continue
            try:
                encode_json(materialized)
            except (TypeError, ValueError, SerializationException):
                dropped_keys.append(key)
                continue
            serializable_shared[key] = materialized

    payload: dict[str, Any] = {"ts": int(time.time())}
    if serializable_shared:
        payload["s"] = serializable_shared
    if messages:
        payload["m"] = messages
    if errors:
        payload["e"] = errors
    if clear_history:
        payload["c"] = True
    return True, payload, dropped_keys


def _encode_bounded_redirect_cookie(
    payload: "dict[str, Any]", cookie_key: bytes, dropped_keys: "list[str]"
) -> "tuple[str | None, bool]":
    if len(payload) == 1:
        return None, False
    encoded = _encode_redirect_cookie(payload, cookie_key)
    if len(encoded) > _MAX_REDIRECT_COOKIE_BYTES and "s" in payload:
        shared_dict = cast("dict[str, Any]", payload.pop("s"))
        dropped_keys.extend(shared_dict.keys())
        if len(payload) == 1:
            return None, False
        encoded = _encode_redirect_cookie(payload, cookie_key)
    if len(encoded) > _MAX_REDIRECT_COOKIE_BYTES:
        logger.warning(
            "Inertia redirect cookie payload (%d bytes) exceeded %d-byte limit and could not be persisted.",
            len(encoded),
            _MAX_REDIRECT_COOKIE_BYTES,
        )
        return None, True
    return encoded, False


def _persist_to_redirect_cookie(
    connection: "ASGIConnection[Any, Any, Any, Any]", cookie_key: bytes
) -> RedirectStatePersistence:
    incoming = _load_redirect_cookie_state(connection)
    local = peek_transient_state(connection)
    had_pending, payload, dropped_keys = _build_redirect_cookie_payload(connection, incoming, local)
    if not had_pending:
        clear_cookie = consume_redirect_cookie_clear(connection)
        return RedirectStatePersistence(had_pending=False, persisted=False, cookie=clear_cookie)

    consume_transient_state(connection)
    scope_state = _existing_scope_state(connection)
    had_incoming_cookie = bool(scope_state is not None and scope_state.pop(_REDIRECT_COOKIE_CLEAR_KEY, False))
    if scope_state is not None:
        scope_state.pop(_REDIRECT_COOKIE_STATE_KEY, None)

    secure = _is_secure_request(connection)
    encoded, exceeded_limit = _encode_bounded_redirect_cookie(payload, cookie_key, dropped_keys)
    dropped = tuple(dropped_keys)
    if encoded is None:
        clear_cookie = _build_redirect_cookie("", secure=secure, max_age=0) if had_incoming_cookie else None
        result = RedirectStatePersistence(had_pending=True, persisted=False, dropped_keys=dropped, cookie=clear_cookie)
        if not exceeded_limit:
            _warn_redirect_state_loss(result)
        return result

    cookie = _build_redirect_cookie(encoded, secure=secure, max_age=_REDIRECT_COOKIE_TTL_SECONDS)
    result = RedirectStatePersistence(had_pending=True, persisted=not dropped, dropped_keys=dropped, cookie=cookie)
    _warn_redirect_state_loss(result)
    return result


def persist_transient_state_for_redirect(connection: "ASGIConnection[Any, Any, Any, Any]") -> RedirectStatePersistence:
    """Persist supported transient state to the signed redirect cookie or session handoff keys."""
    cookie_key = _resolve_redirect_cookie_key(connection)
    if cookie_key is not None:
        return _persist_to_redirect_cookie(connection, cookie_key)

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
        existing_messages: list[dict[str, str]] = (
            list(cast("list[dict[str, str]]", raw_messages)) if isinstance(raw_messages, list) else []
        )
        session["_messages"] = _merge_flash_messages(existing_messages, state.flash)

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
