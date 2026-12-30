"""Hatchling build hook to build and bundle the Python static fallback page."""

import importlib
import os
import platform
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path
from typing import Any, cast

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

_SERVER_STARTING_REL = "src/py/litestar_vite/static/server-starting.html"
_SERVER_STARTING_WHEEL_TARGET = "litestar_vite/static/server-starting.html"
_STATIC_PAGE_SOURCE_PATHS = ("package.json", "src/js/src/server-starting", "src/js/src/shared/vite-compat.ts")


class NpmBuildHook(BuildHookInterface):
    """Build and force-include ``server-starting.html`` for standard distributions."""

    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        """Build ``server-starting.html`` on standard builds and register it for packaging.

        Editable installs (``uv sync``, ``pip install -e .``) and builds with
        ``LITESTAR_VITE_SKIP_JS_BUILD`` or ``LITESTAR_VITE_SKIP_NPM_BUILD`` set
        never invoke a JS runtime. Standard builds reuse an already-fresh
        ``server-starting.html`` (for example in an unpacked sdist or after
        ``make build``) and otherwise run ``build-static-pages``.

        Args:
            version: Hatchling build version (``"standard"`` or ``"editable"``).
            build_data: Mutable Hatchling build metadata dictionary.

        Raises:
            FileNotFoundError: When a standard JS build completes without
                producing ``src/py/litestar_vite/static/server-starting.html``.
        """
        root = Path(self.root)
        static_file = root / _SERVER_STARTING_REL
        skip_js_build = version == "editable" or bool(
            os.getenv("LITESTAR_VITE_SKIP_NPM_BUILD") or os.getenv("LITESTAR_VITE_SKIP_JS_BUILD")
        )

        if not skip_js_build and not _is_static_page_fresh(root, static_file):
            env = os.environ.copy()
            env.setdefault("NODE_OPTIONS", "--no-deprecation --disable-warning=ExperimentalWarning")

            executor = os.getenv("LITESTAR_VITE_BUILD_EXECUTOR") or os.getenv("LITESTAR_VITE_RUNTIME") or "npm"
            executor = executor.lower()
            if executor == "node":
                executor = "npm"

            executable = _resolve_executable(executor)
            node_modules = root / "node_modules"
            if not node_modules.exists():
                install_cmd = _install_command(executor, root, executable)
                subprocess.run(install_cmd, cwd=root, env=env, check=True)

            subprocess.run(_build_command(executor, executable), cwd=root, env=env, check=True)

            if not static_file.is_file():
                msg = f"Expected built static page not found: {static_file}"
                raise FileNotFoundError(msg)

        if static_file.is_file():
            target_path = _SERVER_STARTING_WHEEL_TARGET if self.target_name == "wheel" else _SERVER_STARTING_REL
            force_include = cast("dict[str, str]", build_data.setdefault("force_include", {}))
            force_include[_SERVER_STARTING_REL] = target_path


def _is_static_page_fresh(root: Path, static_file: Path) -> bool:
    """Return whether ``static_file`` exists and is at least as new as its sources.

    Args:
        root: Project root directory.
        static_file: Expected path to ``server-starting.html``.

    Returns:
        ``True`` when ``static_file`` exists and does not need rebuilding.
    """
    if not static_file.is_file():
        return False

    latest_source_mtime: float | None = None
    for rel_path in _STATIC_PAGE_SOURCE_PATHS:
        candidate = root / rel_path
        if candidate.is_file():
            mtime = candidate.stat().st_mtime
            latest_source_mtime = mtime if latest_source_mtime is None else max(latest_source_mtime, mtime)
        elif candidate.is_dir():
            for child in candidate.rglob("*"):
                if child.is_file():
                    mtime = child.stat().st_mtime
                    latest_source_mtime = mtime if latest_source_mtime is None else max(latest_source_mtime, mtime)

    if latest_source_mtime is None:
        return True
    return static_file.stat().st_mtime >= latest_source_mtime


def _resolve_executable(executor: str) -> str:
    """Resolve ``executor`` from the active Python environment before falling back to ``PATH``.

    Supports PEP 425 JS runtime wheels (``nodejs-wheel``, ``bun-wheel``, and ``deno``)
    installed alongside ``sys.executable``.

    Args:
        executor: Normalized JS package manager name (``npm``, ``bun``, ``deno``, ``pnpm``, ``yarn``).

    Returns:
        Absolute executable path when found in the active Python environment, otherwise ``executor``.
    """
    venv_bin_dir = Path(sys.executable).parent
    is_windows = platform.system() == "Windows"
    suffixes = (".exe", ".cmd", ".bat", "") if is_windows else ("",)
    for suffix in suffixes:
        candidate = venv_bin_dir / f"{executor}{suffix}"
        if candidate.is_file() and (is_windows or os.access(candidate, os.X_OK)):
            return str(candidate)

    if executor == "deno" and find_spec("deno") is not None:
        try:
            deno_mod = importlib.import_module("deno")
            find_deno_bin = getattr(deno_mod, "find_deno_bin", None)
            if callable(find_deno_bin):
                deno_bin = str(find_deno_bin())
                if Path(deno_bin).is_file():
                    return deno_bin
        except (ImportError, OSError, TypeError, ValueError, AttributeError):
            return executor

    return executor


def _install_command(executor: str, root: Path, executable: str | None = None) -> list[str]:
    """Return the package installation command for the selected JS executor.

    Args:
        executor: Normalized JS executor name.
        root: Project root directory.
        executable: Optional resolved binary path overriding ``executor``.

    Returns:
        Command argv list.
    """
    binary = executable or executor
    if executor == "bun":
        return [binary, "install"]
    if executor == "deno":
        return [binary, "install"]
    if executor == "pnpm":
        return [binary, "install", "--frozen-lockfile"]
    if executor == "yarn":
        return [binary, "install", "--frozen-lockfile"]

    if (root / "package-lock.json").exists():
        return [binary, "ci", "--no-fund", "--quiet"]
    return [binary, "install", "--no-fund", "--quiet"]


def _build_command(executor: str, executable: str | None = None) -> list[str]:
    """Return the static-page build command for the selected JS executor.

    Args:
        executor: Normalized JS executor name.
        executable: Optional resolved binary path overriding ``executor``.

    Returns:
        Command argv list targeting ``build-static-pages``.
    """
    binary = executable or executor
    if executor == "deno":
        return [binary, "task", "build-static-pages"]
    if executor == "pnpm":
        return [binary, "run", "build-static-pages"]
    if executor == "yarn":
        return [binary, "run", "build-static-pages"]
    if executor == "bun":
        return [binary, "run", "build-static-pages"]
    return [binary, "run", "build-static-pages", "--quiet"]
