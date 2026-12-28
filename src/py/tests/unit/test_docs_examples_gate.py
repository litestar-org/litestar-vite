"""Unit tests for the documentation code example verification gate."""

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest


@pytest.fixture
def repo_root() -> Path:
    """Return the absolute path to the repository root."""
    return Path(__file__).resolve().parent.parent.parent.parent.parent


def test_gate_fails_on_known_bad_fixture(repo_root: Path) -> None:
    """Verify that the gate fails on the seeded representative violation fixture.

    Ensures that the gate exits non-zero, outputs the docs-example prefix,
    identifies the fixture path, and emits diagnostics for each seeded error:
    missing onEvent in TypeScript, undefined websocket_listener in Python, and
    unaccepted enabled keyword argument on TypeGenConfig.
    """
    gate_script = repo_root / "tools" / "check_docs_examples.py"
    fixture_path = repo_root / "tools" / "docs_examples" / "fixtures" / "known_bad.rst"

    result = subprocess.run(
        [sys.executable, str(gate_script), "--paths", str(fixture_path)],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )

    combined_output = result.stdout + "\n" + result.stderr

    assert result.returncode != 0, f"Expected non-zero exit, got {result.returncode}.\nOutput:\n{combined_output}"
    assert "docs-example:" in combined_output
    assert "tools/docs_examples/fixtures/known_bad.rst" in combined_output
    if _is_strict_env() or _has_local_tsc(repo_root):
        assert "onEvent" in combined_output
    assert "websocket_listener" in combined_output
    assert "enabled" in combined_output


@pytest.mark.parametrize(
    ("strict_value", "expect_diagnostic"), [(None, False), ("0", False), ("1", True), ("true", True)]
)
def test_typescript_check_missing_compiler_behavior(
    tmp_path: Path, repo_root: Path, monkeypatch: pytest.MonkeyPatch, strict_value: str | None, expect_diagnostic: bool
) -> None:
    """Verify TypeScript verification skips cleanly without node_modules unless strict mode is enabled."""
    gate_module = _load_gate_module(repo_root)
    if strict_value is None:
        monkeypatch.delenv("DOCS_EXAMPLES_STRICT", raising=False)
    else:
        monkeypatch.setenv("DOCS_EXAMPLES_STRICT", strict_value)

    block = gate_module.CodeBlock(
        rst_path=Path("docs/example.md"), first_body_line=10, lang="ts", code="const value: number = 1;\n"
    )
    diagnostics = gate_module.check_typescript_blocks([block], tmp_path / "work", tmp_path)

    if expect_diagnostic:
        assert len(diagnostics) == 1
        assert "TypeScript compiler unavailable" in diagnostics[0].message
        assert "npm ci" in diagnostics[0].message
    else:
        assert diagnostics == []


def test_gate_passes_on_docs_tree(repo_root: Path) -> None:
    """Verify that the full documentation tree passes the verification gate."""
    gate_script = repo_root / "tools" / "check_docs_examples.py"

    result = subprocess.run(
        [sys.executable, str(gate_script), "--paths", "docs"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, (
        f"Expected docs tree to pass with 0 exit code, got {result.returncode}.\nOutput:\n{result.stdout}\n{result.stderr}"
    )


def test_skip_marker_is_honored(tmp_path: Path, repo_root: Path) -> None:
    """Verify that .. docs-example: skip and <!-- docs-example: skip --> exclude partial snippets."""
    gate_script = repo_root / "tools" / "check_docs_examples.py"
    rst_file = tmp_path / "test_skip.rst"
    rst_file.write_text(
        "Test Document\n"
        "=============\n\n"
        ".. docs-example: skip\n"
        ".. code-block:: python\n\n"
        "   @websocket_listener('/ws')\n"
        "   def handle_ws() -> None:\n"
        "       pass\n\n"
        ".. docs-example: skip\n"
        ".. code-block:: typescript\n\n"
        "   import { createEventStream } from 'litestar-vite-plugin/helpers'\n"
        "   const stream = createEventStream({ url: '/x' })\n",
        encoding="utf-8",
    )
    md_file = tmp_path / "test_skip.md"
    md_file.write_text(
        "# Test Document\n\n"
        "<!-- docs-example: skip -->\n"
        "```python\n"
        "@websocket_listener('/ws')\n"
        "def handle_ws() -> None:\n"
        "    pass\n"
        "```\n",
        encoding="utf-8",
    )

    result = subprocess.run(
        [sys.executable, str(gate_script), "--paths", str(rst_file), str(md_file)],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, (
        f"Expected gate to pass on skipped blocks, got {result.returncode}.\nOutput:\n{result.stdout}\n{result.stderr}"
    )


def _has_local_tsc(repo_root: Path) -> bool:
    return shutil.which("node") is not None and (repo_root / "node_modules" / "typescript" / "bin" / "tsc").is_file()


def _is_strict_env() -> bool:
    return os.getenv("DOCS_EXAMPLES_STRICT", "").strip().lower() in {"1", "true", "yes", "on"}


def _load_gate_module(repo_root: Path) -> Any:
    gate_script = repo_root / "tools" / "check_docs_examples.py"
    spec = importlib.util.spec_from_file_location("_check_docs_examples", gate_script)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module
