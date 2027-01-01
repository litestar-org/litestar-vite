<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/litestar-org/litestar-vite/main/docs/assets/banner-inline-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/litestar-org/litestar-vite/main/docs/assets/banner-inline-light.svg">
  <img alt="Litestar Vite" src="https://raw.githubusercontent.com/litestar-org/litestar-vite/main/docs/assets/banner-inline-light.svg" width="520">
</picture>

<p><strong>Connect Litestar to Vite, Inertia.js, SSR, islands, and generated TypeScript types.</strong></p>

[![PyPI](https://img.shields.io/pypi/v/litestar-vite?style=flat-square&color=1d4ed8)](https://pypi.org/project/litestar-vite/)
[![npm](https://img.shields.io/npm/v/litestar-vite-plugin?style=flat-square&color=1d4ed8)](https://www.npmjs.com/package/litestar-vite-plugin)
[![Python](https://img.shields.io/pypi/pyversions/litestar-vite?style=flat-square&color=1d4ed8)](https://pypi.org/project/litestar-vite/)
[![License](https://img.shields.io/badge/license-MIT-1d4ed8?style=flat-square)](https://github.com/litestar-org/litestar-vite/blob/main/LICENSE)
[![Docs](https://img.shields.io/badge/docs-litestar--vite-1d4ed8?style=flat-square)](https://litestar-org.github.io/litestar-vite/)

[Documentation](https://litestar-org.github.io/litestar-vite/) · [Getting Started](https://litestar-org.github.io/litestar-vite/getting-started/) · [Inertia.js](https://litestar-org.github.io/litestar-vite/frameworks/inertia/) · [Examples](https://github.com/litestar-org/litestar-vite/tree/main/examples) · [Discord](https://discord.gg/litestar)

</div>

**Litestar Vite** runs [Litestar](https://litestar.dev) and [Vite](https://vite.dev) on one port during development and serves hashed asset bundles in production. It supports React, Vue, Svelte, Angular, HTMX, Jinja2, Inertia.js, Astro, Nuxt, and SvelteKit, with automatic TypeScript types generated from your Python backend.

## Quickstart

Install the plugin with its default HTTP client extra:

```bash
uv add "litestar-vite[httpx]"
```

Register `VitePlugin` in `app.py`:

```python
from litestar import Litestar
from litestar_vite import VitePlugin

app = Litestar(plugins=[VitePlugin()])
```

Scaffold a frontend, install its packages, and start both servers on port 8000:

```bash
litestar assets init --template react-inertia
litestar assets install
litestar run --reload
```

Available templates: `react`, `vue`, `svelte`, `angular`, `angular-cli`, `react-inertia`, `vue-inertia`, `svelte-inertia`, `htmx`, `astro`, `nuxt`, and `sveltekit`.

For production builds that only serve pre-built assets, install `litestar-vite` with no extras. Add `cli` (`litestar-vite[httpx,cli]`) if you are not installing `litestar[standard]` or `litestar[cli]`. If you are adding this to an existing Vite project, install `litestar-vite-plugin` as a dev dependency and see the [installation guide](https://litestar-org.github.io/litestar-vite/getting-started/).

## Features

- Run Litestar and Vite on a single port in development, with HMR and no CORS setup.
- Build SPAs, Inertia.js apps, Jinja2 templates with islands and HTMX, or Astro, Nuxt, and SvelteKit apps.
- Return Python models directly to React, Vue, or Svelte pages with Inertia.js and optional SSR.
- Generate TypeScript SDKs, typed route helpers, page props, and realtime channel types from your backend.
- Serve hashed, cached production assets with subresource integrity, or upload them with `litestar assets deploy`.

## Documentation

- [Getting Started](https://litestar-org.github.io/litestar-vite/getting-started/)
- [Operating Modes](https://litestar-org.github.io/litestar-vite/learn/operating-modes/)
- [Inertia.js Guide](https://litestar-org.github.io/litestar-vite/frameworks/inertia/)
- [Type Generation and Realtime](https://litestar-org.github.io/litestar-vite/typegen/)
- [API and CLI Reference](https://litestar-org.github.io/litestar-vite/reference/)
- [Example Applications](https://github.com/litestar-org/litestar-vite/tree/main/examples)

Requires Python 3.11+, Litestar 2.25+, Node.js 22.12+, and Vite 7 or 8.

## Contributing and License

Contributions are welcome. See the [Contributing Guide](https://github.com/litestar-org/litestar-vite/blob/main/docs/reference/contributing.md) for local setup and checks. Licensed under the [MIT License](https://github.com/litestar-org/litestar-vite/blob/main/LICENSE).
