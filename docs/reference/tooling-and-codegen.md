# Tooling, Codegen, Deploy & Doctor Reference

API reference for `litestar_vite.codegen`, `litestar_vite.scaffolding`, `litestar_vite.doctor`, and `litestar_vite.deploy`.

---

## Unified Asset & Schema Export

::: litestar_vite.codegen.ExportResult
    options:
      heading_level: 4

::: litestar_vite.codegen.export_integration_assets
    options:
      heading_level: 4

::: litestar_vite.codegen.typegen_outputs_requested
    options:
      heading_level: 4

## Route names

Give frontend-facing handlers explicit, unique Litestar `name=` values for stable route lookup. If two distinct handlers resolve to the same generated name, generation reports their methods and paths and leaves existing artifacts intact. Resolve the collision by naming the conflicting handlers before regenerating. A handler registered on multiple paths keeps its generated aliases. The generated TypeScript supports `strict` and `noUncheckedIndexedAccess`.

::: litestar_vite.codegen.encode_deterministic_json
    options:
      heading_level: 4

::: litestar_vite.codegen.strip_timestamp_for_comparison
    options:
      heading_level: 4

::: litestar_vite.codegen.write_if_changed
    options:
      heading_level: 4

---

## Route & Inertia Page Metadata Extraction

::: litestar_vite.codegen.RouteMetadata
    options:
      heading_level: 4

::: litestar_vite.codegen.RouteNameCollisionError
    options:
      heading_level: 4

::: litestar_vite.codegen.extract_route_metadata
    options:
      heading_level: 4

::: litestar_vite.codegen.generate_routes_json
    options:
      heading_level: 4

::: litestar_vite.codegen.generate_routes_ts
    options:
      heading_level: 4

::: litestar_vite.codegen.InertiaPageMetadata
    options:
      heading_level: 4

::: litestar_vite.codegen.extract_inertia_pages
    options:
      heading_level: 4

::: litestar_vite.codegen.generate_inertia_pages_json
    options:
      heading_level: 4

---

## AsyncAPI Normalization & Export

::: litestar_vite.codegen.ASYNCAPI_DOCS_DEFAULT_PATH
    options:
      heading_level: 4

::: litestar_vite.codegen.asyncapi_docs_paths
    options:
      heading_level: 4

::: litestar_vite.codegen.find_asyncapi_plugin
    options:
      heading_level: 4

::: litestar_vite.codegen.resolve_asyncapi_document
    options:
      heading_level: 4

::: litestar_vite.codegen.normalize_asyncapi_document
    options:
      heading_level: 4

::: litestar_vite.codegen.export_asyncapi
    options:
      heading_level: 4

::: litestar_vite.codegen.ChannelKeyAllocator
    options:
      heading_level: 4

::: litestar_vite.codegen.channel_key_base
    options:
      heading_level: 4

::: litestar_vite.codegen.extract_ws_server_url
    options:
      heading_level: 4

---

## Project Scaffolding

::: litestar_vite.scaffolding.FrameworkTemplate
    options:
      heading_level: 4

::: litestar_vite.scaffolding.TemplateContext
    options:
      heading_level: 4

::: litestar_vite.scaffolding.get_available_templates
    options:
      heading_level: 4

::: litestar_vite.scaffolding.generate_project
    options:
      heading_level: 4

---

## Diagnostics (`litestar_vite.doctor`) & CDN Deploy

::: litestar_vite.doctor.ViteDoctor
    options:
      heading_level: 4

::: litestar_vite.doctor.DoctorIssue
    options:
      heading_level: 4

::: litestar_vite.deploy.ViteDeployer
    options:
      heading_level: 4

::: litestar_vite.deploy.FileInfo
    options:
      heading_level: 4

::: litestar_vite.deploy.SyncPlan
    options:
      heading_level: 4

::: litestar_vite.deploy.SyncResult
    options:
      heading_level: 4
