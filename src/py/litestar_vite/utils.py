"""Filesystem, package resource, and `.litestar.json` bridge reading utilities."""

__all__ = (
    "find_node_modules_dirs",
    "find_workspace_search_dirs",
    "get_package_path",
    "get_static_resource_path",
    "read_bridge_config",
    "read_hotfile_url",
    "read_text_file",
)

import os
from importlib.util import find_spec
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

from litestar.exceptions import SerializationException
from litestar.serialization import decode_json


def get_package_path(*parts: str) -> Path:
    """Resolve a path inside the installed litestar-vite package.

    Args:
        *parts: Path segments relative to the package root.

    Returns:
        The resolved package path.
    """
    spec = find_spec("litestar_vite")
    if spec and spec.origin:
        return Path(spec.origin).parent.joinpath(*parts)
    return Path(__file__).resolve().parent.joinpath(*parts)


def get_static_resource_path(filename: str) -> Path:
    """Resolve a bundled static resource path.

    Args:
        filename: Static file name inside the package static directory.

    Returns:
        Path to the bundled resource.
    """
    return get_package_path("static", filename)


def read_text_file(path: Path, *, encoding: str = "utf-8") -> str:
    """Read a text file with consistent encoding.

    Args:
        path: File path to read.
        encoding: Text encoding.

    Returns:
        File contents.
    """
    return path.read_text(encoding=encoding)


def find_workspace_search_dirs(root_dir: Path) -> tuple[Path, ...]:
    """Return candidate directories from ``root_dir`` up to the nearest workspace or VCS root.

    Walks ``root_dir`` and its ancestors, stopping inclusively at the nearest
    workspace root (``package.json`` declaring non-empty ``workspaces``,
    ``pnpm-workspace.yaml``, or ``deno.json`` declaring non-empty ``workspace``)
    or VCS root (``.git``, ``.hg``, ``.jj``). When no workspace or VCS boundary
    exists in any ancestor, returns only ``(start,)`` so unrelated parent
    directories outside the project are never searched.

    Args:
        root_dir: Project or workspace package directory to start from.

    Returns:
        Ordered tuple of directories from nearest (``root_dir``) to the boundary root.
    """
    start = root_dir if root_dir.is_absolute() else root_dir.absolute()
    candidates: list[Path] = []
    for directory in (start, *start.parents):
        candidates.append(directory)
        if _is_workspace_root(directory) or _is_vcs_root(directory):
            return tuple(candidates)
    return (start,)


def find_node_modules_dirs(root_dir: Path) -> tuple[Path, ...]:
    """Return existing ``node_modules`` directories from ``root_dir`` up to the workspace boundary.

    Args:
        root_dir: Project or workspace package directory to start from.

    Returns:
        Ordered tuple of existing ``node_modules`` directories, nearest first.
    """
    return tuple(
        node_modules
        for directory in find_workspace_search_dirs(root_dir)
        if (node_modules := directory / "node_modules").is_dir()
    )


def _is_vcs_root(directory: Path) -> bool:
    """Return ``True`` when ``directory`` contains a VCS root marker."""
    return any((directory / marker).exists() for marker in (".git", ".hg", ".jj"))


def _is_workspace_root(directory: Path) -> bool:
    """Return ``True`` when ``directory`` declares a JS/TS workspace root."""
    if (directory / "pnpm-workspace.yaml").is_file():
        return True

    package_json = directory / "package.json"
    if package_json.is_file():
        try:
            parsed = decode_json(package_json.read_bytes())
        except (OSError, SerializationException):
            parsed = None
        if isinstance(parsed, dict):
            workspaces: object = cast("dict[str, object]", parsed).get("workspaces")
            if isinstance(workspaces, list) and workspaces:
                return True
            if isinstance(workspaces, dict):
                packages: object = cast("dict[str, object]", workspaces).get("packages")
                if isinstance(packages, list) and packages:
                    return True

    deno_json = directory / "deno.json"
    if deno_json.is_file():
        try:
            parsed_deno = decode_json(deno_json.read_bytes())
        except (OSError, SerializationException):
            parsed_deno = None
        if isinstance(parsed_deno, dict):
            workspace: object = cast("dict[str, object]", parsed_deno).get("workspace")
            if isinstance(workspace, list) and workspace:
                return True

    return False


def read_hotfile_url(hotfile_path: Path) -> str:
    """Read, validate, and normalize the Vite hotfile URL.

    Validates that the hotfile contains a single ``http`` or ``https`` origin
    without whitespace, control characters, userinfo, path, query, or fragment
    components. Corrupted non-UTF-8 bytes or invalid URL content return an empty
    string while filesystem errors such as ``FileNotFoundError`` propagate.

    Args:
        hotfile_path: Path to the Vite hotfile.

    Returns:
        The validated Vite server URL without trailing slashes, or ``""`` when
        the file content is empty or invalid.
    """
    try:
        raw = hotfile_path.read_text(encoding="utf-8").strip()
    except UnicodeDecodeError:
        return ""

    if not raw or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw) or "?" in raw or "#" in raw:
        return ""

    try:
        parsed = urlsplit(raw)
        hostname = parsed.hostname
        _ = parsed.port
    except ValueError:
        return ""

    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.netloc.endswith(":")
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        return ""

    return raw.rstrip("/")


_BRIDGE_CACHE: dict[str, tuple[int, dict[str, Any]]] = {}


def _resolve_bridge_path(path: Path | None) -> Path:
    """Resolve which ``.litestar.json`` to read.

    Resolution order:
        1. Explicit ``path`` argument when provided.
        2. ``LITESTAR_VITE_CONFIG_PATH`` env var when set.
        3. ``<cwd>/.litestar.json``.
    """
    if path is not None:
        return path
    env_path = os.environ.get("LITESTAR_VITE_CONFIG_PATH")
    if env_path:
        return Path(env_path)
    return Path.cwd() / ".litestar.json"


def read_bridge_config(path: Path | None = None) -> dict[str, Any] | None:
    """Read the Litestar/Vite bridge config (``.litestar.json``).

    Resolution order for ``path``:
        1. Explicit ``path`` argument when provided.
        2. ``LITESTAR_VITE_CONFIG_PATH`` env var when set.
        3. ``<cwd>/.litestar.json``.

    Returns:
        The parsed JSON object as a dict, or ``None`` if the file is missing,
        unreadable, or does not parse as a JSON object.

    Caching:
        Per-process result cache keyed by resolved path; invalidated on mtime
        change (a single ``Path.stat()`` per call). Use
        ``read_bridge_config.cache_clear()`` in tests when the cache must be
        flushed independently of mtime (e.g., when forcing the same path to be
        re-parsed without advancing its mtime).
    """
    resolved = _resolve_bridge_path(path)
    key = str(resolved)
    try:
        stat = resolved.stat()
    except (FileNotFoundError, OSError):
        _BRIDGE_CACHE.pop(key, None)
        return None

    mtime_ns = stat.st_mtime_ns
    cached = _BRIDGE_CACHE.get(key)
    if cached is not None and cached[0] == mtime_ns:
        return cached[1]

    try:
        raw = resolved.read_bytes()
    except (FileNotFoundError, OSError):
        _BRIDGE_CACHE.pop(key, None)
        return None

    try:
        parsed = decode_json(raw)
    except SerializationException:
        _BRIDGE_CACHE.pop(key, None)
        return None
    if not isinstance(parsed, dict):
        _BRIDGE_CACHE.pop(key, None)
        return None

    bridge_config = cast("dict[str, Any]", parsed)
    _BRIDGE_CACHE[key] = (mtime_ns, bridge_config)
    return bridge_config


def _cache_clear() -> None:
    """Drop the per-process bridge-config cache (test helper)."""
    _BRIDGE_CACHE.clear()


read_bridge_config.cache_clear = _cache_clear  # type: ignore[attr-defined]
