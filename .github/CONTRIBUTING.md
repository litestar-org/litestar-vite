# Contributing to Litestar Vite

Contributions to both the Python package (`litestar-vite`) and the TypeScript Vite plugin (`litestar-vite-plugin`) are welcome. See the full [Contributing and Development Guide](https://github.com/litestar-org/litestar-vite/blob/main/docs/reference/contributing.md) for environment setup, examples, and architectural conventions.

## Quick Setup

Install Python 3.11+ with [`uv`](https://docs.astral.sh/uv/) and Node.js 22.12+ with `npm`, then run:

```bash
make install
make build
```

## Checks Before Opening a Pull Request

- Format Python and TypeScript files: `make fix`
- Run static checks (`ruff`, `zuban`, `slotscheck`, `oxlint`, `oxfmt`, and docs example checks): `make check`
- Run Python tests: `uv run pytest`
- Run TypeScript tests: `npm test`
- Build and verify the documentation site: `uv sync --group doc && make docs`

## Commits and Releases

- Follow [Conventional Commits](https://www.conventionalcommits.org) for commit messages and pull request titles, and sign commits with `git commit -S`.
- Release preparation runs `make release bump=major|minor|patch` (this updates version files, lockfiles, and build artifacts without creating a commit or tag).
- Contributions follow the [Litestar Code of Conduct](https://github.com/litestar-org/.github/blob/main/CODE_OF_CONDUCT.md) and [Litestar AI Policy](https://github.com/litestar-org/.github/blob/main/AI_POLICY.md).

## Documentation Structure

- `zensical.toml` owns site navigation, theme options, search, and Markdown extensions.
- `docs/stylesheets/extra.css` owns custom site styling.
- `docs/assets/logo.svg` and `docs/assets/favicon.svg` define the brand logo and favicon.
- `tools/docs/generate_cli_docs.py` and `tools/docs/generate_ts_docs.py` generate CLI and TypeScript reference pages.
