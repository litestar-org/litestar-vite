"""Unit tests for litestar_vite._cli_compat graceful CLI and Rich fallbacks."""

import builtins
import importlib
import sys
from types import ModuleType, SimpleNamespace
from typing import Any

import click
import pytest
from click.testing import CliRunner
from litestar.exceptions import MissingDependencyException

from litestar_vite import _cli_compat
from litestar_vite._cli_compat import (
    _FallbackConfirm,
    _FallbackGroup,
    _FallbackPanel,
    _FallbackPrompt,
    _FallbackSyntax,
    _FallbackTable,
    load_click_primitives,
    load_litestar_cli_primitives,
)
from litestar_vite.exceptions import MissingDependencyError


def test_load_click_primitives_prefers_rich_click() -> None:
    primitives = load_click_primitives()
    assert primitives.using_rich_click is True
    assert primitives.choice is click.Choice
    assert primitives.path is click.Path
    assert primitives.context is click.Context
    assert callable(primitives.group)
    assert callable(primitives.option)


def test_load_click_primitives_falls_back_to_click(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "rich_click", None)
    primitives = load_click_primitives()
    assert primitives.using_rich_click is False
    assert primitives.choice is click.Choice
    assert primitives.path is click.Path
    assert primitives.context is click.Context
    assert primitives.group is click.group
    assert primitives.option is click.option


def test_load_click_primitives_raises_when_click_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "rich_click", None)
    monkeypatch.setitem(sys.modules, "click", None)

    with pytest.raises(MissingDependencyError, match=r"litestar-vite\[cli\]") as exc_info:
        load_click_primitives()
    assert isinstance(exc_info.value.__cause__, ImportError)


def test_load_litestar_cli_primitives_prefers_public_exports(monkeypatch: pytest.MonkeyPatch) -> None:
    exc_cls = type("PublicCLIException", (Exception,), {})
    env_cls = type("PublicEnv", (), {})
    group_cls = type("PublicGroup", (), {})
    public_mod = ModuleType("litestar.cli")
    setattr(public_mod, "LitestarCLIException", exc_cls)
    setattr(public_mod, "LitestarEnv", env_cls)
    setattr(public_mod, "LitestarGroup", group_cls)

    monkeypatch.setattr(importlib, "import_module", lambda name: public_mod if name == "litestar.cli" else None)

    resolved = load_litestar_cli_primitives()
    assert resolved.cli_exception is exc_cls
    assert resolved.env is env_cls
    assert resolved.group is group_cls


def test_load_litestar_cli_primitives_falls_back_to_private_utils(monkeypatch: pytest.MonkeyPatch) -> None:
    exc_cls = type("PrivateCLIException", (Exception,), {})
    env_cls = type("PrivateEnv", (), {})
    group_cls = type("PrivateGroup", (), {})
    public_mod = ModuleType("litestar.cli")
    private_mod = ModuleType("litestar.cli._utils")
    setattr(private_mod, "LitestarCLIException", exc_cls)
    setattr(private_mod, "LitestarEnv", env_cls)
    setattr(private_mod, "LitestarGroup", group_cls)

    def _import(name: str) -> ModuleType:
        if name == "litestar.cli":
            return public_mod
        if name == "litestar.cli._utils":
            return private_mod
        raise ModuleNotFoundError(name=name)

    monkeypatch.setattr(importlib, "import_module", _import)

    resolved = load_litestar_cli_primitives()
    assert resolved.cli_exception is exc_cls
    assert resolved.env is env_cls
    assert resolved.group is group_cls


@pytest.mark.parametrize(
    ("error", "expected_package"),
    [
        (ModuleNotFoundError("No module named 'rich'", name="rich"), "rich"),
        (ModuleNotFoundError("No module named 'litestar.cli'", name="litestar.cli"), "click"),
        (MissingDependencyException(package="click", extra="cli"), "click"),
    ],
)
def test_load_litestar_cli_primitives_errors(
    monkeypatch: pytest.MonkeyPatch, error: ImportError, expected_package: str
) -> None:
    def _fail(name: str) -> Any:
        del name
        raise error

    monkeypatch.setattr(importlib, "import_module", _fail)

    with pytest.raises(MissingDependencyError, match=r"litestar-vite\[cli\]") as exc_info:
        load_litestar_cli_primitives()
    assert expected_package in str(exc_info.value)


def test_fallback_group_panel_and_syntax_render_plain_text() -> None:
    syntax = _FallbackSyntax('{"mode": "spa"}', "json", theme="ansi_dark", word_wrap=True)
    assert str(syntax) == '{"mode": "spa"}'

    group = _FallbackGroup("[bold]Python[/]", syntax)
    assert str(group) == 'Python\n{"mode": "spa"}'

    titled = _FallbackPanel(group, title="[cyan]Config snapshot[/]", border_style="dim")
    assert str(titled) == '--- Config snapshot ---\nPython\n{"mode": "spa"}\n---'

    untitled = _FallbackPanel("[green]plain[/]")
    assert str(untitled) == "plain"


@pytest.mark.parametrize(
    ("title", "show_header", "columns", "rows", "expected_lines"),
    [
        (
            "Issues",
            True,
            ("Severity", "Check"),
            (("[red]ERROR[/]", "Asset URL"), ("[yellow]WARNING[/]", "Hotfile")),
            ["Issues", "Severity  Check", "--------  ---------", "ERROR     Asset URL", "WARNING   Hotfile"],
        ),
        (None, False, ("A", "B"), (("1", "2"),), ["1  2"]),
        ("Empty", True, (), (), ["Empty"]),
        (None, True, (), (), [""]),
    ],
)
def test_fallback_table_formatting(
    title: str | None,
    show_header: bool,
    columns: tuple[str, ...],
    rows: tuple[tuple[str, ...], ...],
    expected_lines: list[str],
) -> None:
    table = _FallbackTable(title=title, show_header=show_header, header_style="bold magenta")
    for col in columns:
        table.add_column(col, style="dim")
    for row in rows:
        table.add_row(*row)

    assert str(table) == "\n".join(expected_lines)


def test_fallback_confirm_and_prompt_delegate_to_click() -> None:
    runner = CliRunner()

    @click.command()
    def _sample() -> None:
        confirmed = _FallbackConfirm.ask("[bold]Apply fixes?[/]", default=False)
        required = _FallbackConfirm.ask("Continue?")
        selected = _FallbackPrompt.ask("Template", choices=["react", "vue"], default="react")
        click.echo(f"{confirmed}|{required}|{selected}")

    result = runner.invoke(_sample, input="\ny\nvue\n")
    assert result.exit_code == 0, result.output
    assert "False|True|vue" in result.output


@pytest.mark.parametrize(
    ("responses", "default", "expected"),
    [(["y"], ..., True), (["invalid", "no"], ..., False), ([""], True, True), ([""], False, False)],
)
def test_fallback_confirm_without_click_uses_input(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    responses: list[str],
    default: Any,
    expected: bool,
) -> None:
    answers = iter(responses)
    monkeypatch.setattr(_cli_compat, "_load_optional_click", lambda: None)
    monkeypatch.setattr(builtins, "input", lambda _prompt: next(answers))

    result = _FallbackConfirm.ask("[bold]Proceed?[/]", default=default)
    assert result is expected
    if "invalid" in responses:
        assert "Please enter y or n." in capsys.readouterr().out


@pytest.mark.parametrize(
    ("responses", "choices", "case_sensitive", "default", "expected"),
    [
        (["vue"], ["react", "vue"], True, "react", "vue"),
        ([""], ["react", "vue"], True, "react", "react"),
        (["bad", "VUE"], ["react", "vue"], False, "react", "vue"),
        (["custom-value"], None, True, ..., "custom-value"),
    ],
)
def test_fallback_prompt_without_click_uses_input(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    responses: list[str],
    choices: list[str] | None,
    case_sensitive: bool,
    default: Any,
    expected: str,
) -> None:
    answers = iter(responses)
    monkeypatch.setattr(_cli_compat, "_load_optional_click", lambda: None)
    monkeypatch.setattr(builtins, "input", lambda _prompt: next(answers))

    result = _FallbackPrompt.ask("[cyan]Framework[/]", choices=choices, case_sensitive=case_sensitive, default=default)
    assert result == expected
    if "bad" in responses:
        assert "Please select one of: react, vue" in capsys.readouterr().out


def test_load_optional_click_returns_none_when_import_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(importlib, "import_module", lambda _name: (_ for _ in ()).throw(ModuleNotFoundError("click")))
    assert _cli_compat._load_optional_click() is None
    assert isinstance(SimpleNamespace(rich_installed=_cli_compat.RICH_INSTALLED).rich_installed, bool)


def test_cli_get_vite_plugin_missing_raises_cli_exception() -> None:
    from litestar import Litestar

    from litestar_vite.cli import LitestarCLIException, _get_vite_plugin
    from litestar_vite.config import ViteConfig
    from litestar_vite.plugin import VitePlugin

    bare_app = Litestar(route_handlers=[])
    with pytest.raises(LitestarCLIException, match="VitePlugin is not registered"):
        _get_vite_plugin(bare_app)

    plugin = VitePlugin(config=ViteConfig())
    registered_app = Litestar(route_handlers=[], plugins=[plugin])
    assert _get_vite_plugin(registered_app) is plugin
