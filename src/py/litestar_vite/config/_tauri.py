"""Configuration and validation for the opt-in Tauri frontend target."""

import contextlib
import ipaddress
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast
from urllib.parse import urlsplit

from litestar.exceptions import SerializationException
from litestar.serialization import decode_json, encode_json

from litestar_vite.config._runtime import ExternalDevServer  # pyright: ignore[reportPrivateUsage]
from litestar_vite.config._types import TypeGenConfig  # pyright: ignore[reportPrivateUsage]

if TYPE_CHECKING:
    from litestar_vite.config import ViteConfig

__all__ = ("TAURI_TARGET_ENV", "TauriConfig", "resolve_tauri_target")

TAURI_TARGET_ENV = "LITESTAR_VITE_TAURI"


@dataclass(frozen=True)
class TauriConfig:
    """Paths for a Tauri v2 SPA, relative to the Litestar project root."""

    conf_path: str | Path = "src-tauri/tauri.conf.json"
    """Path to the Tauri JSON configuration."""
    frontend_dist: str | Path = "native-dist"
    """Dedicated build output directory matching Tauri's `build.frontendDist`."""
    public_dir: str | Path | None = None
    """Optional dedicated directory of static files intended for the packaged app."""


def _project_path(root: Path, path: str | Path, setting: str, *, logical_root: Path | None = None) -> Path:
    path_obj = Path(path)
    if path_obj.is_absolute() and logical_root is not None and path_obj.is_relative_to(logical_root):
        path_obj = path_obj.relative_to(logical_root)
    candidate = root / path_obj
    normalized = Path(os.path.normpath(candidate))
    msg = f"{setting} must be inside the project root without symlinks"
    if not candidate.is_relative_to(root) or not normalized.is_relative_to(root) or normalized == root:
        raise ValueError(msg)
    try:
        local_parents = (parent for parent in candidate.parents if parent != root and parent.is_relative_to(root))
        if (
            normalized != candidate.resolve()
            or candidate.is_symlink()
            or any(parent.is_symlink() for parent in local_parents)
        ):
            raise ValueError(msg)
    except (OSError, RuntimeError):
        raise ValueError(msg) from None
    return normalized


def _overlaps(first: Path, second: Path) -> bool:
    return first.is_relative_to(second) or second.is_relative_to(first)


def resolve_tauri_target(config: "ViteConfig", *, serve: bool) -> str:
    """Validate project paths and Tauri settings before starting the Vite process."""
    tauri = config.tauri
    if tauri is None:
        msg = "Configure ViteConfig(tauri=TauriConfig(...)) before using --target tauri"
        raise ValueError(msg)
    external = config.runtime.external_dev_server
    if config.mode != "spa" or config.inertia or (isinstance(external, ExternalDevServer) and external.enabled):
        msg = "The Tauri target requires SPA mode with the Vite dev server"
        raise ValueError(msg)

    logical_root = config.root_dir
    root = logical_root.resolve()
    conf_path = _project_path(root, tauri.conf_path, "tauri.conf_path", logical_root=logical_root)
    out_dir = _project_path(root, tauri.frontend_dist, "tauri.frontend_dist", logical_root=logical_root)
    protected_paths = {
        (root / directory).resolve()
        for directory in (config.bundle_dir, config.resource_dir, config.static_dir, ".git", "node_modules")
    }
    if config.ssr_output_dir is not None:
        protected_paths.add((root / config.ssr_output_dir).resolve())
    if isinstance(config.types, TypeGenConfig):
        generated = config.types
        protected_paths.update(
            (root / path).resolve()
            for path in (
                generated.output,
                generated.openapi_path,
                generated.routes_path,
                generated.routes_ts_path,
                generated.asyncapi_path,
                generated.channels_ts_path,
                generated.schemas_ts_path,
                generated.page_props_path,
            )
            if path is not None
        )
    if out_dir in conf_path.parents or any(_overlaps(out_dir, directory) for directory in protected_paths):
        msg = "tauri.frontend_dist must be separate from project sources and the web output"
        raise ValueError(msg)
    if out_dir.exists() and not out_dir.is_dir():
        msg = "tauri.frontend_dist must be a directory"
        raise ValueError(msg)

    public_dir = None
    if tauri.public_dir is not None:
        public_dir = _project_path(root, tauri.public_dir, "tauri.public_dir", logical_root=logical_root)
        if (
            not public_dir.is_dir()
            or public_dir in conf_path.parents
            or any(_overlaps(public_dir, directory) for directory in (*protected_paths, out_dir))
        ):
            msg = "tauri.public_dir must be a dedicated directory separate from sources and build outputs"
            raise ValueError(msg)

    try:
        tauri_document: object = decode_json(conf_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, SerializationException):
        msg = "Unable to read Tauri configuration as JSON. Check tauri.conf_path"
        raise ValueError(msg) from None
    document = cast("dict[str, object]", tauri_document) if isinstance(tauri_document, dict) else {}
    raw_build = document.get("build")
    build = cast("dict[str, object]", raw_build) if isinstance(raw_build, dict) else {}
    frontend_dist = build.get("frontendDist")
    if (
        not isinstance(frontend_dist, str)
        or not frontend_dist
        or Path(frontend_dist).is_absolute()
        or _project_path(root, conf_path.parent / frontend_dist, "build.frontendDist") != out_dir
    ):
        msg = "build.frontendDist must be a relative path matching tauri.frontend_dist"
        raise ValueError(msg)

    dev_url: str | None = None
    if serve:
        dev_url = _validate_dev_url(build.get("devUrl"), config)

    return encode_json({
        "root": str(root),
        "outDir": str(out_dir),
        "protectedPaths": sorted(str(directory) for directory in protected_paths),
        "publicDir": str(public_dir) if public_dir is not None else None,
        "devUrl": dev_url,
    }).decode("utf-8")


def _validate_dev_url(value: object, config: "ViteConfig") -> str:
    msg = "Tauri build.devUrl must match the configured Vite scheme, host, and port"
    if not isinstance(value, str):
        raise ValueError(msg)  # noqa: TRY004 - all invalid Tauri config uses the same diagnostic
    try:
        url = urlsplit(value)
        port = url.port if url.port is not None else (443 if url.scheme == "https" else 80)
    except ValueError:
        raise ValueError(msg) from None
    hostname = url.hostname or ""
    is_unspecified = False
    with contextlib.suppress(ValueError):
        is_unspecified = ipaddress.ip_address(hostname).is_unspecified
    if (
        url.scheme != config.protocol
        or hostname != config.host.lower().strip("[]")
        or not hostname
        or is_unspecified
        or port != config.port
        or url.path not in {"", "/"}
        or any(c.isspace() for c in value)
        or any(c in value for c in "?#\\@")
    ):
        raise ValueError(msg)
    return value
