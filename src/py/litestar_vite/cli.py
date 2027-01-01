"""Click CLI command group (`litestar assets`) for scaffolding, Vite dev/build, typegen, doctor, and deploy."""

import contextlib
import os
import subprocess
import sys
from pathlib import Path
from textwrap import dedent
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit, urlunsplit

from litestar_vite._cli_compat import Confirm, Panel, Prompt, load_click_primitives, load_litestar_cli_primitives
from litestar_vite._compat import console, get_plugin
from litestar_vite.codegen import (
    RouteNameCollisionError,
    encode_deterministic_json,
    generate_routes_json,
    generate_routes_ts,
    write_if_changed,
)
from litestar_vite.config import DeployConfig, ExternalDevServer, LoggingConfig, TypeGenConfig, ViteConfig
from litestar_vite.config._tauri import TAURI_TARGET_ENV, resolve_tauri_target
from litestar_vite.deploy import ViteDeployer, format_bytes
from litestar_vite.doctor import ViteDoctor
from litestar_vite.exceptions import ViteExecutionError
from litestar_vite.plugin import VitePlugin, set_environment
from litestar_vite.scaffolding import TemplateContext, generate_project, get_available_templates
from litestar_vite.scaffolding.templates import FrameworkType, get_template
from litestar_vite.utils import find_node_modules_dirs

if TYPE_CHECKING:
    from click import Choice, Context, Group, group, option
    from click import Path as ClickPath
    from litestar import Litestar

    from litestar_vite.scaffolding.templates import FrameworkTemplate

    class LitestarEnv:
        """Type-checking stub for Litestar's CLI environment across Litestar 2 and 3."""

        app: Litestar
        port: int | None

    class LitestarGroup(Group):
        """Type-checking stub for Litestar's CLI group across Litestar 2 and 3."""

    LitestarCLIException: type[Exception]
else:
    _click_primitives = load_click_primitives()
    Choice = _click_primitives.choice
    ClickPath = _click_primitives.path
    Context = _click_primitives.context
    group = _click_primitives.group
    option = _click_primitives.option

    _litestar_cli = load_litestar_cli_primitives()
    LitestarCLIException = _litestar_cli.cli_exception
    LitestarEnv = _litestar_cli.env
    LitestarGroup = _litestar_cli.group


FRAMEWORK_CHOICES = [t.value for t in FrameworkType]


def _get_vite_plugin(app: "Litestar") -> VitePlugin:
    """Return the registered ``VitePlugin`` or raise ``LitestarCLIException``."""
    plugin = get_plugin(app, VitePlugin)
    if plugin is None:
        msg = "VitePlugin is not registered on this Litestar application."
        raise LitestarCLIException(msg)
    return plugin


@contextlib.contextmanager
def _temporary_env_var(name: str, value: str | None) -> "Any":
    """Temporarily set or unset an environment variable."""
    previous = os.environ.get(name)
    if value is None:
        os.environ.pop(name, None)
    else:
        os.environ[name] = value
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = previous


def _format_command(command: "list[str] | None") -> str:
    """Join a command list for display.

    Returns:
        Space-joined command string or empty string.
    """
    return " ".join(command or [])


def _apply_cli_log_level(config: ViteConfig, *, verbose: bool = False, quiet: bool = False) -> None:
    """Apply CLI log level overrides to the config.

    Precedence: --quiet > --verbose > config/env

    Args:
        config: The ViteConfig to modify.
        verbose: If True, set log level to "verbose".
        quiet: If True, set log level to "quiet" (takes precedence over verbose).
    """
    if quiet:
        config.logging = LoggingConfig(
            level="quiet",
            show_paths_absolute=config.logging_config.show_paths_absolute,
            suppress_npm_output=config.logging_config.suppress_npm_output,
            suppress_vite_banner=config.logging_config.suppress_vite_banner,
            timestamps=config.logging_config.timestamps,
        )
        config.reset_executor()
    elif verbose:
        config.logging = LoggingConfig(
            level="verbose",
            show_paths_absolute=config.logging_config.show_paths_absolute,
            suppress_npm_output=config.logging_config.suppress_npm_output,
            suppress_vite_banner=config.logging_config.suppress_vite_banner,
            timestamps=config.logging_config.timestamps,
        )
        config.reset_executor()


def _print_recommended_config(template_name: str, resource_dir: str, bundle_dir: str, frontend_dir: str = ".") -> None:
    """Print recommended ViteConfig for the scaffolded template.

    Args:
        template_name: The name of the template that was scaffolded.
        resource_dir: The resource directory used.
        bundle_dir: The bundle directory used.
        frontend_dir: The subdirectory where the frontend is located.
    """
    spa_templates = {"react-router", "react-tanstack"}
    mode = "spa" if template_name in spa_templates else "template"

    extra_commands_templates: dict[str, str] = {
        "react-tanstack": '    types=TypeGenConfig(extra_commands=[["tsr", "generate"]]),'
    }

    root_path = "Path(__file__).parent"
    if frontend_dir and frontend_dir != ".":
        root_path = f'Path(__file__).parent / "{frontend_dir}"'

    types_line = extra_commands_templates.get(template_name, "    types=True,")
    imports = "from litestar_vite import ViteConfig, PathConfig"
    if template_name in extra_commands_templates:
        imports = "from litestar_vite import ViteConfig, PathConfig, TypeGenConfig"

    config_snippet = dedent(
        f"""\
        from pathlib import Path
        {imports}

        vite_config = ViteConfig(
            mode="{mode}",
            dev_mode=True,
        {types_line}
            paths=PathConfig(
                root={root_path},
                resource_dir="{resource_dir}",
                bundle_dir="{bundle_dir}",
            ),
        )
        """
    )

    console.print("\n[bold cyan]Recommended ViteConfig:[/]")
    console.print(Panel(config_snippet, title="app.py", border_style="dim"))
    console.print("[dim]Note: set dev_mode=False in production; set types=False to disable TypeScript generation.[/]")
    if template_name == "react-tanstack":
        console.print(
            "[dim]Note: install @tanstack/router-cli locally so node_modules/.bin/tsr is available for extra_commands.[/]"
        )


def _coerce_option_value(value: str) -> object:
    """Convert CLI key/value strings into basic Python types.

    Returns:
        Converted value (bool, int, float, or original string).
    """
    lowered = value.lower()
    if lowered in {"true", "false"}:
        return lowered == "true"
    if value.isdigit():
        return int(value)
    try:
        return float(value)
    except ValueError:
        return value


def _parse_storage_options(values: tuple[str, ...]) -> dict[str, object]:
    """Parse repeated --storage-option entries into a dictionary.

    Returns:
        Dictionary of parsed storage options.

    Raises:
        ValueError: If an option is not in key=value format.
    """
    options: dict[str, object] = {}
    for item in values:
        if "=" not in item:
            msg = f"Invalid storage option '{item}'. Expected key=value."
            raise ValueError(msg)
        key, raw = item.split("=", 1)
        options[key] = _coerce_option_value(raw)
    return options


def _redact_storage_url(url: str | None) -> str:
    """Mask embedded userinfo credentials in a storage URL before display.

    Args:
        url: Storage backend URL or remote path to sanitize.

    Returns:
        Storage URL with embedded credentials replaced by placeholders, or empty string when unset.
    """
    if not url:
        return ""
    try:
        parsed = urlsplit(url)
    except ValueError:
        if "://" not in url:
            return url
        scheme, rest = url.split("://", 1)
        end_indices = [idx for sep in ("/", "?", "#") if (idx := rest.find(sep)) != -1]
        split_at = min(end_indices) if end_indices else len(rest)
        authority, remainder = rest[:split_at], rest[split_at:]
        if "@" not in authority:
            return url
        userinfo, host_port = authority.rsplit("@", 1)
        mask = "***:***" if ":" in userinfo else "***"
        return f"{scheme}://{mask}@{host_port}{remainder}"

    if parsed.username is None and parsed.password is None:
        return url

    try:
        port = parsed.port
    except ValueError:
        host_port = parsed.netloc.rsplit("@", 1)[-1]
    else:
        host = parsed.hostname or ""
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        host_port = f"{host}:{port}" if port is not None else host

    redacted_userinfo = "***:***" if parsed.password is not None else "***"
    netloc = f"{redacted_userinfo}@{host_port}"
    return urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))


def _build_deploy_config(
    base_config: ViteConfig,
    storage: str | None,
    storage_options: dict[str, object],
    no_delete: bool,
    *,
    include_sourcemaps: bool = False,
) -> DeployConfig:
    """Resolve deploy configuration from CLI overrides.

    Args:
        base_config: Application Vite configuration.
        storage: Optional storage backend URL override.
        storage_options: Additional fsspec storage options from CLI flags.
        no_delete: When True, disable orphaned remote file deletion.
        include_sourcemaps: When True, enable uploading ``.map`` source map files.

    Returns:
        Resolved DeployConfig with CLI overrides applied.

    Raises:
        SystemExit: If deployment is not configured or storage backend is missing.
    """
    deploy_config = base_config.deploy_config
    if deploy_config is None:
        msg = "Deployment is not configured. Set ViteConfig.deploy to enable."
        raise SystemExit(msg)

    merged_options = {**deploy_config.storage_options, **storage_options}
    deploy_config = deploy_config.with_overrides(
        storage_backend=storage,
        storage_options=merged_options,
        delete_orphaned=False if no_delete else None,
        include_sourcemaps=True if include_sourcemaps else None,
    )

    if not deploy_config.storage_backend:
        msg = "Storage backend is required (e.g., gcs://bucket/assets)."
        raise SystemExit(msg)

    return deploy_config


def _prepare_and_build(config: ViteConfig, root_dir: Path, console: Any, app: "Litestar | None", verbose: bool) -> None:
    """Export metadata, run typegen, and execute the configured frontend build."""
    generated_assets = _generate_schema_and_routes(app, config, console) if app is not None else False

    if config.set_environment:
        set_environment(config=config, app=app)

    if not find_node_modules_dirs(root_dir):
        console.print("[dim]Installing frontend dependencies (node_modules missing)...[/]")
        config.executor.install(root_dir)

    if generated_assets and isinstance(config.types, TypeGenConfig):
        extra_commands_ok = _run_extra_commands(config, verbose)
        _invoke_typegen_cli(config, verbose)
        if not extra_commands_ok:
            raise SystemExit(1)

    os.environ.setdefault("VITE_BASE_URL", config.base_url or "/")

    env_manager = (
        _temporary_env_var("LITESTAR_VITE_SKIP_BUILD_TYPEGEN", "1")
        if generated_assets and isinstance(config.types, TypeGenConfig)
        else contextlib.nullcontext()
    )
    with env_manager:
        ext = config.runtime.external_dev_server
        if isinstance(ext, ExternalDevServer) and ext.enabled:
            build_cmd = ext.build_command or config.executor.build_command
            console.print(f"[dim]Running external build: {' '.join(build_cmd)}[/]")
            config.executor.execute(build_cmd, cwd=root_dir)
        else:
            config.executor.execute(config.build_command, cwd=root_dir)


def _run_vite_build(
    config: ViteConfig,
    root_dir: Path,
    console: Any,
    no_build: bool,
    app: "Litestar | None" = None,
    *,
    verbose: bool = False,
) -> None:
    """Run Vite build unless skipped.

    If app is provided, exports schema/routes before building.

    Raises:
        SystemExit: If the build fails.
    """
    if no_build:
        console.print("[dim]Skipping Vite build (--no-build).[/]")
        return

    console.rule("Starting [blue]Vite[/] build process", align="left")
    try:
        with _temporary_env_var(TAURI_TARGET_ENV, None):
            _prepare_and_build(config, root_dir, console, app, verbose)
        console.print("[bold green]✓ Build complete[/]")
    except ViteExecutionError as exc:
        msg = f"Build failed: {exc!s}"
        raise SystemExit(msg) from exc


def _export_and_report(app: "Litestar", config: ViteConfig, console: Any) -> bool:
    """Export integration assets and print a per-file updated/unchanged report.

    Shared by ``assets build`` and ``assets generate-types`` so both report identically;
    each caller decides how to escalate a failure.

    Args:
        app: The Litestar application.
        config: Resolved Vite configuration.
        console: Rich console used for reporting.

    Returns:
        ``True`` when assets were exported or confirmed unchanged, ``False`` when the
        export produced nothing (typically because OpenAPI is unavailable).

    Raises:
        OSError: Propagated from the export for the caller to translate.
        TypeError: Propagated from the export for the caller to translate.
        ValueError: Propagated from the export for the caller to translate.
    """
    from litestar_vite.codegen import export_integration_assets

    result = export_integration_assets(app, config)

    for file in result.exported_files:
        console.print(f"[green]✓ Exported {file}[/] [dim](updated)[/]")
    for file in result.unchanged_files:
        console.print(f"[dim]✓ {file} (unchanged)[/]")

    if not result.exported_files and not result.unchanged_files:
        console.print("[yellow]! No files exported (OpenAPI may not be available)[/]")
        return False
    return True


def _generate_schema_and_routes(app: "Litestar", config: ViteConfig, console: Any) -> bool:
    """Export OpenAPI schema, routes, and Inertia page props prior to running a build.

    Uses the shared `export_integration_assets` function to guarantee byte-identical
    output between CLI and Plugin.

    Skips generation when type generation is disabled.

    Returns:
        ``True`` when integration assets were exported or confirmed unchanged, otherwise ``False``.

    Raises:
        LitestarCLIException: If export fails.
    """
    if not isinstance(config.types, TypeGenConfig):
        return False

    console.print("[dim]Preparing OpenAPI schema and routes...[/]")

    try:
        return _export_and_report(app, config, console)
    except (OSError, TypeError, ValueError) as exc:
        msg = f"Failed to export type metadata: {exc}"
        raise LitestarCLIException(msg) from exc


@group(cls=LitestarGroup, name="assets")
def vite_group() -> None:
    """Manage Vite Tasks."""


def _select_framework_template(template: "str | None", no_prompt: bool) -> "tuple[str, Any]":
    """Select and validate the framework template.

    Args:
        template: User-provided template name or None.
        no_prompt: Whether to skip interactive prompts.

    Returns:
        Tuple of (template_name, framework_template).

    Notes:
        When ``no_prompt=True`` and no template is provided, defaults to the ``react`` template.
    """
    if template is None and not no_prompt:
        available = get_available_templates()
        console.print("\n[bold]Available framework templates:[/]")
        for i, tmpl in enumerate(available, 1):
            console.print(f"  {i}. [cyan]{tmpl.type.value}[/] - {tmpl.description}")

        name_choices = [t.type.value for t in available]
        number_choices = [str(i) for i in range(1, len(available) + 1)]

        template = Prompt.ask(
            prompt="\nSelect a framework template (name or number)",
            choices=[*name_choices, *number_choices],
            default="react",
        )
        if template.isdigit():
            template = name_choices[int(template) - 1]
    elif template is None:
        template = "react"

    framework = get_template(template)
    if framework is None:
        console.print(f"[red]Unknown template: {template}[/]")
        sys.exit(1)

    return template, framework


def _prompt_for_options(
    framework: "Any",
    enable_ssr: "bool | None",
    tailwind: bool,
    enable_types: "bool | None",
    generate_zod: bool,
    generate_client: "bool | None",
    no_prompt: bool,
) -> "tuple[bool, bool, bool, bool, bool]":
    """Prompt user for optional features if not specified.

    Args:
        framework: The framework template.
        enable_ssr: SSR flag or None.
        tailwind: TailwindCSS flag.
        enable_types: Type generation flag: ``True`` (opt in), ``False`` (opt out), or ``None`` (unset).
        generate_zod: Zod schema generation flag.
        generate_client: API client flag: ``True`` (opt in), ``False`` (opt out), or ``None`` (unset).
        no_prompt: Whether to skip prompts.

    Returns:
        Tuple of (enable_ssr, tailwind, enable_types, generate_zod, generate_client).
    """
    if enable_ssr is None:
        enable_ssr = (
            framework.has_ssr if no_prompt else Confirm.ask("Enable server-side rendering?", default=framework.has_ssr)
        )

    if not tailwind and not no_prompt:
        tailwind = Confirm.ask("Add TailwindCSS?", default=False)

    if enable_types is None:
        enable_types = True if no_prompt else Confirm.ask("Enable TypeScript type generation?", default=True)

    if enable_types:
        if not generate_zod and not no_prompt:
            generate_zod = Confirm.ask("Generate Zod schemas for validation?", default=False)

        if generate_client is None:
            generate_client = True if no_prompt else Confirm.ask("Generate API client?", default=True)
    else:
        generate_zod = False
        generate_client = False

    return enable_ssr or False, tailwind, enable_types, generate_zod, generate_client


def _find_scaffold_collisions(
    base: Path,
    resource_dir: str,
    bundle_dir: str,
    static_dir: str,
    *,
    framework: "FrameworkTemplate",
    use_tailwind: bool,
) -> list[Path]:
    """Return existing paths that would make scaffold output unsafe without overwrite."""
    from litestar_vite.scaffolding.generator import get_template_dir, resolve_framework_template_dir

    template_dir = get_template_dir()
    root_files: set[str] = set()

    def _add_root_files(directory: Path) -> None:
        if not directory.exists():
            return
        for template_file in directory.glob("**/*.j2"):
            relative = template_file.relative_to(directory)
            if relative.parts and relative.parts[0] in {"resources", "public"}:
                continue
            root_files.add(str(relative).removesuffix(".j2"))

    if framework.uses_vite:
        _add_root_files(template_dir / "base")
    _add_root_files(resolve_framework_template_dir(template_dir, framework.type.value))
    if use_tailwind:
        _add_root_files(template_dir / "addons" / "tailwindcss")

    candidates = {base / resource_dir, base / bundle_dir, base / static_dir, *(base / name for name in root_files)}
    return sorted(path for path in candidates if path.exists())


def _is_inertia_framework(framework: "FrameworkTemplate") -> bool:
    """Return whether a framework template should default to Inertia mode."""
    return framework.inertia_compatible and "inertia" in framework.type.value


@vite_group.command(name="doctor", help="Diagnose and fix Vite configuration issues.")
@option("--check", is_flag=True, help="Exit with non-zero status if errors are found (for CI).")
@option("--fix", is_flag=True, help="Auto-fix detected issues (with confirmation).")
@option("--no-prompt", is_flag=True, help="Apply fixes without confirmation.")
@option("--verbose", is_flag=True, help="Enable verbose output.")
@option("--show-config", is_flag=True, help="Print .litestar.json and extracted litestar({ ... }) config block.")
@option("--runtime-checks", is_flag=True, help="Run runtime-state checks (Vite reachable / hotfile presence).")
def vite_doctor(
    app: "Litestar", check: bool, fix: bool, no_prompt: bool, verbose: bool, show_config: bool, runtime_checks: bool
) -> None:
    """Diagnose and fix Vite configuration issues."""
    plugin = _get_vite_plugin(app)
    _apply_cli_log_level(plugin.config, verbose=verbose)
    doctor = ViteDoctor(plugin.config, verbose=verbose)

    success = doctor.run(fix=fix, no_prompt=no_prompt, show_config=show_config, runtime_checks=runtime_checks)

    if check and not success:
        sys.exit(1)


@vite_group.command(name="init", help="Initialize vite for your project.")
@option(
    "--template",
    type=Choice(FRAMEWORK_CHOICES, case_sensitive=False),
    help="Frontend framework template to use. Inertia variants available: react-inertia, vue-inertia, svelte-inertia.",
    default=None,
    required=False,
)
@option(
    "--root-path",
    type=ClickPath(dir_okay=True, file_okay=False, path_type=Path),
    help="The path for the initial the Vite application.  This is the equivalent to the top-level folder in a normal Vue or React application..",
    default=None,
    required=False,
)
@option(
    "--frontend-dir",
    type=str,
    help="Optional subdirectory under root to place the generated frontend (e.g., 'web').",
    default=".",
    required=False,
)
@option(
    "--bundle-path",
    type=ClickPath(dir_okay=True, file_okay=False, path_type=Path),
    help="The path for the built Vite assets.  This is the where the output of `npm run build` will write files.",
    default=None,
    required=False,
)
@option(
    "--resource-path",
    type=ClickPath(dir_okay=True, file_okay=False, path_type=Path),
    help="The path to your Javascript/Typescript source and associated assets.  If this were a standalone Vue or React app, this would point to your `src/` folder.",
    default=None,
    required=False,
)
@option(
    "--static-path",
    type=ClickPath(dir_okay=True, file_okay=False, path_type=Path),
    help="The optional path to your static (unprocessed) frontend assets. If this were a standalone Vite app, this would point to your `public/` folder.",
    default=None,
    required=False,
)
@option("--asset-url", type=str, help="Base url to serve assets from.", default=None, required=False)
@option("--vite-port", type=int, help="The port to run the vite server against.", default=None, required=False)
@option(
    "--enable-ssr",
    "enable_ssr",
    flag_value=True,
    default=None,
    required=False,
    show_default=False,
    help="Enable SSR support.",
)
@option(
    "--disable-ssr",
    "enable_ssr",
    flag_value=False,
    default=None,
    required=False,
    show_default=False,
    help="Disable SSR support.",
)
@option(
    "--tailwind", type=bool, help="Add TailwindCSS to the project.", required=False, show_default=False, is_flag=True
)
@option(
    "--enable-types",
    "enable_types",
    flag_value=True,
    default=None,
    required=False,
    show_default=False,
    help="Enable TypeScript type generation from routes.",
)
@option(
    "--no-enable-types",
    "enable_types",
    flag_value=False,
    default=None,
    required=False,
    show_default=False,
    help="Disable TypeScript type generation from routes.",
)
@option(
    "--generate-zod",
    type=bool,
    help="Generate Zod schemas for runtime validation.",
    required=False,
    show_default=False,
    is_flag=True,
)
@option(
    "--generate-client",
    "generate_client",
    flag_value=True,
    default=None,
    required=False,
    show_default=False,
    help="Generate API client from OpenAPI schema.",
)
@option(
    "--no-generate-client",
    "generate_client",
    flag_value=False,
    default=None,
    required=False,
    show_default=False,
    help="Disable API client generation from OpenAPI schema.",
)
@option("--overwrite", type=bool, help="Overwrite any files in place.", default=False, is_flag=True)
@option("--verbose", type=bool, help="Enable verbose output.", default=False, is_flag=True)
@option(
    "--no-prompt",
    help="Do not prompt for confirmation and use all defaults for initializing the project.",
    type=bool,
    default=False,
    required=False,
    show_default=True,
    is_flag=True,
)
@option(
    "--no-install",
    help="Do not execute the installation commands after generating templates.",
    type=bool,
    default=False,
    required=False,
    show_default=True,
    is_flag=True,
)
def vite_init(
    ctx: "Context",
    template: "str | None",
    vite_port: "int | None",
    enable_ssr: "bool | None",
    asset_url: "str | None",
    root_path: "Path | None",
    frontend_dir: str,
    bundle_path: "Path | None",
    resource_path: "Path | None",
    static_path: "Path | None",
    tailwind: "bool",
    enable_types: "bool | None",
    generate_zod: "bool",
    generate_client: "bool | None",
    overwrite: "bool",
    verbose: "bool",
    no_prompt: "bool",
    no_install: "bool",
) -> None:
    """Initialize a new Vite project with framework templates."""
    if callable(ctx.obj):
        ctx.obj = ctx.obj()
    env: LitestarEnv = ctx.obj
    plugin = _get_vite_plugin(env.app)
    config = plugin.config
    _apply_cli_log_level(config, verbose=verbose)

    console.rule("Initializing [blue]Vite[/]", align="left")

    root_path = Path(root_path or config.root_dir or Path.cwd())
    frontend_dir = frontend_dir or "."
    asset_url = asset_url or config.asset_url
    vite_port = vite_port or config.port
    litestar_port = env.port or 8000
    template, framework = _select_framework_template(template, no_prompt)
    console.print(f"\n[green]Using {framework.name} template[/]")
    resource_path_str = str(resource_path or framework.resource_dir or config.resource_dir)
    bundle_path_str = str(bundle_path or config.bundle_dir)
    static_path_str = str(static_path or config.static_dir)

    base = root_path / frontend_dir if frontend_dir != "." else root_path
    collisions = _find_scaffold_collisions(
        base, resource_path_str, bundle_path_str, static_path_str, framework=framework, use_tailwind=tailwind
    )
    if (
        collisions
        and not overwrite
        and (no_prompt or not Confirm.ask("Files were found in the paths specified. Continue and skip existing files?"))
    ):
        console.print("Skipping Vite initialization")
        sys.exit(2)

    enable_ssr, tailwind, enable_types, generate_zod, generate_client = _prompt_for_options(
        framework, enable_ssr, tailwind, enable_types, generate_zod, generate_client, no_prompt
    )

    project_name = root_path.name or "my-project"
    is_inertia = _is_inertia_framework(framework)
    context = TemplateContext(
        project_name=project_name,
        framework=framework,
        use_typescript=framework.uses_typescript,
        use_tailwind=tailwind,
        vite_port=vite_port,
        litestar_port=litestar_port,
        asset_url=asset_url,
        resource_dir=resource_path_str,
        bundle_dir=bundle_path_str,
        static_dir=static_path_str,
        base_dir=frontend_dir,
        enable_ssr=enable_ssr,
        enable_inertia=is_inertia,
        enable_types=enable_types,
        generate_zod=generate_zod,
        generate_client=generate_client,
    )

    console.print("\n[yellow]Generating project files...[/]")
    generated = generate_project(root_path, context, overwrite=overwrite)
    console.print(f"\n[green]Generated {len(generated)} files[/]")

    if not no_install:
        console.rule("Starting [blue]Vite[/] package installation", align="left")
        config.executor.install(root_path / frontend_dir)

    console.print("\n[bold green]Vite initialization complete![/]")

    _print_recommended_config(template, context.resource_dir, context.bundle_dir, frontend_dir)

    next_steps_cmd = _format_command(config.run_command)
    next_steps = f"\n[dim]Next steps:\n  cd {root_path}\n  {next_steps_cmd}"
    if frontend_dir and frontend_dir != ".":
        next_steps += f"\n  # Or run npm commands directly in: {root_path / frontend_dir}"
    console.print(f"{next_steps}[/]", soft_wrap=True)


@vite_group.command(name="install", help="Install frontend packages.")
@option("--verbose", type=bool, help="Enable verbose output.", default=False, is_flag=True)
@option("--quiet", type=bool, help="Suppress non-essential output.", default=False, is_flag=True)
def vite_install(app: "Litestar", verbose: "bool", quiet: "bool") -> None:
    """Install frontend packages."""
    plugin = _get_vite_plugin(app)

    _apply_cli_log_level(plugin.config, verbose=verbose, quiet=quiet)

    if not quiet:
        console.rule("Starting [blue]Vite[/] package installation", align="left")

    if plugin.config.executor:
        root_dir = Path(plugin.config.root_dir or Path.cwd())
        plugin.config.executor.install(root_dir)
    else:
        console.print("[red]Executor not configured.[/]")


@vite_group.command(name="update", help="Update frontend packages.")
@option(
    "--latest", type=bool, help="Update to latest versions (ignoring semver constraints).", default=False, is_flag=True
)
@option("--verbose", type=bool, help="Enable verbose output.", default=False, is_flag=True)
@option("--quiet", type=bool, help="Suppress non-essential output.", default=False, is_flag=True)
def vite_update(app: "Litestar", latest: "bool", verbose: "bool", quiet: "bool") -> None:
    """Update frontend packages.

    By default, updates packages within their semver constraints defined in package.json.
    Use --latest to update to the newest versions available.

    Raises:
        SystemExit: If the update fails.
    """
    plugin = _get_vite_plugin(app)

    _apply_cli_log_level(plugin.config, verbose=verbose, quiet=quiet)

    if not quiet:
        if latest:
            console.rule("Updating [blue]Vite[/] packages to latest versions", align="left")
        else:
            console.rule("Updating [blue]Vite[/] packages", align="left")

    if plugin.config.executor:
        root_dir = Path(plugin.config.root_dir or Path.cwd())
        try:
            plugin.config.executor.update(root_dir, latest=latest)
            console.print("[bold green]✓ Packages updated[/]")
        except ViteExecutionError as e:
            console.print(f"[red]Package update failed: {e!s}[/]")
            raise SystemExit(1) from None
    else:
        console.print("[red]Executor not configured.[/]")


@vite_group.command(name="build", help="Building frontend assets with Vite.")
@option("--verbose", type=bool, help="Enable verbose output.", default=False, is_flag=True)
@option("--quiet", type=bool, help="Suppress non-essential output.", default=False, is_flag=True)
@option("--target", type=Choice(["web", "tauri"]), default="web", help="Frontend build target.")
def vite_build(app: "Litestar", verbose: "bool", quiet: "bool", target: str = "web") -> None:
    """Run vite build.

    Raises:
        SystemExit: If the build fails.
    """
    plugin = _get_vite_plugin(app)

    _apply_cli_log_level(plugin.config, verbose=verbose, quiet=quiet)

    if not quiet:
        console.rule("Starting [blue]Vite[/] build process", align="left")
    try:
        root_dir = plugin.config.root_dir or Path.cwd()
        tauri_value = resolve_tauri_target(plugin.config, serve=False) if target == "tauri" else None
        with _temporary_env_var(TAURI_TARGET_ENV, tauri_value):
            _prepare_and_build(plugin.config, Path(root_dir), console, app, verbose)
        console.print("[bold green]✓ Assets built[/]")
    except (ValueError, ViteExecutionError) as e:
        console.print(f"[red]Vite build failed: {e!s}[/]")
        raise SystemExit(1) from None


@vite_group.command(name="deploy", help="Build and deploy Vite assets to remote storage via fsspec.")
@option("--storage", type=str, help="Override storage backend URL (e.g., gcs://bucket/assets).")
@option(
    "--storage-option",
    type=str,
    multiple=True,
    help="Storage option key=value forwarded to fsspec (repeat for multiple).",
)
@option("--no-build", is_flag=True, help="Deploy existing build without running Vite build.")
@option("--dry-run", is_flag=True, help="Preview upload/delete plan without making changes.")
@option("--no-delete", is_flag=True, help="Do not delete orphaned remote files.")
@option(
    "--verbose",
    is_flag=True,
    help="Enable verbose output. Install providers separately: gcsfs for gcs://, s3fs for s3://, adlfs for abfs://.",
)
@option("--include-sourcemaps", is_flag=True, help="Upload .map source map files alongside built assets.")
def vite_deploy(
    app: "Litestar",
    storage: "str | None",
    storage_option: "tuple[str, ...]",
    no_build: bool,
    dry_run: bool,
    no_delete: bool,
    verbose: bool,
    include_sourcemaps: bool = False,
) -> None:
    """Build and deploy assets to CDN-backed storage."""
    plugin = _get_vite_plugin(app)
    config = plugin.config
    _apply_cli_log_level(config, verbose=verbose)

    try:
        storage_options = _parse_storage_options(storage_option)
        deploy_config = _build_deploy_config(
            config, storage, storage_options, no_delete, include_sourcemaps=include_sourcemaps
        )
    except ValueError as exc:  # pragma: no cover - CLI validation path
        console.print(f"[red]{exc}[/]")
        sys.exit(1)
    except SystemExit as exc:
        console.print(f"[red]{exc}[/]")
        sys.exit(1)

    root_dir = Path(config.root_dir or Path.cwd())
    bundle_dir = config.bundle_dir

    try:
        _run_vite_build(config, root_dir, console, no_build, app=app, verbose=verbose)
    except (LitestarCLIException, SystemExit) as exc:
        console.print(f"[red]{exc}[/]")
        sys.exit(1)

    console.rule("Deploying [blue]Vite[/] assets", align="left")
    console.print(f"Storage: {_redact_storage_url(deploy_config.storage_backend)}")
    console.print(f"Delete orphaned: {deploy_config.delete_orphaned}")
    if dry_run:
        console.print("[dim]Dry-run enabled. No changes will be made.[/]")

    try:
        deployer = ViteDeployer(bundle_dir=bundle_dir, manifest_name=config.manifest_name, deploy_config=deploy_config)
    except ImportError as exc:  # pragma: no cover - backend import errors
        console.print(f"[red]Missing backend dependency: {exc}[/]")
        console.print("Install provider package, e.g., `pip install gcsfs` for gcs:// URLs.")
        sys.exit(1)
    except ValueError as exc:
        console.print(f"[red]{exc}[/]")
        sys.exit(1)

    def _on_progress(action: str, path: str) -> None:
        symbol = "+" if action == "upload" else "-"
        console.print(f"  {symbol} {path}")

    result = deployer.sync(dry_run=dry_run, on_progress=_on_progress)

    console.rule("[yellow]Deploy summary[/]", align="left")
    console.print(f"Uploaded: {len(result.uploaded)} files ({format_bytes(result.uploaded_bytes)})")
    console.print(f"Deleted:  {len(result.deleted)} files ({format_bytes(result.deleted_bytes)})")
    console.print(f"Remote:   {_redact_storage_url(deployer.remote_path)}")
    if result.dry_run:
        console.print("[dim]No changes applied (dry-run).[/]")
    else:
        console.print("[bold green]✓ Deploy complete[/]")


@vite_group.command(
    name="serve",
    help="Serve frontend assets. For meta-frameworks (mode='framework'; aliases: 'ssr'/'ssg'), runs production Node server. Otherwise runs Vite dev server.",
)
@option("--verbose", type=bool, help="Enable verbose output.", default=False, is_flag=True)
@option("--quiet", type=bool, help="Suppress non-essential output.", default=False, is_flag=True)
@option("--production", type=bool, help="Force production mode (run serve_command).", default=False, is_flag=True)
@option("--target", type=Choice(["web", "tauri"]), default="web", help="Frontend development target.")
def vite_serve(app: "Litestar", verbose: "bool", quiet: "bool", production: "bool", target: str = "web") -> None:
    """Run frontend server.

    In dev mode (default): Runs the dev server (npm run dev) for all frameworks.
    In production mode (--production or dev_mode=False): Runs the production
    server (npm run serve) for SSR frameworks.

    Use --production to force running the production server (serve_command).
    """
    plugin = _get_vite_plugin(app)

    _apply_cli_log_level(plugin.config, verbose=verbose, quiet=quiet)
    if target == "tauri":
        if production:
            console.print("[red]The Tauri serve target is for development.[/]")
            raise SystemExit(1)
        try:
            tauri_target = resolve_tauri_target(plugin.config, serve=True)
            if plugin.config.set_environment:
                set_environment(config=plugin.config, app=app)
            with _temporary_env_var(TAURI_TARGET_ENV, tauri_target):
                plugin.config.executor.execute(plugin.config.run_command, cwd=plugin.config.root_dir)
        except (ValueError, ViteExecutionError) as e:
            console.print(f"[red]Tauri frontend failed: {e!s}[/]")
            raise SystemExit(1) from None
        return

    if app.debug and not production and plugin.config.enabled is not False:
        plugin.config.enable_debug_auto_dev_mode()

    if plugin.config.set_environment:
        set_environment(config=plugin.config, app=app)

    use_production_server = production or not plugin.config.is_dev_mode

    if use_production_server:
        console.rule("Starting [blue]Vite[/] server", align="left")
        command_to_run = plugin.config.serve_command
        if command_to_run is None:
            console.print("[red]serve_command not configured. Add 'serve' script to package.json.[/]")
            return
    elif plugin.config.hot_reload:
        console.rule("Starting [blue]Vite[/] server with HMR", align="left")
        command_to_run = plugin.config.run_command
    else:
        console.rule("Starting [blue]Vite[/] watch and build process", align="left")
        command_to_run = plugin.config.build_watch_command

    if plugin.config.executor:
        try:
            root_dir = plugin.config.root_dir or Path.cwd()
            with _temporary_env_var(TAURI_TARGET_ENV, None):
                plugin.config.executor.execute(command_to_run, cwd=root_dir)
            console.print("[yellow]Vite process stopped.[/]")
        except ViteExecutionError as e:
            console.print(f"[red]Vite process failed: {e!s}[/]")
    else:
        console.print("[red]Executor not configured.[/]")


def _resolve_route_filters(
    only: "str | None", exclude: "str | None", config: ViteConfig
) -> "tuple[list[str] | None, list[str] | None]":
    """Resolve route include/exclude filters from CLI options and TypeGenConfig.

    Returns:
        Tuple of resolved (only, exclude) pattern lists or None.
    """
    if only is not None:
        only_list: list[str] | None = [p.strip() for p in only.split(",")] if only else None
    elif isinstance(config.types, TypeGenConfig) and config.types.only_routes:
        only_list = list(config.types.only_routes)
    else:
        only_list = None

    if exclude is not None:
        exclude_list: list[str] | None = [p.strip() for p in exclude.split(",")] if exclude else None
    elif isinstance(config.types, TypeGenConfig) and config.types.exclude_routes:
        exclude_list = list(config.types.exclude_routes)
    else:
        exclude_list = None

    return only_list, exclude_list


@vite_group.command(name="export-routes", help="Export route metadata for type-safe routing.")
@option(
    "--output",
    help="Output file path",
    type=ClickPath(dir_okay=False, path_type=Path),
    default=None,
    show_default=False,
)
@option("--only", help="Only include routes matching these patterns (comma-separated)", type=str, default=None)
@option("--except", "exclude", help="Exclude routes matching these patterns (comma-separated)", type=str, default=None)
@option("--include-components", help="Include Inertia component names", type=bool, default=True, is_flag=True)
@option(
    "--typescript",
    "--ts",
    "typescript",
    help="Generate typed routes.ts file (Ziggy-style) instead of JSON",
    type=bool,
    default=False,
    is_flag=True,
)
@option("--verbose", type=bool, help="Enable verbose output.", default=False, is_flag=True)
def export_routes(
    app: "Litestar",
    output: "Path | None",
    only: "str | None",
    exclude: "str | None",
    include_components: "bool",
    typescript: "bool",
    verbose: "bool",
) -> None:
    """Export route metadata for type-safe routing.

    Args:
        app: The Litestar application instance.
        output: The path to the output file. Uses TypeGenConfig if not provided.
        only: Comma-separated list of route patterns to include.
        exclude: Comma-separated list of route patterns to exclude.
        include_components: Include Inertia component names in output.
        typescript: Generate typed routes.ts file instead of JSON.
        verbose: Whether to enable verbose output.

    Raises:
        LitestarCLIException: If the output file cannot be written.
    """
    plugin = _get_vite_plugin(app)
    config = plugin.config
    _apply_cli_log_level(config, verbose=verbose)

    only_list, exclude_list = _resolve_route_filters(only, exclude, config)

    if typescript:
        if output is None:
            if isinstance(config.types, TypeGenConfig) and config.types.routes_ts_path:
                output = config.types.routes_ts_path
            else:
                output = Path("routes.ts")

        console.rule(f"[yellow]Exporting typed routes to {output}[/]", align="left")

        global_route = bool(isinstance(config.types, TypeGenConfig) and config.types.global_route)
        try:
            routes_ts_content = generate_routes_ts(app, only=only_list, exclude=exclude_list, global_route=global_route)
            changed = write_if_changed(output, routes_ts_content)
            status = "updated" if changed else "unchanged"
            console.print(f"[green]✓ Typed routes exported to {output}[/] [dim]({status})[/]")
        except RouteNameCollisionError as exc:
            raise LitestarCLIException(str(exc)) from exc
        except OSError as e:  # pragma: no cover
            msg = f"Failed to write routes to path {output}"
            raise LitestarCLIException(msg) from e
    else:
        if output is None:
            if isinstance(config.types, TypeGenConfig) and config.types.routes_path is not None:
                output = config.types.routes_path
            elif isinstance(config.types, TypeGenConfig):
                output = config.types.output / "routes.json"
            else:
                output = Path("routes.json")

        console.rule(f"[yellow]Exporting routes to {output}[/]", align="left")

        try:
            routes_data = generate_routes_json(
                app, only=only_list, exclude=exclude_list, include_components=include_components
            )
            content = encode_deterministic_json(routes_data)
            changed = write_if_changed(output, content)
            status = "updated" if changed else "unchanged"
            console.print(f"[green]✓ Routes exported to {output}[/] [dim]({status})[/]")
            console.print(f"[dim]  {len(routes_data.get('routes', {}))} routes exported[/]")
        except RouteNameCollisionError as exc:
            raise LitestarCLIException(str(exc)) from exc
        except OSError as e:  # pragma: no cover
            msg = f"Failed to write routes to path {output}"
            raise LitestarCLIException(msg) from e


_LOCAL_BINARY_PACKAGES: dict[str, str] = {
    "tsr": "@tanstack/router-cli",
    "litestar-vite-typegen": "litestar-vite-plugin",
}


def _format_local_install_hint(executor: "str | None", binary: str, *, package_name: "str | None" = None) -> str:
    """Format an executor-specific local dev-dependency install command.

    Args:
        executor: The JS runtime executor (node, bun, deno, yarn, pnpm).
        binary: The missing local binary name.
        package_name: Optional npm package name overriding the binary lookup.

    Returns:
        An install command string for the configured package manager.
    """
    package = package_name or _LOCAL_BINARY_PACKAGES.get(binary, binary)
    match executor:
        case "bun":
            return f"bun add -d {package}"
        case "deno":
            return f"deno add -d npm:{package}"
        case "yarn":
            return f"yarn add -D {package}"
        case "pnpm":
            return f"pnpm add -D {package}"
        case _:
            return f"npm install -D {package}"


def _find_local_binary_in_bin_dir(bin_dir: Path, binary: str) -> "Path | None":
    """Locate a platform executable for ``binary`` within a single ``.bin`` directory."""
    candidates = [bin_dir / binary]
    if os.name == "nt":
        candidates = [bin_dir / f"{binary}.cmd", bin_dir / f"{binary}.CMD", bin_dir / f"{binary}.exe", *candidates]

    for candidate in candidates:
        if candidate.exists():
            return candidate

    return None


def _get_local_binary_cmd(root_dir: Path, binary: str) -> "list[str] | None":
    """Resolve a locally installed project binary from ``node_modules/.bin``.

    Searches ``root_dir`` and workspace ancestor ``node_modules/.bin`` directories
    up to the nearest workspace or VCS root so workspace-hoisted binaries resolve.
    """
    for node_modules_dir in find_node_modules_dirs(root_dir):
        candidate = _find_local_binary_in_bin_dir(node_modules_dir / ".bin", binary)
        if candidate is not None:
            return [str(candidate)]

    return None


def _is_direct_js_cli(candidate: Path) -> bool:
    """Return True when ``candidate`` can be executed directly by a JS runtime."""
    try:
        resolved = candidate.resolve()
    except OSError:
        resolved = candidate

    if resolved.suffix.lower() in {".js", ".mjs", ".cjs"}:
        return True

    try:
        with candidate.open(encoding="utf-8", errors="ignore") as fp:
            first_line = fp.readline()
    except (OSError, UnicodeDecodeError):
        return False

    return first_line.startswith("#!") and any(runtime in first_line for runtime in ("node", "bun", "deno"))


def _get_local_js_cli_cmd(root_dir: Path, binary: str) -> "list[str] | None":
    """Resolve a local binary only when it points at a direct JS CLI file.

    Searches ``root_dir`` and workspace ancestor ``node_modules/.bin`` directories
    up to the nearest workspace or VCS root so workspace-hoisted binaries resolve.
    Stops at the first ``.bin`` directory containing ``binary`` so a non-JS shim
    in a child package never silently dispatches to a different parent binary.
    """
    for node_modules_dir in find_node_modules_dirs(root_dir):
        bin_dir = node_modules_dir / ".bin"
        for candidate in (
            bin_dir / binary,
            bin_dir / f"{binary}.js",
            bin_dir / f"{binary}.mjs",
            bin_dir / f"{binary}.cjs",
        ):
            if candidate.exists() and _is_direct_js_cli(candidate):
                return [str(candidate)]
        if _find_local_binary_in_bin_dir(bin_dir, binary) is not None:
            return None
    return None


def _resolve_js_cli(
    root_dir: Path, executor: "str | None", binary: str, *, package_name: "str | None" = None
) -> "list[str] | None":
    """Resolve a locally installed JS CLI command, honoring the configured executor.

    Resolves ``node_modules/.bin/<binary>`` across ``root_dir`` and hoisted
    workspace ancestors without falling back to unpinned package runners. When
    the resolved binary is a direct JS CLI and the executor is ``bun`` or
    ``deno``, the runtime is prepended explicitly so the shebang does not
    require ``node`` on PATH.

    Returns:
        A command list suitable for subprocess.run, or None if unavailable.
    """
    del package_name
    local = _get_local_binary_cmd(root_dir, binary)
    if local is None:
        return None

    match executor:
        case "bun":
            js_local = _get_local_js_cli_cmd(root_dir, binary)
            return ["bun", "run", *js_local] if js_local is not None else None
        case "deno":
            js_local = _get_local_js_cli_cmd(root_dir, binary)
            return ["deno", "run", "-A", *js_local] if js_local is not None else None
        case _:
            return local


def _run_extra_commands(config: ViteConfig, verbose: bool) -> bool:
    """Run additional code-generation commands configured in TypeGenConfig.

    These execute after metadata export but before the typegen CLI, giving
    Vite-plugin code generators (e.g., TanStack Router ``tsr generate``)
    a chance to produce their artifacts so that ``tsc --noEmit`` passes.

    Each command is specified as ``[binary, *args]`` and must resolve to a
    locally installed executable in ``node_modules/.bin/<binary>``.

    Failures are reported as warnings so that independent generators
    (e.g., hey-api typegen) still run even if one extra command fails.

    Args:
        config: The ViteConfig instance (with .types resolved).
        verbose: Whether to show verbose output.

    Returns:
        True if all commands succeeded, False if any failed.
    """
    types_config = config.types
    if not isinstance(types_config, TypeGenConfig) or not types_config.extra_commands:
        return True

    root_dir = config.root_dir or Path.cwd()
    executor = config.runtime.executor
    all_ok = True

    for cmd in types_config.extra_commands:
        cmd_list = list(cmd)
        if not cmd_list:
            continue
        binary = cmd_list[0]
        args = cmd_list[1:]

        resolved = _resolve_js_cli(root_dir, executor, binary)
        if resolved is None:
            local_bin_path = root_dir / "node_modules" / ".bin" / binary
            install_hint = _format_local_install_hint(executor, binary)
            console.print(
                f"[yellow]⚠ Local binary not found at {local_bin_path} — install with `{install_hint}` or run `litestar assets install`[/]",
                soft_wrap=True,
            )
            console.print("[dim]  (continuing with remaining type generation)[/]")
            all_ok = False
            continue

        full_cmd = [*resolved, *args]
        display = " ".join(full_cmd)

        if verbose:
            console.print(f"[dim]Running extra command: {display}[/]")
        try:
            result = subprocess.run(full_cmd, cwd=root_dir, check=False)
            if result.returncode != 0:
                console.print(f"[yellow]⚠ Extra command failed (exit {result.returncode}): {display}[/]")
                console.print("[dim]  (continuing with remaining type generation)[/]")
                all_ok = False
        except FileNotFoundError:
            console.print(f"[yellow]⚠ Command not found: {full_cmd[0]} — ensure it is installed[/]")
            console.print("[dim]  (continuing with remaining type generation)[/]")
            all_ok = False

    if all_ok:
        console.print(f"[green]✓ Ran {len(types_config.extra_commands)} extra command(s)[/]")
    return all_ok


def _invoke_typegen_cli(config: ViteConfig, verbose: bool) -> None:
    """Invoke the unified TypeScript type generation CLI.

    This is the single entry point for TypeScript type generation, used by
    `litestar assets generate-types`. It calls `litestar-vite-typegen` which
    handles both @hey-api/openapi-ts and page-props.ts generation.

    Args:
        config: The ViteConfig instance (with .types resolved).
        verbose: Whether to show verbose output.

    Raises:
        LitestarCLIException: If the local typegen binary is missing or fails.
    """
    root_dir = config.root_dir or Path.cwd()
    executor = config.runtime.executor

    pkg_cmd = _resolve_js_cli(root_dir, executor, "litestar-vite-typegen", package_name="litestar-vite-plugin")
    if pkg_cmd is None:
        local_bin_path = root_dir / "node_modules" / ".bin" / "litestar-vite-typegen"
        install_hint = _format_local_install_hint(
            executor, "litestar-vite-typegen", package_name="litestar-vite-plugin"
        )
        console.print(
            f"[yellow]! Local binary not found at {local_bin_path} — install with `{install_hint}` or run `litestar assets install`[/]",
            soft_wrap=True,
        )
        msg = (
            f"Missing local binary {local_bin_path}. Install it with `{install_hint}` or run `litestar assets install`."
        )
        raise LitestarCLIException(msg)

    cmd = [*pkg_cmd]

    if verbose:
        cmd.append("--verbose")

    try:
        result = subprocess.run(cmd, cwd=root_dir, check=False)
        if result.returncode != 0:
            msg = "TypeScript type generation failed"
            raise LitestarCLIException(msg)
    except FileNotFoundError:
        runtime_name = executor or "Node.js"
        console.print(
            f"[yellow]! litestar-vite-typegen not found - ensure {runtime_name} and litestar-vite-plugin are installed[/]"
        )
        msg = f"Package executor not found - ensure {runtime_name} is installed"
        raise LitestarCLIException(msg) from None


@vite_group.command(name="generate-types", help="Generate TypeScript types from OpenAPI schema and routes.")
@option("--verbose", type=bool, help="Enable verbose output.", default=False, is_flag=True)
def generate_types(app: "Litestar", verbose: "bool") -> None:
    """Generate TypeScript types from OpenAPI schema and routes.

    Uses the unified TypeScript CLI (litestar-vite-typegen) to ensure
    identical output between CLI, dev server, and build commands.

    This command:
    1. Exports OpenAPI schema, routes, and page props metadata
    2. Invokes the unified TypeScript CLI which handles:
       - @hey-api/openapi-ts for API types
       - page-props.ts for Inertia page props (if enabled)

    Args:
        app: The Litestar application instance.
        verbose: Whether to enable verbose output.

    Raises:
        SystemExit: If type generation fails or no files are exported.
    """
    from litestar_vite.plugin._utils import write_runtime_config_file

    plugin = _get_vite_plugin(app)
    config = plugin.config
    _apply_cli_log_level(config, verbose=verbose)

    if not isinstance(config.types, TypeGenConfig):
        console.print("[yellow]Type generation is not enabled in ViteConfig[/]")
        console.print("[dim]Set types=True or types=TypeGenConfig() in ViteConfig[/]")
        return

    console.rule("Generating [blue]TypeScript[/] types", align="left")

    try:
        exported = _export_and_report(app, config, console)
    except (OSError, TypeError, ValueError) as exc:
        console.print(f"[red]✗ Failed to export type metadata: {exc}[/]")
        raise SystemExit(1) from exc
    if not exported:
        raise SystemExit(1)

    config_path, config_changed = write_runtime_config_file(config, return_status=True)
    config_display = Path(config_path)
    with contextlib.suppress(ValueError):
        config_display = config_display.relative_to(Path.cwd())
    if config_changed:
        console.print(f"[green]✓ Exported {config_display}[/] [dim](updated)[/]")
    else:
        console.print(f"[dim]✓ {config_display} (unchanged)[/]")

    extra_commands_ok = _run_extra_commands(config, verbose)

    _invoke_typegen_cli(config, verbose)
    if not extra_commands_ok:
        raise SystemExit(1)


@vite_group.command(name="status", help="Check the status of the Vite integration.")
def vite_status(app: "Litestar") -> None:
    """Check the status of the Vite integration."""
    import urllib.error
    import urllib.request

    plugin = _get_vite_plugin(app)
    config = plugin.config

    console.rule("[blue]Vite[/] Integration Status", align="left")
    console.print(f"Dev Mode: {config.dev_mode}")
    console.print(f"Hot Reload: {config.hot_reload}")
    console.print(f"Assets URL: {config.asset_url}")
    console.print(f"Base URL: {config.base_url}")

    manifest_candidates = config.candidate_manifest_paths()
    found_manifest = next((path for path in manifest_candidates if path.exists()), None)
    if found_manifest is not None:
        console.print(f"[green]✓ Manifest found at {found_manifest}[/]")
    else:
        manifest_locations = " or ".join(str(path) for path in manifest_candidates)
        console.print(f"[red]✗ Manifest not found at {manifest_locations}[/]")

    if config.dev_mode:
        url = f"{config.protocol}://{config.host}:{config.port}"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(url, timeout=0.5) as resp:
                status_code = getattr(resp, "status", 200)
                if status_code == 200:
                    console.print(f"[green]✓ Vite server running at {url}[/]")
                else:
                    console.print(f"[yellow]! Vite server reachable at {url} but returned {status_code}[/]")
        except urllib.error.HTTPError as e:
            console.print(f"[yellow]! Vite server reachable at {url} but returned {e.code}[/]")
        except (OSError, urllib.error.URLError) as e:
            console.print(f"[red]✗ Vite server not reachable at {url}: {e!s}[/]")
