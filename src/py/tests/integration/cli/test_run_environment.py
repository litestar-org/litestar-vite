"""CLI integration for the backend bind exported to Vite sidecars."""

import importlib
import os
import textwrap
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from click.testing import CliRunner
from litestar.cli._utils import LitestarGroup  # pyright: ignore[reportPrivateImportUsage]
from litestar.serialization import decode_json

from tests.integration.cli.conftest import CreateAppFileFixture

_CLEARED_ENV_VARS = (
    "APP_URL",
    "LITESTAR_HOST",
    "LITESTAR_PORT",
    "PORT",
    "HOST",
    "VITE_PORT",
    "NUXT_PORT",
    "NITRO_PORT",
    "LITESTAR_SSL_CERT_PATH",
    "LITESTAR_SSL_KEY_PATH",
    "GRANIAN_SSL_CERTIFICATE",
    "GRANIAN_SSL_KEYFILE",
    "LITESTAR_CREATE_SELF_SIGNED_CERT",
)


@pytest.mark.parametrize(
    ("server", "tls_flag"),
    [("uvicorn", None), ("uvicorn", "--ssl-certfile"), ("granian", None), ("granian", "--ssl-certificate")],
)
def test_run_command_exports_effective_bind_for_vite(
    server: str,
    tls_flag: str | None,
    runner: CliRunner,
    create_app_file: CreateAppFileFixture,
    root_command: LitestarGroup,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Both Litestar run providers expose the same effective bind and scheme to Vite."""
    for name in _CLEARED_ENV_VARS:
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name, raising=False)
    granian_import = "from litestar_granian import GranianPlugin" if server == "granian" else ""
    plugin_list = "[vite, GranianPlugin()]" if server == "granian" else "[vite]"
    app_file = create_app_file(
        f"{server}_{'tls' if tls_flag else 'http'}_run_app.py",
        content=textwrap.dedent(
            f"""
            from pathlib import Path

            from litestar import Litestar
            from litestar_vite import PathConfig, RuntimeConfig, ViteConfig, VitePlugin
            {granian_import}

            vite = VitePlugin(
                config=ViteConfig(
                    paths=PathConfig(root=Path(__file__).parent),
                    runtime=RuntimeConfig(dev_mode=False, start_dev_server=False),
                )
            )
            app = Litestar(plugins={plugin_list})
            """
        ),
    )
    cli_args = ["--app", f"{app_file.stem}:app", "run", "--host", "0.0.0.0", "--port", "9123"]
    if tls_flag is not None:
        cert_file = tmp_path / "cert.pem"
        key_file = tmp_path / "key.pem"
        cert_file.write_text("dummy cert", encoding="utf-8")
        key_file.write_text("dummy key", encoding="utf-8")
        cli_args.extend([tls_flag, str(cert_file), "--ssl-keyfile", str(key_file)])

    captured: dict[str, Any] = {}

    def capture_bind(*_: object, **__: object) -> None:
        captured["host"] = os.environ["LITESTAR_HOST"]
        captured["port"] = os.environ["LITESTAR_PORT"]
        captured["app_url"] = os.environ["APP_URL"]
        bridge_path = Path(os.environ["LITESTAR_VITE_CONFIG_PATH"])
        captured["bridge"] = decode_json(bridge_path.read_bytes())

    if server == "granian":
        granian_cli = importlib.import_module("litestar_granian.cli")
        supervisor = "GranianSupervisor" if hasattr(granian_cli, "GranianSupervisor") else "_GranianSupervisor"
        patch_target = f"litestar_granian.cli.{supervisor}.run"
    else:
        patch_target = "uvicorn.run"
    with patch(patch_target, side_effect=capture_bind) as run_server:
        result = runner.invoke(root_command, cli_args)

    expected_scheme = "https" if tls_flag is not None else "http"
    expected_app_url = f"{expected_scheme}://localhost:9123"
    assert result.exit_code == 0, result.output
    run_server.assert_called_once()
    assert captured["host"] == "0.0.0.0"
    assert captured["port"] == "9123"
    assert captured["app_url"] == expected_app_url
    assert captured["bridge"]["appUrl"] == expected_app_url
    assert captured["bridge"]["litestarPort"] == 9123
