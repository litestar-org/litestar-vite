"""Isolated subprocess tests for minimal runtime imports without litestar[cli]."""

import subprocess
import sys

import pytest

_BLOCKED_IMPORT_PREAMBLE = """
import sys

BLOCKED_PREFIXES = ("click", "rich", "rich_click", "litestar.cli")


class _BlockedFinder:
    def find_spec(self, fullname, path=None, target=None):
        if any(fullname == prefix or fullname.startswith(f"{prefix}.") for prefix in BLOCKED_PREFIXES):
            raise ModuleNotFoundError(f"Blocked optional CLI module: {fullname}", name=fullname)
        return None


sys.meta_path.insert(0, _BlockedFinder())
"""


def _run_isolated(script: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", f"{_BLOCKED_IMPORT_PREAMBLE}\n{script}"],
        capture_output=True,
        check=False,
        text=True,
        timeout=30,
    )


def test_bare_runtime_import_without_cli_dependencies() -> None:
    script = """
import litestar_vite
from litestar_vite import ViteConfig, VitePlugin, _compat

plugin = VitePlugin(ViteConfig())
assert plugin is not None
assert isinstance(_compat.console, _compat._FallbackConsole)

forbidden = ("click", "rich", "rich_click", "litestar.cli", "litestar_vite.cli", "litestar_vite.doctor")
loaded = [
    name
    for name in sys.modules
    if any(name == prefix or name.startswith(f"{prefix}.") for prefix in forbidden)
]
assert loaded == [], f"Unexpected optional modules loaded: {loaded}"
"""
    result = _run_isolated(script)
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"


@pytest.mark.parametrize("module_name", ["litestar_vite.cli", "litestar_vite.doctor"])
def test_optional_cli_modules_raise_missing_dependency(module_name: str) -> None:
    script = f"""
import importlib
from litestar.exceptions import MissingDependencyException

try:
    importlib.import_module({module_name!r})
except MissingDependencyException as exc:
    assert "litestar[cli]" in str(exc), f"Missing extra hint in message: {{exc}}"
    assert isinstance(exc.__cause__, ImportError), f"Expected chained ImportError, got {{exc.__cause__!r}}"
else:
    raise AssertionError("Expected MissingDependencyException")
"""
    result = _run_isolated(script)
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
