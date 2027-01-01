"""Litestar-Vite Configuration.

This module provides the configuration dataclasses for the Vite integration.
The configuration is split into logical groups:

- PathConfig: File system paths
- RuntimeConfig: Execution settings
- TypeGenConfig: Type generation settings
- ViteConfig: Root configuration combining all sub-configs

Example usage::

    # Minimal - SPA mode with defaults
    VitePlugin(config=ViteConfig())

    # Development mode
    VitePlugin(config=ViteConfig(dev_mode=True))

    # With type generation
    VitePlugin(config=ViteConfig(dev_mode=True, types=True))

    # Template mode for HTMX
    VitePlugin(config=ViteConfig(mode="template", dev_mode=True))
"""

from litestar_vite.config._constants import FSSPEC_INSTALLED, JINJA_INSTALLED, TRUE_VALUES
from litestar_vite.config._deploy import DeployConfig
from litestar_vite.config._inertia import InertiaConfig, InertiaSSRConfig, InertiaTypeGenConfig
from litestar_vite.config._paths import PathConfig
from litestar_vite.config._runtime import ExternalDevServer, RuntimeConfig, detect_runtime, detect_runtime_marker
from litestar_vite.config._spa import LoggingConfig, SPAConfig
from litestar_vite.config._tauri import TauriConfig
from litestar_vite.config._types import TypeGenConfig
from litestar_vite.config._vite import PaginationContainer, ViteConfig

__all__ = (
    "FSSPEC_INSTALLED",
    "JINJA_INSTALLED",
    "TRUE_VALUES",
    "DeployConfig",
    "ExternalDevServer",
    "InertiaConfig",
    "InertiaSSRConfig",
    "InertiaTypeGenConfig",
    "LoggingConfig",
    "PaginationContainer",
    "PathConfig",
    "RuntimeConfig",
    "SPAConfig",
    "TauriConfig",
    "TypeGenConfig",
    "ViteConfig",
    "detect_runtime",
    "detect_runtime_marker",
)
