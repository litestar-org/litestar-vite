"""Isolated subprocess tests for minimal runtime imports and graceful CLI/Rich selection."""

import subprocess
import sys

import pytest

_ALL_CLI_PREFIXES: tuple[str, ...] = ("click", "rich", "rich_click", "litestar.cli")


def _build_blocker_preamble(blocked_prefixes: tuple[str, ...], *, raise_in_find_spec: bool = False) -> str:
    if not blocked_prefixes:
        return "import sys\n"
    if raise_in_find_spec:
        return f"""
import sys

BLOCKED_PREFIXES = {blocked_prefixes!r}


class _BlockedFinder:
    def find_spec(self, fullname, path=None, target=None):
        if any(fullname == prefix or fullname.startswith(f"{{prefix}}.") for prefix in BLOCKED_PREFIXES):
            raise ModuleNotFoundError(f"Blocked optional CLI module: {{fullname}}", name=fullname)
        return None


sys.meta_path.insert(0, _BlockedFinder())
"""
    return f"""
import sys

BLOCKED_PREFIXES = {blocked_prefixes!r}


class _FilteringFinder:
    def __init__(self, wrapped):
        self._wrapped = wrapped

    def find_spec(self, fullname, path=None, target=None):
        if any(fullname == prefix or fullname.startswith(f"{{prefix}}.") for prefix in BLOCKED_PREFIXES):
            return None
        return self._wrapped.find_spec(fullname, path, target)

    def __getattr__(self, name):
        return getattr(self._wrapped, name)


sys.meta_path[:] = [_FilteringFinder(finder) for finder in sys.meta_path]
for name in list(sys.modules):
    if any(name == prefix or name.startswith(f"{{prefix}}.") for prefix in BLOCKED_PREFIXES):
        del sys.modules[name]
"""


def _run_isolated(
    script: str, *, blocked_prefixes: tuple[str, ...] = _ALL_CLI_PREFIXES, raise_in_find_spec: bool = False
) -> subprocess.CompletedProcess[str]:
    preamble = _build_blocker_preamble(blocked_prefixes, raise_in_find_spec=raise_in_find_spec)
    return subprocess.run(
        [sys.executable, "-c", f"{preamble}\n{script}"], capture_output=True, check=False, text=True, timeout=30
    )


@pytest.mark.parametrize("raise_in_find_spec", [False, True])
def test_bare_runtime_import_without_cli_dependencies(raise_in_find_spec: bool) -> None:
    script = """
import litestar_vite
from litestar import Litestar
from litestar_vite import ViteConfig, VitePlugin, _compat

plugin = VitePlugin(ViteConfig())
app = Litestar(plugins=[plugin])
assert app is not None
assert isinstance(_compat.console, _compat._FallbackConsole)

forbidden = (
    "click",
    "rich",
    "rich_click",
    "litestar.cli",
    "litestar_vite._cli_compat",
    "litestar_vite.cli",
    "litestar_vite.doctor",
)
loaded = [
    name
    for name in sys.modules
    if any(name == prefix or name.startswith(f"{prefix}.") for prefix in forbidden)
]
assert loaded == [], f"Unexpected optional modules loaded: {loaded}"
"""
    result = _run_isolated(script, raise_in_find_spec=raise_in_find_spec)
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"


def test_runtime_import_defers_optional_cli_modules_even_when_installed() -> None:
    script = """
import litestar_vite
from litestar import Litestar
from litestar_vite import ViteConfig, VitePlugin, _compat

plugin = VitePlugin(ViteConfig())
app = Litestar(plugins=[plugin])
assert app is not None
assert isinstance(_compat.console, _compat._LazyConsole)

forbidden = (
    "click",
    "rich",
    "rich_click",
    "litestar.cli",
    "litestar_vite._cli_compat",
    "litestar_vite.cli",
    "litestar_vite.doctor",
)
loaded = [
    name
    for name in sys.modules
    if any(name == prefix or name.startswith(f"{prefix}.") for prefix in forbidden)
]
assert loaded == [], f"Unexpected eager optional imports: {loaded}"
"""
    result = _run_isolated(script, blocked_prefixes=())
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"


def test_doctor_runs_without_rich_or_click() -> None:
    script = """
from pathlib import Path
import tempfile

from litestar_vite import PathConfig, ViteConfig, _cli_compat, _compat
from litestar_vite.doctor import ViteDoctor

assert _cli_compat.RICH_INSTALLED is False
assert _cli_compat.Panel is _cli_compat._FallbackPanel
assert _cli_compat.Table is _cli_compat._FallbackTable
assert isinstance(_compat.console, _compat._FallbackConsole)

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    (root / "vite.config.ts").write_text("export default { plugins: [litestar({ assetUrl: '/wrong/' })] }")
    doctor = ViteDoctor(ViteConfig(paths=PathConfig(root=root)))
    healthy = doctor.run(show_config=True)
    assert healthy is False
    assert any(issue.check == "Asset URL Mismatch" for issue in doctor.issues)
"""
    result = _run_isolated(script)
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    assert "Config snapshot" in result.stdout
    assert "Asset URL Mismatch" in result.stdout
    assert "[bold" not in result.stdout
    assert "[red]" not in result.stdout


def test_cli_module_raises_missing_dependency_without_click() -> None:
    script = """
import importlib
from litestar_vite.exceptions import MissingDependencyError

try:
    importlib.import_module("litestar_vite.cli")
except MissingDependencyError as exc:
    assert "litestar-vite[cli]" in str(exc), f"Missing extra hint in message: {exc}"
    assert isinstance(exc.__cause__, ImportError), f"Expected chained ImportError, got {exc.__cause__!r}"
else:
    raise AssertionError("Expected MissingDependencyError")
"""
    result = _run_isolated(script)
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"


def test_cli_falls_back_to_plain_click_without_rich_click() -> None:
    script = """
from click.testing import CliRunner

from litestar_vite import _cli_compat, cli

assert "rich_click" not in sys.modules
assert _cli_compat.load_click_primitives().using_rich_click is False
assert {"init", "build", "serve", "doctor", "status"}.issubset(cli.vite_group.commands)

result = CliRunner().invoke(cli.vite_group, ["--help"])
assert result.exit_code == 0, result.output
assert "Manage Vite Tasks." in result.output
"""
    result = _run_isolated(script, blocked_prefixes=("rich_click",))
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"


def test_cli_runs_without_rich_using_public_litestar_cli_exports() -> None:
    script = """
from types import ModuleType
import click
from click.testing import CliRunner

public_cli = ModuleType("litestar.cli")


class _StubCLIException(click.ClickException):
    pass


class _StubEnv:
    pass


class _StubGroup(click.Group):
    pass


public_cli.LitestarCLIException = _StubCLIException
public_cli.LitestarEnv = _StubEnv
public_cli.LitestarGroup = _StubGroup
sys.modules["litestar.cli"] = public_cli

from litestar_vite import _cli_compat, _compat, cli

assert "rich" not in sys.modules
assert "rich_click" not in sys.modules
assert _cli_compat.RICH_INSTALLED is False
assert isinstance(_compat.console, _compat._FallbackConsole)
assert cli.LitestarGroup is _StubGroup
assert cli.Panel is _cli_compat._FallbackPanel
assert cli.Confirm is _cli_compat._FallbackConfirm
assert cli.Prompt is _cli_compat._FallbackPrompt

cli._print_recommended_config("react", "src", "public")
result = CliRunner().invoke(cli.vite_group, ["--help"])
assert result.exit_code == 0, result.output
assert "Manage Vite Tasks." in result.output
"""
    result = _run_isolated(script, blocked_prefixes=("rich", "rich_click", "litestar.cli"))
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    assert "--- app.py ---" in result.stdout
    assert "[bold cyan]" not in result.stdout
