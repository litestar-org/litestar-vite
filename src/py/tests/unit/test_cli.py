import inspect
import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock, patch

import pytest
from litestar import Litestar
from litestar.cli._utils import LitestarCLIException, LitestarEnv

from litestar_vite.cli import (
    _apply_cli_log_level,
    _build_deploy_config,
    _coerce_option_value,
    _find_scaffold_collisions,
    _format_command,
    _format_local_install_hint,
    _generate_schema_and_routes,
    _get_local_binary_cmd,
    _get_local_js_cli_cmd,
    _invoke_typegen_cli,
    _parse_storage_options,
    _prepare_and_build,
    _print_recommended_config,
    _prompt_for_options,
    _redact_storage_url,
    _resolve_js_cli,
    _run_extra_commands,
    _run_vite_build,
    _select_framework_template,
    export_routes,
    generate_types,
    vite_build,
    vite_deploy,
    vite_doctor,
    vite_init,
    vite_install,
    vite_serve,
    vite_status,
    vite_update,
)
from litestar_vite.config import (
    DeployConfig,
    ExternalDevServer,
    InertiaConfig,
    PathConfig,
    RuntimeConfig,
    TauriConfig,
    TypeGenConfig,
    ViteConfig,
)
from litestar_vite.config._tauri import resolve_tauri_target
from litestar_vite.exceptions import ViteExecutionError
from litestar_vite.executor import JSExecutor
from litestar_vite.plugin import VitePlugin
from litestar_vite.scaffolding.templates import FrameworkTemplate, FrameworkType


class FakeExecutor(JSExecutor):
    bin_name = "npm"

    def __init__(self, *, fail_update: bool = False, fail_execute: bool = False) -> None:
        super().__init__()
        self.installs: list[Path] = []
        self.updates: list[tuple[Path, bool]] = []
        self.executes: list[tuple[list[str], Path]] = []
        self.fail_update = fail_update
        self.fail_execute = fail_execute

    @property
    def build_command(self) -> list[str]:
        return ["npm", "run", "build"]

    def install(self, cwd: Path) -> None:
        self.installs.append(cwd)

    def update(self, cwd: Path, *, latest: bool = False) -> None:
        if self.fail_update:
            raise ViteExecutionError(["npm", "update"], 1, "boom")
        self.updates.append((cwd, latest))

    def run(self, args: list[str], cwd: Path) -> subprocess.Popen[Any]:
        self.executes.append((args, cwd))
        return cast("subprocess.Popen[Any]", Mock())

    def execute(self, args: list[str], cwd: Path) -> None:
        if self.fail_execute:
            raise ViteExecutionError(args, 1, "boom")
        self.executes.append((args, cwd))


class EnvCapturingExecutor(FakeExecutor):
    def __init__(self, env_var: str = "LITESTAR_VITE_SKIP_BUILD_TYPEGEN") -> None:
        super().__init__()
        self._env_var = env_var
        self.captured_values: list[str | None] = []

    def execute(self, args: list[str], cwd: Path) -> None:
        self.captured_values.append(os.environ.get(self._env_var))
        super().execute(args, cwd)


class FakeDeployer:
    def __init__(self, bundle_dir: Path, manifest_name: str, deploy_config: DeployConfig) -> None:
        self.bundle_dir = bundle_dir
        self.manifest_name = manifest_name
        self.deploy_config = deploy_config
        self.remote_path = "s3://bucket/assets"

    def sync(self, *, dry_run: bool, on_progress: Mock | None = None) -> Mock:
        if on_progress:
            on_progress("upload", "app.js")
            on_progress("delete", "old.js")
        return Mock(uploaded=["app.js"], deleted=["old.js"], uploaded_bytes=123, deleted_bytes=45, dry_run=dry_run)


def _make_app(tmp_path: Path, *, dev_mode: bool = True, types: bool = True) -> Litestar:
    (tmp_path / "src").mkdir(parents=True, exist_ok=True)
    (tmp_path / "public").mkdir(parents=True, exist_ok=True)

    types_config: TypeGenConfig | None = None
    if types:
        types_config = TypeGenConfig(output=Path("src/generated"))

    config = ViteConfig(
        mode="spa",
        dev_mode=dev_mode,
        paths=PathConfig(root=tmp_path, resource_dir="src", bundle_dir="public", static_dir="public"),
        runtime=RuntimeConfig(dev_mode=dev_mode, proxy_mode="vite", set_environment=True),
        types=types_config,
    )
    plugin = VitePlugin(config=config)
    return Litestar(route_handlers=[], plugins=[plugin])


def _unwrap_command(command: object) -> Callable[..., Any]:
    callback = getattr(command, "callback")
    return cast("Callable[..., Any]", inspect.unwrap(callback))


def test_cli_helpers_format_and_parse() -> None:
    assert _format_command(["npm", "run", "dev"]) == "npm run dev"
    assert _format_command(None) == ""

    assert _coerce_option_value("true") is True
    assert _coerce_option_value("false") is False
    assert _coerce_option_value("42") == 42
    assert _coerce_option_value("3.14") == 3.14
    assert _coerce_option_value("hello") == "hello"

    parsed = _parse_storage_options(("flag=true", "count=2", "ratio=1.5", "name=test"))
    assert parsed == {"flag": True, "count": 2, "ratio": 1.5, "name": "test"}


def test_cli_storage_option_invalid() -> None:
    with pytest.raises(ValueError, match="Invalid storage option"):
        _parse_storage_options(("bad",))


def test_cli_apply_log_level_updates_executor() -> None:
    config = ViteConfig()
    config._executor_instance = FakeExecutor()

    _apply_cli_log_level(config, verbose=True)
    assert config.logging_config.level == "verbose"
    assert cast("Any", config)._executor_instance is None

    config._executor_instance = FakeExecutor()
    _apply_cli_log_level(config, quiet=True)
    assert cast("Any", config).logging_config.level == "quiet"
    assert cast("Any", config)._executor_instance is None


def test_cli_print_recommended_config(capsys: pytest.CaptureFixture[str]) -> None:
    _print_recommended_config("react", "src", "public")
    output = capsys.readouterr().out
    assert "Recommended ViteConfig" in output
    assert "resource_dir" in output


def test_cli_select_template_with_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    template = FrameworkTemplate(
        name="React", type=FrameworkType.REACT, description="React template", resource_dir="src"
    )
    monkeypatch.setattr("litestar_vite.cli.get_available_templates", lambda: [template])
    monkeypatch.setattr("litestar_vite.cli.Prompt.ask", lambda *args, **kwargs: "react")

    name, selected = _select_framework_template(None, no_prompt=False)
    assert name == "react"
    assert selected.type == FrameworkType.REACT


def test_cli_select_template_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("litestar_vite.cli.get_template", lambda *_: None)
    with pytest.raises(SystemExit):
        _select_framework_template("missing", no_prompt=True)


def test_cli_is_inertia_framework_matches_commands_py_logic() -> None:
    from litestar_vite.cli import _is_inertia_framework
    from litestar_vite.scaffolding.templates import FRAMEWORK_TEMPLATES, FrameworkType

    inertia_types = {
        FrameworkType.REACT_INERTIA,
        FrameworkType.REACT_INERTIA_JINJA,
        FrameworkType.VUE_INERTIA,
        FrameworkType.VUE_INERTIA_SSR,
        FrameworkType.VUE_INERTIA_JINJA,
        FrameworkType.VUE_INERTIA_JINJA_SSR,
        FrameworkType.SVELTE_INERTIA,
        FrameworkType.SVELTE_INERTIA_JINJA,
    }
    for framework_type, template in FRAMEWORK_TEMPLATES.items():
        assert _is_inertia_framework(template) == (framework_type in inertia_types), framework_type


def test_cli_find_scaffold_collisions_includes_nuxt_root_files(tmp_path: Path) -> None:
    from litestar_vite.scaffolding.templates import FRAMEWORK_TEMPLATES, FrameworkType

    (tmp_path / "nuxt.config.ts").write_text("", encoding="utf-8")
    collisions = _find_scaffold_collisions(
        tmp_path, "src", "public", "public", framework=FRAMEWORK_TEMPLATES[FrameworkType.NUXT], use_tailwind=False
    )
    assert tmp_path / "nuxt.config.ts" in collisions


def test_cli_find_scaffold_collisions_no_longer_flags_postcss_without_tailwind(tmp_path: Path) -> None:
    from litestar_vite.scaffolding.templates import FRAMEWORK_TEMPLATES, FrameworkType

    (tmp_path / "postcss.config.mjs").write_text("", encoding="utf-8")
    collisions = _find_scaffold_collisions(
        tmp_path, "src", "public", "public", framework=FRAMEWORK_TEMPLATES[FrameworkType.REACT], use_tailwind=False
    )
    assert tmp_path / "postcss.config.mjs" not in collisions


def test_cli_prompt_for_options_interactive(monkeypatch: pytest.MonkeyPatch) -> None:
    template = FrameworkTemplate(
        name="React", type=FrameworkType.REACT, description="React template", resource_dir="src", has_ssr=True
    )
    monkeypatch.setattr("litestar_vite.cli.Confirm.ask", Mock(side_effect=[True, True, True, False, True]))

    enable_ssr, tailwind, enable_types, generate_zod, generate_client = _prompt_for_options(
        template, None, False, None, False, None, False
    )

    assert enable_ssr is True
    assert tailwind is True
    assert enable_types is True
    assert generate_zod is False
    assert generate_client is True


def test_cli_prompt_for_options_no_prompt_defaults_types_and_client_on() -> None:
    """``--no-prompt`` without opt-out flags keeps type and client generation enabled."""
    template = FrameworkTemplate(
        name="React", type=FrameworkType.REACT, description="React template", resource_dir="src", has_ssr=True
    )

    _, _, enable_types, _, generate_client = _prompt_for_options(template, None, False, None, False, None, True)

    assert enable_types is True
    assert generate_client is True


def test_cli_prompt_for_options_no_prompt_opt_out_disables_types_and_client() -> None:
    """``--no-prompt`` with the opt-out flags disables type and client generation non-interactively."""
    template = FrameworkTemplate(
        name="React", type=FrameworkType.REACT, description="React template", resource_dir="src", has_ssr=True
    )

    _, _, enable_types, generate_zod, generate_client = _prompt_for_options(
        template, None, False, False, False, False, True
    )

    assert enable_types is False
    assert generate_zod is False
    assert generate_client is False


def test_cli_build_deploy_config_errors() -> None:
    config = ViteConfig(deploy=False)
    with pytest.raises(SystemExit, match="Deployment is not configured"):
        _build_deploy_config(config, None, {}, False)

    config = ViteConfig(deploy=DeployConfig(enabled=True, storage_backend=None))
    with pytest.raises(SystemExit, match="Storage backend is required"):
        _build_deploy_config(config, None, {}, False)


def test_cli_build_deploy_config_merges_overrides() -> None:
    deploy = DeployConfig(
        enabled=True, storage_backend="gcs://bucket", storage_options={"region": "us"}, delete_orphaned=True
    )
    config = ViteConfig(deploy=deploy)
    resolved = _build_deploy_config(config, "s3://bucket", {"region": "eu", "token": "abc"}, no_delete=True)

    assert resolved.storage_backend == "s3://bucket"
    assert resolved.storage_options["region"] == "eu"
    assert resolved.storage_options["token"] == "abc"
    assert resolved.delete_orphaned is False


@pytest.mark.parametrize(
    ("raw_url", "expected"),
    [
        ("s3://bucket/assets", "s3://bucket/assets"),
        ("gcs://bucket/prefix", "gcs://bucket/prefix"),
        ("dist/assets", "dist/assets"),
        ("sftp://deploy:test-token-placeholder@host.example.com:22/pub", "sftp://***:***@host.example.com:22/pub"),
        ("https://test-token-placeholder@cdn.example.com/static?a=1", "https://***@cdn.example.com/static?a=1"),
        ("sftp://u:p@[::1]:2222/static", "sftp://***:***@[::1]:2222/static"),
        ("sftp://u:p@[::1]/static", "sftp://***:***@[::1]/static"),
        (
            "sftp://deploy:test-token-placeholder@host.example.com:notaport/pub",
            "sftp://***:***@host.example.com:notaport/pub",
        ),
        ("sftp://deploy:test-token-placeholder@[::1/pub", "sftp://***:***@[::1/pub"),
        (None, ""),
        ("", ""),
    ],
)
def test_cli_redact_storage_url(raw_url: str | None, expected: str) -> None:
    result = _redact_storage_url(raw_url)
    assert result == expected
    assert "test-token-placeholder" not in result
    assert "deploy:" not in result


@pytest.mark.parametrize(
    ("configured", "cli_flag", "expected"),
    [(False, False, False), (False, True, True), (True, False, True), (True, True, True)],
)
def test_cli_build_deploy_config_include_sourcemaps(configured: bool, cli_flag: bool, expected: bool) -> None:
    deploy = DeployConfig(enabled=True, storage_backend="s3://bucket", include_sourcemaps=configured)
    config = ViteConfig(deploy=deploy)
    resolved = _build_deploy_config(config, None, {}, no_delete=False, include_sourcemaps=cli_flag)

    assert resolved.include_sourcemaps is expected


def test_cli_run_vite_build_skips(tmp_path: Path) -> None:
    config = ViteConfig(paths=PathConfig(root=tmp_path))
    _run_vite_build(config, tmp_path, Mock(), no_build=True)


def test_cli_run_vite_build_executes(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    config = app.plugins.get(VitePlugin).config
    fake_executor = FakeExecutor()
    config._executor_instance = fake_executor

    with (
        patch("litestar_vite.cli._generate_schema_and_routes") as generate,
        patch("litestar_vite.cli._invoke_typegen_cli") as typegen,
        patch("litestar_vite.cli.set_environment"),
    ):
        _run_vite_build(config, tmp_path, Mock(), no_build=False, app=app)

    assert generate.called
    assert typegen.called
    assert fake_executor.executes


def test_cli_prepare_and_build_writes_bridge_before_extra_commands(tmp_path: Path) -> None:
    app = _make_app(tmp_path, types=True)
    config = app.plugins.get(VitePlugin).config
    fake_executor = FakeExecutor()
    config._executor_instance = fake_executor
    (tmp_path / "node_modules").mkdir()

    def assert_bridge_exists(config_arg: ViteConfig, verbose: bool) -> bool:
        del verbose
        assert config_arg is config
        assert (tmp_path / ".litestar.json").exists()
        assert os.environ["LITESTAR_VITE_CONFIG_PATH"] == str(tmp_path / ".litestar.json")
        return True

    with (
        patch("litestar_vite.cli._generate_schema_and_routes", return_value=True),
        patch("litestar_vite.cli._run_extra_commands", side_effect=assert_bridge_exists),
        patch("litestar_vite.cli._invoke_typegen_cli"),
    ):
        _run_vite_build(config, tmp_path, Mock(), no_build=False, app=app)


def test_cli_run_vite_build_skips_js_build_typegen_after_cli_typegen(tmp_path: Path) -> None:
    app = _make_app(tmp_path, types=True)
    config = app.plugins.get(VitePlugin).config
    fake_executor = EnvCapturingExecutor()
    config._executor_instance = fake_executor

    with (
        patch("litestar_vite.cli._generate_schema_and_routes", return_value=True),
        patch("litestar_vite.cli._invoke_typegen_cli"),
        patch("litestar_vite.cli.set_environment"),
    ):
        _run_vite_build(config, tmp_path, Mock(), no_build=False, app=app)

    assert fake_executor.captured_values == ["1"]
    assert "LITESTAR_VITE_SKIP_BUILD_TYPEGEN" not in os.environ


def test_cli_run_vite_build_failure(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    config = app.plugins.get(VitePlugin).config
    fake_executor = FakeExecutor(fail_execute=True)
    config._executor_instance = fake_executor

    with patch("litestar_vite.cli._invoke_typegen_cli"), patch("litestar_vite.cli.set_environment"):
        with pytest.raises(SystemExit, match="Build failed"):
            _run_vite_build(config, tmp_path, Mock(), no_build=False, app=app)


def test_cli_generate_schema_and_routes_success(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    config = app.plugins.get(VitePlugin).config
    result = Mock(exported_files=["routes.json"], unchanged_files=["openapi.json"])

    with patch("litestar_vite.codegen.export_integration_assets", return_value=result):
        _generate_schema_and_routes(app, config, Mock())


def test_cli_generate_schema_and_routes_no_types(tmp_path: Path) -> None:
    app = _make_app(tmp_path, types=False)
    config = app.plugins.get(VitePlugin).config
    _generate_schema_and_routes(app, config, Mock())


def test_cli_vite_doctor_check_exits(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    with patch("litestar_vite.cli.ViteDoctor") as doctor_cls:
        doctor_cls.return_value.run.return_value = False
        with pytest.raises(SystemExit):
            _unwrap_command(vite_doctor)(
                app, check=True, fix=False, no_prompt=True, verbose=False, show_config=False, runtime_checks=False
            )


def test_cli_vite_init_callable_ctx(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    env = LitestarEnv(app_path="app:app", app=app, cwd=tmp_path)
    ctx = SimpleNamespace(obj=lambda: env)

    with patch("litestar_vite.cli.generate_project", return_value=[tmp_path / "file.txt"]):
        _unwrap_command(vite_init)(
            ctx,
            template="react",
            vite_port=None,
            enable_ssr=None,
            asset_url=None,
            root_path=tmp_path,
            frontend_dir=".",
            bundle_path=None,
            resource_path=None,
            static_path=None,
            tailwind=False,
            enable_types=False,
            generate_zod=False,
            generate_client=False,
            overwrite=True,
            verbose=False,
            no_prompt=True,
            no_install=True,
        )


@pytest.mark.parametrize("use_callable_ctx", [False, True])
def test_cli_vite_init_verbose_sets_log_level(tmp_path: Path, use_callable_ctx: bool) -> None:
    app = _make_app(tmp_path)
    env = LitestarEnv(app_path="app:app", app=app, cwd=tmp_path)
    ctx_obj: LitestarEnv | Callable[[], LitestarEnv] = (lambda: env) if use_callable_ctx else env
    ctx = SimpleNamespace(obj=ctx_obj)

    with patch("litestar_vite.cli.generate_project", return_value=[tmp_path / "file.txt"]):
        _unwrap_command(vite_init)(
            ctx,
            template="react",
            vite_port=None,
            enable_ssr=None,
            asset_url=None,
            root_path=tmp_path,
            frontend_dir=".",
            bundle_path=None,
            resource_path=None,
            static_path=None,
            tailwind=False,
            enable_types=False,
            generate_zod=False,
            generate_client=False,
            overwrite=True,
            verbose=True,
            no_prompt=True,
            no_install=True,
        )

    plugin = env.app.plugins.get(VitePlugin)
    assert plugin.config.logging_config.level == "verbose"
    assert env.app.debug is False


def test_cli_vite_init_existing_files_aborts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _make_app(tmp_path)
    env = LitestarEnv(app_path="app:app", app=app, cwd=tmp_path)
    ctx = SimpleNamespace(obj=env)

    (tmp_path / "src").mkdir(exist_ok=True)
    monkeypatch.setattr("litestar_vite.cli.Confirm.ask", lambda *args, **kwargs: False)

    with patch("litestar_vite.cli.generate_project", return_value=[]):
        with pytest.raises(SystemExit) as exc:
            _unwrap_command(vite_init)(
                ctx,
                template="react",
                vite_port=None,
                enable_ssr=None,
                asset_url=None,
                root_path=tmp_path,
                frontend_dir=".",
                bundle_path=None,
                resource_path=None,
                static_path=None,
                tailwind=False,
                enable_types=False,
                generate_zod=False,
                generate_client=False,
                overwrite=False,
                verbose=False,
                no_prompt=False,
                no_install=True,
            )

    assert exc.value.code == 2


def test_cli_vite_init_no_prompt_existing_root_file_aborts(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    env = LitestarEnv(app_path="app:app", app=app, cwd=tmp_path)
    ctx = SimpleNamespace(obj=env)
    frontend_dir = tmp_path / "frontend"
    frontend_dir.mkdir()
    (frontend_dir / "package.json").write_text("{}", encoding="utf-8")

    with patch("litestar_vite.cli.generate_project", return_value=[]) as generate:
        with pytest.raises(SystemExit) as exc:
            _unwrap_command(vite_init)(
                ctx,
                template="react",
                vite_port=None,
                enable_ssr=None,
                asset_url=None,
                root_path=tmp_path,
                frontend_dir="frontend",
                bundle_path=None,
                resource_path=None,
                static_path=None,
                tailwind=False,
                enable_types=False,
                generate_zod=False,
                generate_client=False,
                overwrite=False,
                verbose=False,
                no_prompt=True,
                no_install=True,
            )

    assert exc.value.code == 2
    assert not generate.called


def test_cli_vite_init_runs_install(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    env = LitestarEnv(app_path="app:app", app=app, cwd=tmp_path)
    ctx = SimpleNamespace(obj=env)
    fake_executor = FakeExecutor()
    app.plugins.get(VitePlugin).config._executor_instance = fake_executor

    with patch("litestar_vite.cli.generate_project", return_value=[tmp_path / "file.txt"]):
        _unwrap_command(vite_init)(
            ctx,
            template="react",
            vite_port=None,
            enable_ssr=None,
            asset_url=None,
            root_path=tmp_path,
            frontend_dir=".",
            bundle_path=None,
            resource_path=None,
            static_path=None,
            tailwind=False,
            enable_types=False,
            generate_zod=False,
            generate_client=False,
            overwrite=True,
            verbose=False,
            no_prompt=True,
            no_install=False,
        )

    assert fake_executor.installs


def test_cli_vite_install_update_build(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    config = app.plugins.get(VitePlugin).config
    fake_executor = FakeExecutor()
    config._executor_instance = fake_executor

    _unwrap_command(vite_install)(app, verbose=False, quiet=False)
    assert fake_executor.installs

    _unwrap_command(vite_update)(app, latest=True, verbose=False, quiet=False)
    assert fake_executor.updates[-1][1] is True

    with (
        patch("litestar_vite.cli._generate_schema_and_routes"),
        patch("litestar_vite.cli._invoke_typegen_cli") as invoke,
        patch("litestar_vite.cli.set_environment"),
    ):
        _unwrap_command(vite_build)(app, verbose=False, quiet=False)
    invoke.assert_called_once_with(config, False)
    assert fake_executor.executes


def test_cli_vite_build_invokes_typegen_when_types_enabled(tmp_path: Path) -> None:
    app = _make_app(tmp_path, types=True)
    config = app.plugins.get(VitePlugin).config
    fake_executor = FakeExecutor()
    config._executor_instance = fake_executor

    with (
        patch("litestar_vite.cli._generate_schema_and_routes"),
        patch("litestar_vite.cli._invoke_typegen_cli") as invoke,
        patch("litestar_vite.cli.set_environment"),
    ):
        _unwrap_command(vite_build)(app, verbose=False, quiet=False)

    invoke.assert_called_once_with(config, False)
    assert fake_executor.executes


def test_cli_vite_build_skips_typegen_when_types_disabled(tmp_path: Path) -> None:
    app = _make_app(tmp_path, types=False)
    config = app.plugins.get(VitePlugin).config
    fake_executor = FakeExecutor()
    config._executor_instance = fake_executor

    with (
        patch("litestar_vite.cli._generate_schema_and_routes"),
        patch("litestar_vite.cli._invoke_typegen_cli") as invoke,
        patch("litestar_vite.cli.set_environment"),
    ):
        _unwrap_command(vite_build)(app, verbose=False, quiet=False)

    invoke.assert_not_called()
    assert fake_executor.executes


def test_cli_vite_update_failure(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    config = app.plugins.get(VitePlugin).config
    config._executor_instance = FakeExecutor(fail_update=True)

    with pytest.raises(SystemExit):
        _unwrap_command(vite_update)(app, latest=False, verbose=False, quiet=False)


def test_cli_vite_build_external_dev_server(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    config = app.plugins.get(VitePlugin).config
    config.runtime.external_dev_server = ExternalDevServer(enabled=True, build_command=["npm", "run", "build:ext"])
    fake_executor = FakeExecutor()
    config._executor_instance = fake_executor

    with (
        patch("litestar_vite.cli._generate_schema_and_routes"),
        patch("litestar_vite.cli._invoke_typegen_cli") as invoke,
        patch("litestar_vite.cli.set_environment"),
    ):
        _unwrap_command(vite_build)(app, verbose=False, quiet=False)
    invoke.assert_called_once_with(config, False)
    assert any("build:ext" in cmd for cmd, _ in fake_executor.executes)


def test_cli_vite_serve_modes(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    config = app.plugins.get(VitePlugin).config
    fake_executor = FakeExecutor()
    config._executor_instance = fake_executor

    # Production branch with missing serve_command should return early
    _unwrap_command(vite_serve)(app, verbose=False, quiet=False, production=True)

    # Dev HMR branch
    _unwrap_command(vite_serve)(app, verbose=False, quiet=False, production=False)
    assert fake_executor.executes

    # Watch build branch (dev mode without HMR)
    config.runtime.proxy_mode = None
    _unwrap_command(vite_serve)(app, verbose=False, quiet=False, production=False)


def test_cli_tauri_target_uses_scoped_executor_context(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _make_app(tmp_path, dev_mode=False, types=False)
    config = app.plugins.get(VitePlugin).config
    config.tauri = TauriConfig(conf_path="src-tauri/tauri.conf.json", frontend_dist="native-dist")
    config._executor_instance = executor = EnvCapturingExecutor("LITESTAR_VITE_TAURI")
    conf = tmp_path / "src-tauri" / "tauri.conf.json"
    conf.parent.mkdir()
    dev_url = f"http://{config.host}:{config.port}"
    conf.write_text(json.dumps({"build": {"frontendDist": "../native-dist", "devUrl": dev_url}}))
    monkeypatch.delenv("LITESTAR_VITE_TAURI", raising=False)
    (tmp_path / "node_modules").mkdir()

    _unwrap_command(vite_build)(app, verbose=False, quiet=False, target="tauri")
    build_context = executor.captured_values[-1]
    assert build_context is not None
    assert json.loads(build_context)["outDir"] == str((tmp_path / "native-dist").resolve())
    assert "LITESTAR_VITE_TAURI" not in os.environ

    _unwrap_command(vite_serve)(app, verbose=False, quiet=False, production=False, target="tauri")
    serve_context = executor.captured_values[-1]
    assert serve_context is not None
    assert json.loads(serve_context)["devUrl"] == dev_url
    assert "LITESTAR_VITE_TAURI" not in os.environ


def test_cli_web_target_clears_ambient_tauri_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _make_app(tmp_path, dev_mode=True, types=False)
    config = app.plugins.get(VitePlugin).config
    config._executor_instance = executor = EnvCapturingExecutor("LITESTAR_VITE_TAURI")
    (tmp_path / "node_modules").mkdir()
    monkeypatch.setenv("LITESTAR_VITE_TAURI", '{"root":"/stale","outDir":"/stale/dist","protectedPaths":[]}')

    _unwrap_command(vite_build)(app, verbose=False, quiet=False, target="web")
    assert executor.captured_values[-1] is None
    assert os.environ["LITESTAR_VITE_TAURI"].startswith('{"root":"/stale"')

    _unwrap_command(vite_serve)(app, verbose=False, quiet=False, production=False, target="web")
    assert executor.captured_values[-1] is None
    assert os.environ["LITESTAR_VITE_TAURI"].startswith('{"root":"/stale"')

    _run_vite_build(config, tmp_path, Mock(), no_build=False, app=app)
    assert executor.captured_values[-1] is None
    assert os.environ["LITESTAR_VITE_TAURI"].startswith('{"root":"/stale"')


@pytest.mark.parametrize(("app_debug", "verbose", "expected_dev"), [(True, False, True), (False, True, False)])
def test_cli_vite_serve_debug_auto_dev_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, app_debug: bool, verbose: bool, expected_dev: bool
) -> None:
    monkeypatch.setattr(sys, "argv", ["litestar", "assets", "serve"])
    (tmp_path / "index.html").write_text("<div id='app'></div>", encoding="utf-8")
    config = ViteConfig(
        mode="spa",
        paths=PathConfig(root=tmp_path),
        runtime=RuntimeConfig(
            set_environment=False, run_command=["npm", "run", "dev"], serve_command=["npm", "run", "serve"]
        ),
        types=False,
    )
    config._executor_instance = executor = FakeExecutor()
    monkeypatch.setattr(config, "reset_executor", lambda: None)
    app = Litestar(debug=app_debug, plugins=[VitePlugin(config=config)])

    _unwrap_command(vite_serve)(app, verbose=verbose, quiet=False, production=False)

    assert config.is_dev_mode is expected_dev
    if verbose:
        assert config.logging_config.level == "verbose"
    expected_cmd = ["npm", "run", "dev"] if expected_dev else ["npm", "run", "serve"]
    assert executor.executes == [(expected_cmd, tmp_path)]


@pytest.mark.parametrize(
    "command_name",
    ["doctor", "init", "install", "update", "build", "deploy", "serve", "export_routes", "generate_types"],
)
def test_cli_verbose_does_not_mutate_readonly_debug(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command_name: str
) -> None:
    class _ReadOnlyDebugApp(Litestar):
        pass

    (tmp_path / "src").mkdir(parents=True, exist_ok=True)
    (tmp_path / "public").mkdir(parents=True, exist_ok=True)
    config = ViteConfig(
        mode="spa",
        dev_mode=False,
        paths=PathConfig(root=tmp_path, resource_dir="src", bundle_dir="public", static_dir="public"),
        runtime=RuntimeConfig(
            dev_mode=False,
            set_environment=False,
            run_command=["npm", "run", "dev"],
            serve_command=["npm", "run", "serve"],
        ),
        deploy=DeployConfig(enabled=True, storage_backend="s3://bucket/assets"),
        types=TypeGenConfig(output=tmp_path / "src" / "generated"),
    )
    config._executor_instance = FakeExecutor()
    monkeypatch.setattr(config, "reset_executor", lambda: None)
    app = _ReadOnlyDebugApp(route_handlers=[], debug=False, plugins=[VitePlugin(config=config)])
    monkeypatch.setattr(_ReadOnlyDebugApp, "debug", property(lambda self: False))

    if command_name == "doctor":
        with patch("litestar_vite.cli.ViteDoctor", return_value=Mock(run=Mock(return_value=True))):
            _unwrap_command(vite_doctor)(
                app, check=False, fix=False, no_prompt=True, verbose=True, show_config=False, runtime_checks=False
            )
    elif command_name == "init":
        env = LitestarEnv(app_path="app:app", app=app, cwd=tmp_path)
        ctx = SimpleNamespace(obj=env)
        with patch("litestar_vite.cli.generate_project", return_value=[tmp_path / "file.txt"]):
            _unwrap_command(vite_init)(
                ctx,
                template="react",
                vite_port=None,
                enable_ssr=None,
                asset_url=None,
                root_path=tmp_path,
                frontend_dir=".",
                bundle_path=None,
                resource_path=None,
                static_path=None,
                tailwind=False,
                enable_types=False,
                generate_zod=False,
                generate_client=False,
                overwrite=True,
                verbose=True,
                no_prompt=True,
                no_install=True,
            )
    elif command_name == "install":
        _unwrap_command(vite_install)(app, verbose=True, quiet=False)
    elif command_name == "update":
        _unwrap_command(vite_update)(app, latest=False, verbose=True, quiet=False)
    elif command_name == "build":
        with patch("litestar_vite.cli._prepare_and_build"):
            _unwrap_command(vite_build)(app, verbose=True, quiet=False)
    elif command_name == "deploy":
        with patch("litestar_vite.cli.ViteDeployer", FakeDeployer):
            _unwrap_command(vite_deploy)(
                app,
                storage="s3://bucket/assets",
                storage_option=(),
                no_build=True,
                dry_run=True,
                no_delete=False,
                verbose=True,
            )
    elif command_name == "serve":
        _unwrap_command(vite_serve)(app, verbose=True, quiet=False, production=False)
    elif command_name == "export_routes":
        _unwrap_command(export_routes)(
            app,
            output=tmp_path / "routes.json",
            only=None,
            exclude=None,
            include_components=False,
            typescript=False,
            verbose=True,
        )
    elif command_name == "generate_types":
        with (
            patch("litestar_vite.cli._export_and_report", return_value=True),
            patch("litestar_vite.cli._run_extra_commands", return_value=True),
            patch("litestar_vite.cli._invoke_typegen_cli"),
            patch(
                "litestar_vite.plugin._utils.write_runtime_config_file",
                return_value=(str(tmp_path / ".litestar.json"), False),
            ),
        ):
            _unwrap_command(generate_types)(app, verbose=True)

    assert config.logging_config.level == "verbose"
    assert app.debug is False


@pytest.mark.parametrize(("host", "port"), [("localhost", 5173), ("192.168.1.50", 1420)])
def test_cli_tauri_serve_preserves_declared_host_and_port_in_dev_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: str, port: int
) -> None:
    monkeypatch.setattr(sys, "argv", ["litestar", "assets", "serve", "--target", "tauri"])
    monkeypatch.delenv("VITE_PORT", raising=False)
    monkeypatch.delenv("VITE_ALLOW_REMOTE", raising=False)
    monkeypatch.delenv("LITESTAR_VITE_TAURI", raising=False)

    conf = tmp_path / "src-tauri" / "tauri.conf.json"
    conf.parent.mkdir()
    dev_url = f"http://{host}:{port}"
    conf.write_text(json.dumps({"build": {"frontendDist": "../native-dist", "devUrl": dev_url}}))

    config = ViteConfig(
        mode="spa",
        paths=PathConfig(root=tmp_path),
        runtime=RuntimeConfig(dev_mode=True, host=host, port=port, set_environment=False),
        tauri=TauriConfig(conf_path="src-tauri/tauri.conf.json", frontend_dist="native-dist"),
        types=False,
    )
    config._executor_instance = executor = EnvCapturingExecutor("LITESTAR_VITE_TAURI")
    app = Litestar(plugins=[VitePlugin(config=config)])

    _unwrap_command(vite_serve)(app, verbose=False, quiet=False, production=False, target="tauri")
    serve_context = executor.captured_values[-1]
    assert serve_context is not None
    assert json.loads(serve_context)["devUrl"] == dev_url
    assert config.host == host
    assert config.port == port


@pytest.mark.parametrize(
    ("kind", "expected_message"),
    [
        ("invalid JSON", "Unable to read Tauri configuration as JSON"),
        ("non-strict JSON", "Unable to read Tauri configuration as JSON"),
        ("web overlap", "must be separate from project sources and the web output"),
        ("symlink", "without symlinks"),
        ("wrong port", "build.devUrl must match"),
    ],
)
def test_cli_tauri_rejects_unsafe_target_before_launch(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], kind: str, expected_message: str
) -> None:
    app = _make_app(tmp_path, dev_mode=False, types=False)
    config = app.plugins.get(VitePlugin).config
    config._executor_instance = executor = FakeExecutor()
    conf = tmp_path / "tauri.conf.json"
    frontend_dist = "public/native" if kind == "web overlap" else "native-dist"
    if kind == "symlink":
        (tmp_path / frontend_dist).symlink_to(tmp_path / "src", target_is_directory=True)
    port = 1420 if kind == "wrong port" else config.port
    if kind == "invalid JSON":
        raw_conf = "broken"
    elif kind == "non-strict JSON":
        raw_conf = '{"build": {"frontendDist": "native-dist", "extra": NaN}}'
    else:
        raw_conf = json.dumps({"build": {"frontendDist": frontend_dist, "devUrl": f"http://{config.host}:{port}"}})
    conf.write_text(raw_conf)
    config.tauri = TauriConfig(conf_path=conf, frontend_dist=frontend_dist)

    with pytest.raises(SystemExit) as exc_info:
        _unwrap_command(vite_serve)(app, verbose=False, quiet=False, production=False, target="tauri")

    assert exc_info.value.code == 1
    assert expected_message in " ".join(capsys.readouterr().out.split())
    assert not executor.executes


def test_cli_tauri_rejects_production_serve_and_unsafe_build(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    app = _make_app(tmp_path, dev_mode=False, types=False)
    config = app.plugins.get(VitePlugin).config
    config._executor_instance = executor = FakeExecutor()
    config.tauri = TauriConfig(conf_path="missing.json", frontend_dist="native-dist")

    with pytest.raises(SystemExit) as serve_exc:
        _unwrap_command(vite_serve)(app, verbose=False, quiet=False, production=True, target="tauri")
    assert serve_exc.value.code == 1
    assert "development" in capsys.readouterr().out

    with pytest.raises(SystemExit) as build_exc:
        _unwrap_command(vite_build)(app, verbose=False, quiet=False, target="tauri")
    assert build_exc.value.code == 1
    assert "Unable to read Tauri configuration" in capsys.readouterr().out
    assert not executor.executes


def test_resolve_tauri_target_validates_symlinked_root_public_dir_modes_and_unspecified_ipv6(tmp_path: Path) -> None:
    real_root = tmp_path / "real"
    real_root.mkdir()
    linked_root = tmp_path / "linked"
    linked_root.symlink_to(real_root, target_is_directory=True)
    conf = linked_root / "src-tauri" / "tauri.conf.json"
    conf.parent.mkdir()
    (linked_root / "native-public").mkdir()
    conf.write_text(json.dumps({"build": {"frontendDist": "../native-dist", "devUrl": "http://127.0.0.1:1420"}}))

    valid_cfg = ViteConfig(
        mode="spa",
        paths=PathConfig(root=linked_root),
        runtime=RuntimeConfig(dev_mode=False, host="127.0.0.1", port=1420),
        tauri=TauriConfig(
            conf_path=linked_root / "src-tauri" / "tauri.conf.json",
            frontend_dist=linked_root / "native-dist",
            public_dir=linked_root / "native-public",
        ),
        types=False,
    )
    payload = json.loads(resolve_tauri_target(valid_cfg, serve=True))
    assert payload["outDir"] == str((real_root / "native-dist").resolve())
    assert payload["publicDir"] == str((real_root / "native-public").resolve())

    bad_public = ViteConfig(
        mode="spa",
        paths=PathConfig(root=real_root),
        runtime=RuntimeConfig(dev_mode=False, host="127.0.0.1", port=1420),
        tauri=TauriConfig(conf_path="src-tauri/tauri.conf.json", frontend_dist="native-dist", public_dir="missing-dir"),
        types=False,
    )
    with pytest.raises(ValueError, match=r"tauri\.public_dir"):
        resolve_tauri_target(bad_public, serve=False)

    conf.write_text(json.dumps({"build": {"frontendDist": "../native-dist", "devUrl": "http://[::0]:1420"}}))
    ipv6_cfg = ViteConfig(
        mode="spa",
        paths=PathConfig(root=real_root),
        runtime=RuntimeConfig(dev_mode=False, host="::0", port=1420),
        tauri=TauriConfig(conf_path="src-tauri/tauri.conf.json", frontend_dist="native-dist"),
        types=False,
    )
    with pytest.raises(ValueError, match=r"build\.devUrl"):
        resolve_tauri_target(ipv6_cfg, serve=True)


@pytest.mark.parametrize(
    "config_factory",
    [
        pytest.param(
            lambda root: ViteConfig(mode="template", paths=PathConfig(root=root), tauri=TauriConfig(), types=False),
            id="template-mode",
        ),
        pytest.param(
            lambda root: ViteConfig(
                mode="spa", paths=PathConfig(root=root), inertia=InertiaConfig(), tauri=TauriConfig(), types=False
            ),
            id="inertia-enabled",
        ),
        pytest.param(
            lambda root: ViteConfig(
                mode="spa",
                paths=PathConfig(root=root),
                runtime=RuntimeConfig(external_dev_server=ExternalDevServer(target="http://127.0.0.1:4321")),
                tauri=TauriConfig(),
                types=False,
            ),
            id="external-dev-server",
        ),
    ],
)
def test_resolve_tauri_target_rejects_non_spa_modes(
    tmp_path: Path, config_factory: Callable[[Path], ViteConfig]
) -> None:
    with pytest.raises(ValueError, match="SPA mode"):
        resolve_tauri_target(config_factory(tmp_path), serve=False)


def test_cli_vite_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import urllib.request
    from unittest.mock import MagicMock

    app = _make_app(tmp_path)
    config = app.plugins.get(VitePlugin).config
    manifest_path = config.candidate_manifest_paths()[0]
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text("{}")

    response = MagicMock()
    response.__enter__.return_value.status = 200
    opener = MagicMock()
    opener.open.return_value = response
    monkeypatch.setattr(urllib.request, "build_opener", lambda *_args, **_kwargs: opener)

    _unwrap_command(vite_status)(app)


def test_cli_export_routes_json_and_ts(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    app.plugins.get(VitePlugin).config
    output_json = tmp_path / "routes.json"
    output_ts = tmp_path / "routes.ts"

    with (
        patch("litestar_vite.cli.generate_routes_json", return_value={"routes": {"home": "/"}}),
        patch("litestar_vite.cli.generate_routes_ts", return_value="export const route = () => ''"),
        patch("litestar_vite.cli.write_if_changed", return_value=True),
    ):
        _unwrap_command(export_routes)(
            app, output=output_json, only=None, exclude=None, include_components=True, typescript=False, verbose=False
        )
        _unwrap_command(export_routes)(
            app, output=output_ts, only="home", exclude=None, include_components=True, typescript=True, verbose=False
        )


def test_cli_export_routes_uses_typegen_config_defaults_and_allows_cli_override(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    config = app.plugins.get(VitePlugin).config
    config.types = TypeGenConfig(output=Path("src/generated"), only_routes=("api",), exclude_routes=("internal",))
    output_json = tmp_path / "routes.json"
    output_ts = tmp_path / "routes.ts"

    with (
        patch("litestar_vite.cli.generate_routes_json", return_value={"routes": {}}) as gen_json,
        patch("litestar_vite.cli.generate_routes_ts", return_value="export const route = () => ''") as gen_ts,
        patch("litestar_vite.cli.write_if_changed", return_value=True),
    ):
        _unwrap_command(export_routes)(
            app, output=output_json, only=None, exclude=None, include_components=True, typescript=False, verbose=False
        )
        _unwrap_command(export_routes)(
            app, output=output_ts, only=None, exclude=None, include_components=True, typescript=True, verbose=False
        )
        assert gen_json.call_args.kwargs["only"] == ["api"]
        assert gen_json.call_args.kwargs["exclude"] == ["internal"]
        assert gen_ts.call_args.kwargs["only"] == ["api"]
        assert gen_ts.call_args.kwargs["exclude"] == ["internal"]

        _unwrap_command(export_routes)(
            app,
            output=output_json,
            only="public",
            exclude="admin",
            include_components=True,
            typescript=False,
            verbose=False,
        )
        assert gen_json.call_args.kwargs["only"] == ["public"]
        assert gen_json.call_args.kwargs["exclude"] == ["admin"]


@pytest.mark.parametrize(
    ("executor", "binary", "package_name", "expected"),
    [
        ("node", "tsr", None, "npm install -D @tanstack/router-cli"),
        ("pnpm", "tsr", None, "pnpm add -D @tanstack/router-cli"),
        ("yarn", "tsr", None, "yarn add -D @tanstack/router-cli"),
        ("bun", "tsr", None, "bun add -d @tanstack/router-cli"),
        ("deno", "tsr", None, "deno add -d npm:@tanstack/router-cli"),
        (None, "litestar-vite-typegen", "litestar-vite-plugin", "npm install -D litestar-vite-plugin"),
        ("bun", "custom-tool", None, "bun add -d custom-tool"),
    ],
)
def test_cli_format_local_install_hint(
    executor: str | None, binary: str, package_name: str | None, expected: str
) -> None:
    assert _format_local_install_hint(executor, binary, package_name=package_name) == expected


def _make_local_bin(root_dir: Path, name: str) -> Path:
    local_bin = root_dir / "node_modules" / ".bin" / name
    local_bin.parent.mkdir(parents=True, exist_ok=True)
    local_bin.write_text("#!/usr/bin/env node\n")
    return local_bin


@pytest.mark.parametrize("executor", ["node", "pnpm", "yarn", "bun", "deno", None])
def test_cli_resolve_js_cli_no_local_bin_returns_none(tmp_path: Path, executor: str | None) -> None:
    assert _resolve_js_cli(tmp_path, executor, "litestar-vite-typegen") is None
    assert _resolve_js_cli(tmp_path, executor, "litestar-vite-typegen", package_name="litestar-vite-plugin") is None


def test_cli_resolve_js_cli_bun_wraps_local_bin(tmp_path: Path) -> None:
    """Regression test: bun executor must invoke local node-shebanged binary via `bun run`.

    Without this wrap, the kernel reads `#!/usr/bin/env node` from the script
    and fails with `/usr/bin/env: 'node': No such file or directory` on hosts
    that ship only bun (e.g., slim CI images).
    """
    local_bin = _make_local_bin(tmp_path, "litestar-vite-typegen")

    assert _resolve_js_cli(tmp_path, "bun", "litestar-vite-typegen") == ["bun", "run", str(local_bin)]


def test_cli_resolve_js_cli_deno_wraps_local_bin(tmp_path: Path) -> None:
    local_bin = _make_local_bin(tmp_path, "litestar-vite-typegen")

    assert _resolve_js_cli(tmp_path, "deno", "litestar-vite-typegen") == ["deno", "run", "-A", str(local_bin)]


def test_cli_resolve_js_cli_node_executors_use_bare_local_bin(tmp_path: Path) -> None:
    """node/npm/yarn/pnpm imply node-on-PATH, so the shebang governs (no wrap)."""
    local_bin = _make_local_bin(tmp_path, "tool")

    for executor in ("node", "yarn", "pnpm", None):
        assert _resolve_js_cli(tmp_path, executor, "tool") == [str(local_bin)]


def test_cli_resolve_js_cli_bun_ignores_posix_shell_shim(tmp_path: Path) -> None:
    """Bun should not be asked to run a shell shim as JavaScript."""
    local_bin = tmp_path / "node_modules" / ".bin" / "tool"
    local_bin.parent.mkdir(parents=True, exist_ok=True)
    local_bin.write_text('#!/bin/sh\nexec node ../tool/bin.js "$@"\n')

    assert _resolve_js_cli(tmp_path, "bun", "tool") is None


def test_cli_resolve_js_cli_bun_ignores_windows_cmd_shim(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows .cmd shims are not executable by Bun directly."""
    monkeypatch.setattr("litestar_vite.cli.os.name", "nt")
    local_bin = tmp_path / "node_modules" / ".bin" / "tool.cmd"
    local_bin.parent.mkdir(parents=True, exist_ok=True)
    local_bin.write_text("@ECHO off\r\nnode ..\\tool\\bin.js %*\r\n")

    assert _resolve_js_cli(tmp_path, "bun", "tool") is None


def test_cli_resolve_js_cli_deno_ignores_windows_cmd_shim(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Deno cannot execute a Windows .cmd shim as a JavaScript module."""
    monkeypatch.setattr("litestar_vite.cli.os.name", "nt")
    local_bin = tmp_path / "node_modules" / ".bin" / "tool.cmd"
    local_bin.parent.mkdir(parents=True, exist_ok=True)
    local_bin.write_text("@ECHO off\r\nnode ..\\tool\\bin.js %*\r\n")

    assert _resolve_js_cli(tmp_path, "deno", "tool") is None


def test_cli_resolve_js_cli_node_executors_keep_windows_cmd_shim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Windows shim remains correct for Node-backed executors."""
    monkeypatch.setattr("litestar_vite.cli.os.name", "nt")
    local_bin = tmp_path / "node_modules" / ".bin" / "tool.cmd"
    local_bin.parent.mkdir(parents=True, exist_ok=True)
    local_bin.write_text("@ECHO off\r\nnode ..\\tool\\bin.js %*\r\n")

    assert _resolve_js_cli(tmp_path, "pnpm", "tool") == [str(local_bin)]


def test_cli_invoke_typegen_cli_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _make_local_bin(tmp_path, "litestar-vite-typegen")
    config = ViteConfig(paths=PathConfig(root=tmp_path))
    monkeypatch.setattr("litestar_vite.cli.subprocess.run", Mock(return_value=Mock(returncode=1)))
    with pytest.raises(LitestarCLIException):
        _invoke_typegen_cli(config, verbose=False)


def test_cli_invoke_typegen_cli_missing_executor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _make_local_bin(tmp_path, "litestar-vite-typegen")
    config = ViteConfig(paths=PathConfig(root=tmp_path))

    def _raise(*_args: object, **_kwargs: object) -> None:
        raise FileNotFoundError

    monkeypatch.setattr("litestar_vite.cli.subprocess.run", _raise)
    with pytest.raises(LitestarCLIException):
        _invoke_typegen_cli(config, verbose=False)


@pytest.mark.parametrize(
    ("executor", "expected_install"),
    [
        ("node", "npm install -D litestar-vite-plugin"),
        ("pnpm", "pnpm add -D litestar-vite-plugin"),
        ("bun", "bun add -d litestar-vite-plugin"),
        ("deno", "deno add -d npm:litestar-vite-plugin"),
    ],
)
def test_cli_invoke_typegen_cli_missing_local_bin_raises_without_subprocess(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    executor: str,
    expected_install: str,
) -> None:
    config = ViteConfig(paths=PathConfig(root=tmp_path), runtime=RuntimeConfig(executor=cast("Any", executor)))
    run = Mock()
    monkeypatch.setattr("litestar_vite.cli.subprocess.run", run)

    with pytest.raises(LitestarCLIException) as exc_info:
        _invoke_typegen_cli(config, verbose=False)

    run.assert_not_called()
    assert "litestar-vite-typegen" in str(exc_info.value)
    assert expected_install in str(exc_info.value)
    output = " ".join(capsys.readouterr().out.split())
    assert expected_install in output
    assert "litestar assets install" in output


def test_cli_invoke_typegen_cli_prefers_local_bin_for_pnpm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = ViteConfig(paths=PathConfig(root=tmp_path))
    config.runtime.executor = "pnpm"

    local_bin = tmp_path / "node_modules" / ".bin" / "litestar-vite-typegen"
    local_bin.parent.mkdir(parents=True, exist_ok=True)
    local_bin.write_text("")

    run = Mock(return_value=Mock(returncode=0))
    monkeypatch.setattr("litestar_vite.cli.subprocess.run", run)

    _invoke_typegen_cli(config, verbose=True)

    assert run.call_args.args[0] == [str(local_bin), "--verbose"]
    assert run.call_args.kwargs["cwd"] == tmp_path
    assert run.call_args.kwargs["check"] is False


def test_cli_invoke_typegen_cli_wraps_local_bin_with_bun_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression for bun-only environments: local bin must be invoked via `bun run`.

    See https://github.com/litestar-org/litestar-vite/issues/...
    Previously, the CLI returned the bare path of node_modules/.bin/litestar-vite-typegen
    and let the OS resolve `#!/usr/bin/env node` — which fails on hosts without node.
    """
    config = ViteConfig(paths=PathConfig(root=tmp_path), runtime=RuntimeConfig(executor="bun"))

    local_bin = tmp_path / "node_modules" / ".bin" / "litestar-vite-typegen"
    local_bin.parent.mkdir(parents=True, exist_ok=True)
    local_bin.write_text("#!/usr/bin/env node\n")

    run = Mock(return_value=Mock(returncode=0))
    monkeypatch.setattr("litestar_vite.cli.subprocess.run", run)

    _invoke_typegen_cli(config, verbose=False)

    assert run.call_args.args[0] == ["bun", "run", str(local_bin)]
    assert run.call_args.kwargs["cwd"] == tmp_path


def test_cli_invoke_typegen_cli_wraps_local_bin_with_deno_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = ViteConfig(paths=PathConfig(root=tmp_path), runtime=RuntimeConfig(executor="deno"))

    local_bin = tmp_path / "node_modules" / ".bin" / "litestar-vite-typegen"
    local_bin.parent.mkdir(parents=True, exist_ok=True)
    local_bin.write_text("#!/usr/bin/env node\n")

    run = Mock(return_value=Mock(returncode=0))
    monkeypatch.setattr("litestar_vite.cli.subprocess.run", run)

    _invoke_typegen_cli(config, verbose=True)

    assert run.call_args.args[0] == ["deno", "run", "-A", str(local_bin), "--verbose"]


def test_cli_run_extra_commands_executes_all(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tsr_bin = _make_local_bin(tmp_path, "tsr")
    biome_bin = _make_local_bin(tmp_path, "biome")
    config = ViteConfig(
        paths=PathConfig(root=tmp_path), types=TypeGenConfig(extra_commands=[["tsr", "generate"], ["biome", "check"]])
    )
    run = Mock(return_value=Mock(returncode=0))
    monkeypatch.setattr("litestar_vite.cli.subprocess.run", run)

    _run_extra_commands(config, verbose=False)

    assert run.call_count == 2
    assert run.call_args_list[0].args[0] == [str(tsr_bin), "generate"]
    assert run.call_args_list[1].args[0] == [str(biome_bin), "check"]
    assert run.call_args_list[0].kwargs["cwd"] == tmp_path


def test_cli_run_extra_commands_prefers_local_bin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = ViteConfig(paths=PathConfig(root=tmp_path), types=TypeGenConfig(extra_commands=[["tsr", "generate"]]))
    local_bin = tmp_path / "node_modules" / ".bin" / "tsr"
    local_bin.parent.mkdir(parents=True, exist_ok=True)
    local_bin.write_text("")

    run = Mock(return_value=Mock(returncode=0))
    monkeypatch.setattr("litestar_vite.cli.subprocess.run", run)

    _run_extra_commands(config, verbose=False)

    assert run.call_args.args[0] == [str(local_bin), "generate"]


def test_cli_run_extra_commands_respects_executor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    local_bin = _make_local_bin(tmp_path, "tsr")
    config = ViteConfig(
        paths=PathConfig(root=tmp_path),
        runtime=RuntimeConfig(executor="pnpm"),
        types=TypeGenConfig(extra_commands=[["tsr", "generate"]]),
    )
    run = Mock(return_value=Mock(returncode=0))
    monkeypatch.setattr("litestar_vite.cli.subprocess.run", run)

    _run_extra_commands(config, verbose=False)

    assert run.call_args.args[0] == [str(local_bin), "generate"]


def test_cli_run_extra_commands_missing_local_bin_warns_without_subprocess(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config = ViteConfig(paths=PathConfig(root=tmp_path), types=TypeGenConfig(extra_commands=[["tsr", "generate"]]))
    run = Mock()
    monkeypatch.setattr("litestar_vite.cli.subprocess.run", run)

    result = _run_extra_commands(config, verbose=False)

    assert result is False
    run.assert_not_called()
    output = " ".join(capsys.readouterr().out.split())
    assert "@tanstack/router-cli" in output
    assert "litestar assets install" in output


def test_cli_run_extra_commands_skips_empty_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    local_bin = _make_local_bin(tmp_path, "tsr")
    config = ViteConfig(paths=PathConfig(root=tmp_path), types=TypeGenConfig(extra_commands=[[], ["tsr", "generate"]]))
    run = Mock(return_value=Mock(returncode=0))
    monkeypatch.setattr("litestar_vite.cli.subprocess.run", run)

    result = _run_extra_commands(config, verbose=False)

    assert result is True
    assert run.call_count == 1
    assert run.call_args.args[0] == [str(local_bin), "generate"]


def test_cli_run_extra_commands_wraps_local_bin_with_bun_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: extra_commands must also honor bun executor for local bins."""
    config = ViteConfig(
        paths=PathConfig(root=tmp_path),
        runtime=RuntimeConfig(executor="bun"),
        types=TypeGenConfig(extra_commands=[["tsr", "generate"]]),
    )
    local_bin = tmp_path / "node_modules" / ".bin" / "tsr"
    local_bin.parent.mkdir(parents=True, exist_ok=True)
    local_bin.write_text("#!/usr/bin/env node\n")

    run = Mock(return_value=Mock(returncode=0))
    monkeypatch.setattr("litestar_vite.cli.subprocess.run", run)

    _run_extra_commands(config, verbose=False)

    assert run.call_args.args[0] == ["bun", "run", str(local_bin), "generate"]


def test_cli_run_extra_commands_noop_when_empty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = ViteConfig(paths=PathConfig(root=tmp_path), types=TypeGenConfig())
    run = Mock(return_value=Mock(returncode=0))
    monkeypatch.setattr("litestar_vite.cli.subprocess.run", run)

    _run_extra_commands(config, verbose=False)

    run.assert_not_called()


def test_cli_run_extra_commands_failure_warns_and_continues(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _make_local_bin(tmp_path, "tsr")
    _make_local_bin(tmp_path, "biome")
    config = ViteConfig(
        paths=PathConfig(root=tmp_path), types=TypeGenConfig(extra_commands=[["tsr", "generate"], ["biome", "check"]])
    )
    run = Mock(side_effect=[Mock(returncode=1), Mock(returncode=0)])
    monkeypatch.setattr("litestar_vite.cli.subprocess.run", run)

    result = _run_extra_commands(config, verbose=False)

    assert result is False
    assert run.call_count == 2


def test_cli_run_extra_commands_not_found_warns_and_continues(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _make_local_bin(tmp_path, "nonexistent-tool")
    _make_local_bin(tmp_path, "tsr")
    config = ViteConfig(
        paths=PathConfig(root=tmp_path),
        types=TypeGenConfig(extra_commands=[["nonexistent-tool", "generate"], ["tsr", "generate"]]),
    )
    ok_result = Mock(returncode=0)

    def _side_effect(cmd: list[str], **_kwargs: object) -> Mock:
        if "nonexistent-tool" in cmd[0]:
            raise FileNotFoundError
        return ok_result

    monkeypatch.setattr("litestar_vite.cli.subprocess.run", _side_effect)

    result = _run_extra_commands(config, verbose=False)

    assert result is False


def test_cli_run_extra_commands_all_succeed_returns_true(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _make_local_bin(tmp_path, "tsr")
    config = ViteConfig(paths=PathConfig(root=tmp_path), types=TypeGenConfig(extra_commands=[["tsr", "generate"]]))
    monkeypatch.setattr("litestar_vite.cli.subprocess.run", Mock(return_value=Mock(returncode=0)))

    result = _run_extra_commands(config, verbose=False)

    assert result is True


def test_cli_generate_types_invokes_typegen(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    app.plugins.get(VitePlugin).config
    result = Mock(exported_files=["routes.json"], unchanged_files=[])

    with (
        patch("litestar_vite.cli._invoke_typegen_cli") as invoke,
        patch(
            "litestar_vite.plugin._utils.write_runtime_config_file",
            return_value=(str(tmp_path / ".litestar.json"), True),
        ),
        patch("litestar_vite.codegen.export_integration_assets", return_value=result),
    ):
        _unwrap_command(generate_types)(app, verbose=False)
        invoke.assert_called_once()


def test_cli_generate_types_exits_nonzero_on_export_failure(tmp_path: Path) -> None:
    app = _make_app(tmp_path)

    with (
        patch(
            "litestar_vite.plugin._utils.write_runtime_config_file",
            return_value=(str(tmp_path / ".litestar.json"), True),
        ),
        patch("litestar_vite.codegen.export_integration_assets", side_effect=ValueError("boom")),
    ):
        with pytest.raises(SystemExit) as exc_info:
            _unwrap_command(generate_types)(app, verbose=False)

    assert exc_info.value.code == 1


def test_cli_generate_types_exits_nonzero_when_nothing_exported(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    result = Mock(exported_files=[], unchanged_files=[])

    with (
        patch(
            "litestar_vite.plugin._utils.write_runtime_config_file",
            return_value=(str(tmp_path / ".litestar.json"), True),
        ),
        patch("litestar_vite.codegen.export_integration_assets", return_value=result),
    ):
        with pytest.raises(SystemExit) as exc_info:
            _unwrap_command(generate_types)(app, verbose=False)

    assert exc_info.value.code == 1


def test_cli_generate_types_exits_nonzero_when_extra_command_fails(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    result = Mock(exported_files=["routes.json"], unchanged_files=[])

    with (
        patch("litestar_vite.cli._run_extra_commands", return_value=False),
        patch("litestar_vite.cli._invoke_typegen_cli"),
        patch(
            "litestar_vite.plugin._utils.write_runtime_config_file",
            return_value=(str(tmp_path / ".litestar.json"), True),
        ),
        patch("litestar_vite.codegen.export_integration_assets", return_value=result),
    ):
        with pytest.raises(SystemExit) as exc_info:
            _unwrap_command(generate_types)(app, verbose=False)

    assert exc_info.value.code == 1


def test_cli_generate_types_disabled(tmp_path: Path) -> None:
    app = _make_app(tmp_path, types=False)
    _unwrap_command(generate_types)(app, verbose=False)


def test_cli_vite_deploy_dry_run(tmp_path: Path) -> None:
    deploy_config = DeployConfig(enabled=True, storage_backend="s3://bucket")
    app = _make_app(tmp_path)
    config = app.plugins.get(VitePlugin).config
    config.deploy = deploy_config
    fake_executor = FakeExecutor()
    config._executor_instance = fake_executor

    with (
        patch("litestar_vite.cli._run_vite_build"),
        patch("litestar_vite.cli.ViteDeployer", FakeDeployer),
        patch("litestar_vite.cli.format_bytes", lambda *_: "0B"),
    ):
        _unwrap_command(vite_deploy)(
            app, storage=None, storage_option=(), no_build=True, dry_run=True, no_delete=False, verbose=False
        )


def test_cli_vite_deploy_invokes_typegen_when_types_enabled(tmp_path: Path) -> None:
    deploy_config = DeployConfig(enabled=True, storage_backend="s3://bucket")
    app = _make_app(tmp_path)
    config = app.plugins.get(VitePlugin).config
    config.deploy = deploy_config
    config._executor_instance = FakeExecutor()

    with (
        patch("litestar_vite.cli._generate_schema_and_routes", return_value=True),
        patch("litestar_vite.cli._run_extra_commands", return_value=True),
        patch("litestar_vite.cli._invoke_typegen_cli") as invoke,
        patch("litestar_vite.cli.ViteDeployer", FakeDeployer),
        patch("litestar_vite.cli.format_bytes", lambda *_: "0B"),
    ):
        _unwrap_command(vite_deploy)(
            app, storage=None, storage_option=(), no_build=False, dry_run=True, no_delete=False, verbose=False
        )

    invoke.assert_called_once_with(config, False)


def test_cli_vite_deploy_skips_typegen_when_types_disabled(tmp_path: Path) -> None:
    deploy_config = DeployConfig(enabled=True, storage_backend="s3://bucket")
    app = _make_app(tmp_path, types=False)
    config = app.plugins.get(VitePlugin).config
    config.deploy = deploy_config
    config._executor_instance = FakeExecutor()

    with (
        patch("litestar_vite.cli._generate_schema_and_routes", return_value=False),
        patch("litestar_vite.cli._invoke_typegen_cli") as invoke,
        patch("litestar_vite.cli.ViteDeployer", FakeDeployer),
        patch("litestar_vite.cli.format_bytes", lambda *_: "0B"),
    ):
        _unwrap_command(vite_deploy)(
            app, storage=None, storage_option=(), no_build=False, dry_run=True, no_delete=False, verbose=False
        )

    invoke.assert_not_called()


def test_cli_vite_deploy_redacts_urls_and_forwards_include_sourcemaps(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    registered_opts = [opt for param in vite_deploy.params for opt in param.opts]
    assert "--include-sourcemaps" in registered_opts

    deploy_config = DeployConfig(enabled=True, storage_backend="s3://bucket")
    app = _make_app(tmp_path)
    config = app.plugins.get(VitePlugin).config
    config.deploy = deploy_config
    config._executor_instance = FakeExecutor()

    captured_configs: list[DeployConfig] = []

    class CapturingDeployer(FakeDeployer):
        def __init__(self, bundle_dir: Path, manifest_name: str, deploy_config: DeployConfig) -> None:
            super().__init__(bundle_dir, manifest_name, deploy_config)
            captured_configs.append(deploy_config)
            self.remote_path = f"{deploy_config.storage_backend}/remote"

    with (
        patch("litestar_vite.cli._run_vite_build"),
        patch("litestar_vite.cli.ViteDeployer", CapturingDeployer),
        patch("litestar_vite.cli.format_bytes", lambda *_: "0B"),
    ):
        _unwrap_command(vite_deploy)(
            app,
            storage="sftp://deploy:test-token-placeholder@assets.example.com/pub",
            storage_option=(),
            no_build=True,
            dry_run=True,
            no_delete=False,
            verbose=False,
            include_sourcemaps=True,
        )

    output = capsys.readouterr().out
    assert len(captured_configs) == 1
    assert captured_configs[0].include_sourcemaps is True
    assert "Storage: sftp://***:***@assets.example.com/pub" in output
    assert "Remote:   sftp://***:***@assets.example.com/pub/remote" in output
    assert "test-token-placeholder" not in output
    assert "deploy:" not in output


def test_cli_vite_init_runs_install_with_frontend_dir(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    env = LitestarEnv(app_path="app:app", app=app, cwd=tmp_path)
    ctx = SimpleNamespace(obj=env)
    fake_executor = FakeExecutor()
    app.plugins.get(VitePlugin).config._executor_instance = fake_executor

    with patch("litestar_vite.cli.generate_project", return_value=[tmp_path / "web/file.txt"]):
        _unwrap_command(vite_init)(
            ctx,
            template="react",
            vite_port=None,
            enable_ssr=None,
            asset_url=None,
            root_path=tmp_path,
            frontend_dir="web",
            bundle_path=None,
            resource_path=None,
            static_path=None,
            tailwind=False,
            enable_types=False,
            generate_zod=False,
            generate_client=False,
            overwrite=True,
            verbose=False,
            no_prompt=True,
            no_install=False,
        )

    # This assertion expects failure currently, as the code uses root_path
    assert fake_executor.installs[0] == tmp_path / "web"


def test_cli_print_recommended_config_with_frontend_dir(capsys: pytest.CaptureFixture[str]) -> None:
    _print_recommended_config("react", "src", "public", frontend_dir="web")
    output = capsys.readouterr().out
    assert 'root=Path(__file__).parent / "web"' in output


def test_cli_print_recommended_config_tanstack_includes_extra_commands(capsys: pytest.CaptureFixture[str]) -> None:
    _print_recommended_config("react-tanstack", "src", "public")
    output = capsys.readouterr().out
    assert "TypeGenConfig" in output
    assert "extra_commands" in output
    assert "tsr" in output
    assert "@tanstack/router-cli" in output


@pytest.mark.parametrize(
    ("marker_name", "marker_content"),
    [
        ("package.json", '{"name": "ws", "workspaces": ["web", "templates"]}'),
        ("package.json", '{"name": "ws", "workspaces": {"packages": ["web"]}}'),
        ("pnpm-workspace.yaml", "packages:\n  - web\n"),
        ("deno.json", '{"workspace": ["./web"]}'),
    ],
)
@pytest.mark.parametrize(
    ("executor", "expected_prefix"),
    [("node", []), ("pnpm", []), ("yarn", []), (None, []), ("bun", ["bun", "run"]), ("deno", ["deno", "run", "-A"])],
)
def test_cli_resolve_js_cli_finds_workspace_hoisted_binary(
    tmp_path: Path, marker_name: str, marker_content: str, executor: str | None, expected_prefix: list[str]
) -> None:
    ws_root = tmp_path / "src" / "js"
    web_dir = ws_root / "web"
    web_dir.mkdir(parents=True)
    (ws_root / marker_name).write_text(marker_content, encoding="utf-8")
    hoisted_bin = _make_local_bin(ws_root, "litestar-vite-typegen")

    assert _get_local_binary_cmd(web_dir, "litestar-vite-typegen") == [str(hoisted_bin)]
    assert _get_local_js_cli_cmd(web_dir, "litestar-vite-typegen") == [str(hoisted_bin)]
    assert _resolve_js_cli(web_dir, executor, "litestar-vite-typegen") == [*expected_prefix, str(hoisted_bin)]


def test_cli_resolve_js_cli_prefers_package_local_binary_over_hoisted(tmp_path: Path) -> None:
    ws_root = tmp_path / "src" / "js"
    web_dir = ws_root / "web"
    web_dir.mkdir(parents=True)
    (ws_root / "package.json").write_text('{"workspaces": ["web"]}', encoding="utf-8")
    _make_local_bin(ws_root, "litestar-vite-typegen")
    local_bin = _make_local_bin(web_dir, "litestar-vite-typegen")

    assert _resolve_js_cli(web_dir, "node", "litestar-vite-typegen") == [str(local_bin)]
    assert _resolve_js_cli(web_dir, "bun", "litestar-vite-typegen") == ["bun", "run", str(local_bin)]


@pytest.mark.parametrize("executor", ["bun", "deno"])
def test_cli_resolve_js_cli_does_not_cross_levels_when_local_bin_is_shell_shim(tmp_path: Path, executor: str) -> None:
    ws_root = tmp_path / "src" / "js"
    web_dir = ws_root / "web"
    web_dir.mkdir(parents=True)
    (ws_root / "package.json").write_text('{"workspaces": ["web"]}', encoding="utf-8")
    _make_local_bin(ws_root, "tool")
    local_shim = web_dir / "node_modules" / ".bin" / "tool"
    local_shim.parent.mkdir(parents=True, exist_ok=True)
    local_shim.write_text('#!/bin/sh\nexec node ../tool/bin.js "$@"\n', encoding="utf-8")

    assert _resolve_js_cli(web_dir, executor, "tool") is None


def test_cli_resolve_js_cli_stops_at_workspace_boundary(tmp_path: Path) -> None:
    _make_local_bin(tmp_path, "litestar-vite-typegen")
    ws_root = tmp_path / "workspace"
    web_dir = ws_root / "web"
    web_dir.mkdir(parents=True)
    (ws_root / "package.json").write_text('{"workspaces": ["web"]}', encoding="utf-8")

    assert _resolve_js_cli(web_dir, "node", "litestar-vite-typegen") is None
    assert _resolve_js_cli(web_dir, "bun", "litestar-vite-typegen") is None


def test_cli_resolve_js_cli_ignores_unrelated_parent_without_boundary(tmp_path: Path) -> None:
    _make_local_bin(tmp_path, "litestar-vite-typegen")
    web_dir = tmp_path / "web"
    web_dir.mkdir(parents=True)

    assert _resolve_js_cli(web_dir, "node", "litestar-vite-typegen") is None


def test_cli_invoke_typegen_and_extra_commands_use_workspace_hoisted_binaries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws_root = tmp_path / "src" / "js"
    web_dir = ws_root / "web"
    web_dir.mkdir(parents=True)
    (ws_root / "package.json").write_text('{"workspaces": ["web"]}', encoding="utf-8")
    typegen_bin = _make_local_bin(ws_root, "litestar-vite-typegen")
    tsr_bin = _make_local_bin(ws_root, "tsr")

    config = ViteConfig(
        paths=PathConfig(root=web_dir),
        runtime=RuntimeConfig(executor="bun"),
        types=TypeGenConfig(extra_commands=[["tsr", "generate"]]),
    )
    run = Mock(return_value=Mock(returncode=0))
    monkeypatch.setattr("litestar_vite.cli.subprocess.run", run)

    assert _run_extra_commands(config, verbose=False) is True
    _invoke_typegen_cli(config, verbose=False)

    assert run.call_count == 2
    assert run.call_args_list[0].args[0] == ["bun", "run", str(tsr_bin), "generate"]
    assert run.call_args_list[0].kwargs["cwd"] == web_dir
    assert run.call_args_list[1].args[0] == ["bun", "run", str(typegen_bin)]
    assert run.call_args_list[1].kwargs["cwd"] == web_dir


def test_cli_prepare_and_build_skips_install_when_workspace_node_modules_hoisted(tmp_path: Path) -> None:
    ws_root = tmp_path / "src" / "js"
    web_dir = ws_root / "web"
    web_dir.mkdir(parents=True)
    (ws_root / "package.json").write_text('{"workspaces": ["web"]}', encoding="utf-8")
    (ws_root / "node_modules").mkdir()

    fake_executor = FakeExecutor()
    config = ViteConfig(paths=PathConfig(root=web_dir), runtime=RuntimeConfig(set_environment=False), types=False)
    config._executor_instance = fake_executor

    _prepare_and_build(config, web_dir, Mock(), None, verbose=False)

    assert fake_executor.installs == []
    assert len(fake_executor.executes) == 1
    assert fake_executor.executes[0][1] == web_dir
