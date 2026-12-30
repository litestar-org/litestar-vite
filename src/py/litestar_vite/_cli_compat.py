"""Graceful CLI and Rich selection helpers for optional ``rich-click``, ``click``, and ``rich``."""

import importlib
import sys
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from litestar.exceptions import MissingDependencyException

from litestar_vite._compat import strip_rich_markup

__all__ = (
    "RICH_INSTALLED",
    "ClickPrimitives",
    "Confirm",
    "Group",
    "LitestarCLIPrimitives",
    "Panel",
    "Prompt",
    "Syntax",
    "Table",
    "_FallbackConfirm",
    "_FallbackGroup",
    "_FallbackPanel",
    "_FallbackPrompt",
    "_FallbackSyntax",
    "_FallbackTable",
    "load_click_primitives",
    "load_litestar_cli_primitives",
)


class ClickPrimitives:
    """Resolved Click or Rich-Click decorators and parameter types."""

    __slots__ = ("choice", "context", "group", "option", "path", "using_rich_click")

    def __init__(
        self, *, choice: Any, context: Any, path: Any, group: Any, option: Any, using_rich_click: bool
    ) -> None:
        self.choice = choice
        self.context = context
        self.path = path
        self.group = group
        self.option = option
        self.using_rich_click = using_rich_click


class LitestarCLIPrimitives:
    """Resolved Litestar CLI exception, environment, and group classes."""

    __slots__ = ("cli_exception", "env", "group")

    def __init__(self, *, cli_exception: Any, env: Any, group: Any) -> None:
        self.cli_exception = cli_exception
        self.env = env
        self.group = group


def load_click_primitives() -> ClickPrimitives:
    """Resolve Click decorators and types, preferring ``rich_click`` over plain ``click``.

    Raises:
        MissingDependencyException: When neither ``rich_click`` nor ``click`` is installed.

    Returns:
        Resolved Click primitives along with whether ``rich_click`` was selected.
    """
    try:
        rich_click_module: Any = importlib.import_module("rich_click")
    except ImportError:
        pass
    else:
        return ClickPrimitives(
            choice=rich_click_module.Choice,
            context=rich_click_module.Context,
            path=rich_click_module.Path,
            group=rich_click_module.group,
            option=rich_click_module.option,
            using_rich_click=True,
        )

    try:
        click_module: Any = importlib.import_module("click")
    except ImportError as exc:
        raise MissingDependencyException(package="click", extra="cli") from exc

    return ClickPrimitives(
        choice=click_module.Choice,
        context=click_module.Context,
        path=click_module.Path,
        group=click_module.group,
        option=click_module.option,
        using_rich_click=False,
    )


def load_litestar_cli_primitives() -> LitestarCLIPrimitives:
    """Resolve Litestar CLI base classes, preferring public ``litestar.cli`` exports.

    Checks ``litestar.cli`` first for forward compatibility with public CLI re-exports,
    then falls back to ``litestar.cli._utils`` for Litestar 2.25+.

    Raises:
        MissingDependencyException: When Litestar CLI dependencies are unavailable.

    Returns:
        Resolved ``LitestarCLIException``, ``LitestarEnv``, and ``LitestarGroup`` classes.
    """
    last_error: ImportError | None = None
    for module_name in ("litestar.cli", "litestar.cli._utils"):
        try:
            cli_module = importlib.import_module(module_name)
        except ImportError as exc:
            last_error = exc
            continue

        exc_cls = getattr(cli_module, "LitestarCLIException", None)
        env_cls = getattr(cli_module, "LitestarEnv", None)
        group_cls = getattr(cli_module, "LitestarGroup", None)
        if exc_cls is not None and env_cls is not None and group_cls is not None:
            return LitestarCLIPrimitives(cli_exception=exc_cls, env=env_cls, group=group_cls)

    if isinstance(last_error, MissingDependencyException):
        raise last_error
    missing_name = getattr(last_error, "name", None) if last_error is not None else None
    package = (
        missing_name
        if isinstance(missing_name, str) and missing_name and not missing_name.startswith("litestar")
        else "click"
    )
    if last_error is not None:
        raise MissingDependencyException(package=package, extra="cli") from last_error
    raise MissingDependencyException(package=package, extra="cli")


def _load_optional_click() -> Any:
    """Import ``click`` on demand for plain-text prompt fallbacks without raising."""
    try:
        return importlib.import_module("click")
    except ImportError:
        return None


class _FallbackGroup:
    """Plain-text replacement for ``rich.console.Group``."""

    __slots__ = ("renderables",)

    def __init__(self, *renderables: Any, fit: bool = True) -> None:
        del fit
        self.renderables: tuple[Any, ...] = renderables

    def __str__(self) -> str:
        parts = [strip_rich_markup(item) if isinstance(item, str) else str(item) for item in self.renderables]
        return "\n".join(parts)


class _FallbackPanel:
    """Plain-text replacement for ``rich.panel.Panel``."""

    __slots__ = ("renderable", "title")

    def __init__(self, renderable: Any, *, title: str | None = None, **kwargs: Any) -> None:
        del kwargs
        self.renderable = renderable
        self.title = title

    def __str__(self) -> str:
        body = strip_rich_markup(self.renderable) if isinstance(self.renderable, str) else str(self.renderable)
        if not self.title:
            return body
        heading = strip_rich_markup(self.title)
        return f"--- {heading} ---\n{body}\n---"


class _FallbackSyntax:
    """Plain-text replacement for ``rich.syntax.Syntax``."""

    __slots__ = ("code", "lexer")

    def __init__(self, code: str, lexer: str = "text", **kwargs: Any) -> None:
        del kwargs
        self.code = code
        self.lexer = lexer

    def __str__(self) -> str:
        return self.code


class _FallbackTable:
    """Plain-text replacement for ``rich.table.Table``."""

    __slots__ = ("_columns", "_rows", "show_header", "title")

    def __init__(self, *, title: str | None = None, show_header: bool = True, **kwargs: Any) -> None:
        del kwargs
        self.title = title
        self.show_header = show_header
        self._columns: list[str] = []
        self._rows: list[tuple[str, ...]] = []

    def add_column(self, header: str = "", **kwargs: Any) -> None:
        """Register a table column header."""
        del kwargs
        self._columns.append(strip_rich_markup(str(header)))

    def add_row(self, *renderables: Any, **kwargs: Any) -> None:
        """Append a row of plain-text cells."""
        del kwargs
        self._rows.append(tuple(strip_rich_markup(str(cell)) for cell in renderables))

    def __str__(self) -> str:
        col_count = max([len(self._columns), *(len(row) for row in self._rows)], default=0)
        if col_count == 0:
            return strip_rich_markup(self.title) if self.title else ""

        headers = [*self._columns, *([""] * (col_count - len(self._columns)))]
        padded_rows = [(*row, *([""] * (col_count - len(row)))) for row in self._rows]
        show_headers = self.show_header and any(headers)
        grid = [headers, *padded_rows] if show_headers else padded_rows
        widths = [max((len(row[idx]) for row in grid), default=0) for idx in range(col_count)]

        lines: list[str] = []
        if self.title:
            lines.append(strip_rich_markup(self.title))
        if show_headers:
            lines.append("  ".join(headers[idx].ljust(widths[idx]) for idx in range(col_count)).rstrip())
            lines.append("  ".join("-" * widths[idx] for idx in range(col_count)).rstrip())
        lines.extend("  ".join(row[idx].ljust(widths[idx]) for idx in range(col_count)).rstrip() for row in padded_rows)
        return "\n".join(lines)


class _FallbackConfirm:
    """Plain-text replacement for ``rich.prompt.Confirm``."""

    __slots__ = ()

    @classmethod
    def ask(cls, prompt: Any = "", *, default: Any = ..., show_default: bool = True, **kwargs: Any) -> bool:
        """Prompt for a yes/no confirmation via Click when available, else ``input()``.

        Args:
            prompt: Prompt message displayed to the user.
            default: Optional default boolean answer when the user submits an empty line.
            show_default: Whether to display the default choice hint in the prompt.
            **kwargs: Extra Rich keyword arguments ignored in plain mode.

        Returns:
            ``True`` for an affirmative response, otherwise ``False``.
        """
        del kwargs
        prompt_text = strip_rich_markup(str(prompt))
        click_module = _load_optional_click()
        if click_module is not None:
            click_default = None if default is ... else bool(default)
            return bool(click_module.confirm(prompt_text, default=click_default, show_default=show_default))

        suffix = (" [Y/n]" if default else " [y/N]") if show_default and default is not ... else " [y/n]"

        while True:
            raw = input(f"{prompt_text}{suffix}: ").strip().lower()
            if not raw and default is not ...:
                return bool(default)
            if raw in {"y", "yes"}:
                return True
            if raw in {"n", "no"}:
                return False
            sys.stdout.write("Please enter y or n.\n")


class _FallbackPrompt:
    """Plain-text replacement for ``rich.prompt.Prompt``."""

    __slots__ = ()

    @classmethod
    def ask(
        cls,
        prompt: Any = "",
        *,
        choices: Sequence[str] | None = None,
        case_sensitive: bool = True,
        show_default: bool = True,
        show_choices: bool = True,
        default: Any = ...,
        **kwargs: Any,
    ) -> str:
        """Prompt for a string value via Click when available, else ``input()``.

        Args:
            prompt: Prompt message displayed to the user.
            choices: Optional sequence of accepted string values.
            case_sensitive: Whether choice validation is case-sensitive.
            show_default: Whether to display the default value in the prompt.
            show_choices: Whether to display available choices in the prompt.
            default: Optional default value returned when the user submits an empty line.
            **kwargs: Extra Rich keyword arguments ignored in plain mode.

        Returns:
            The selected string response.
        """
        del kwargs
        prompt_text = strip_rich_markup(str(prompt))
        click_module = _load_optional_click()
        if click_module is not None:
            prompt_kwargs: dict[str, Any] = {"show_default": show_default, "show_choices": show_choices}
            if choices is not None:
                prompt_kwargs["type"] = click_module.Choice(list(choices), case_sensitive=case_sensitive)
            if default is not ...:
                prompt_kwargs["default"] = default
            return str(click_module.prompt(prompt_text, **prompt_kwargs))

        choice_list = list(choices) if choices is not None else None
        suffix_parts: list[str] = []
        if show_choices and choice_list:
            suffix_parts.append(f"({'/'.join(choice_list)})")
        if show_default and default is not ...:
            suffix_parts.append(f"[{default}]")
        suffix = f" {' '.join(suffix_parts)}" if suffix_parts else ""

        while True:
            raw = input(f"{prompt_text}{suffix}: ").strip()
            if not raw and default is not ...:
                return str(default)
            if choice_list is None:
                return raw
            if case_sensitive:
                if raw in choice_list:
                    return raw
            else:
                matched = next((item for item in choice_list if item.lower() == raw.lower()), None)
                if matched is not None:
                    return matched
            sys.stdout.write(f"Please select one of: {', '.join(choice_list)}\n")


_rich_installed: bool
if TYPE_CHECKING:
    from rich.console import Group
    from rich.panel import Panel
    from rich.prompt import Confirm, Prompt
    from rich.syntax import Syntax
    from rich.table import Table

    _rich_installed = True
else:
    try:
        from rich.console import Group
        from rich.panel import Panel
        from rich.prompt import Confirm, Prompt
        from rich.syntax import Syntax
        from rich.table import Table
    except ImportError:
        _rich_installed = False
        Group = _FallbackGroup
        Panel = _FallbackPanel
        Confirm = _FallbackConfirm
        Prompt = _FallbackPrompt
        Syntax = _FallbackSyntax
        Table = _FallbackTable
    else:
        _rich_installed = True

RICH_INSTALLED: bool = _rich_installed
