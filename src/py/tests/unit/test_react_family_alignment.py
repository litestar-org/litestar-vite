import json
from pathlib import Path
from typing import cast

from litestar_vite.scaffolding.templates import CURRENT_NPM_VERSION_RANGES as V

ROOT = Path(__file__).resolve().parents[4]
EXAMPLES_ROOT = ROOT / "examples"
TEMPLATE_ROOT = ROOT / "src" / "py" / "litestar_vite" / "templates"


def _load_json(path: Path) -> dict[str, object]:
    return cast("dict[str, object]", json.loads(path.read_text()))


def test_react_spa_entrypoints_match_current_vite_bootstrap() -> None:
    example_main = (EXAMPLES_ROOT / "react" / "src" / "main.tsx").read_text()
    template_main = (TEMPLATE_ROOT / "react" / "src" / "main.tsx.j2").read_text()

    for text in (example_main, template_main):
        assert 'import App from "./App.tsx"' in text
        assert 'const root = document.getElementById("root")' in text
        assert 'throw new Error("Root element #root not found")' in text
        assert "createRoot(root).render(" in text
        assert "StrictMode" in text


def test_react_inertia_bootstrap_matches_current_adapter_shape() -> None:
    hybrid_main = (EXAMPLES_ROOT / "react-inertia" / "resources" / "main.tsx").read_text()
    jinja_main = (EXAMPLES_ROOT / "react-inertia-jinja" / "resources" / "main.tsx").read_text()
    template_main = (TEMPLATE_ROOT / "react-inertia" / "resources" / "main.tsx.j2").read_text()
    template_ssr = (TEMPLATE_ROOT / "react-inertia" / "resources" / "ssr.tsx.j2").read_text()

    for text in (hybrid_main, jinja_main):
        assert "StrictMode" not in text
        assert "defaults: {" in text
        assert 'import { csrfHeaders } from "litestar-vite-plugin/helpers"' in text
        assert "visitOptions: (_href, options) => ({" in text
        assert "headers: csrfHeaders(options.headers ?? {})," in text
        assert "future: {" not in text
        assert "useScriptElementForInitialPage: true" not in text
        assert "resolve: (name) =>" in text
        assert "resolvePageComponent" in text
        assert ").default" not in text
        assert "import.meta.glob<{ default: ComponentType }>" in text
        assert "createRoot(el).render(<App {...props} />)" in text
        assert "axios" not in text

    assert "StrictMode" not in template_main
    assert "Inertia v2" in template_main
    assert "Inertia v3" in template_main
    assert "defaults to the script-element bootstrap" in template_main
    assert "use_script_element=False" in template_main
    assert "use_script_element=True" not in template_main
    assert "useScriptElementForInitialPage: true" in template_main
    assert "cookie_httponly=True" in template_main
    assert "defaults: {" in template_main
    assert 'import { csrfHeaders } from "litestar-vite-plugin/helpers";' in template_main
    assert "visitOptions: (_href, options) => ({" in template_main
    assert "headers: csrfHeaders(options.headers ?? {})," in template_main
    assert "resolve: (name) =>" in template_main
    assert "resolvePageComponent" in template_main
    assert ").default" not in template_main
    assert "import.meta.glob<{ default: ComponentType }>" in template_main
    assert "createRoot(el).render(<App {...props} />);" in template_main
    assert "Inertia v2" in template_ssr
    assert "Inertia v3" in template_ssr
    assert "defaults to the script-element bootstrap" in template_ssr
    assert "use_script_element=False" in template_ssr
    assert "use_script_element=True" not in template_ssr
    assert "resolve: (name) =>" in template_ssr
    assert "resolvePageComponent" in template_ssr
    assert ").default" not in template_ssr


def test_react_family_examples_pin_current_stable_versions() -> None:
    react_package = _load_json(EXAMPLES_ROOT / "react" / "package.json")
    react_inertia_package = _load_json(EXAMPLES_ROOT / "react-inertia" / "package.json")
    react_inertia_jinja_package = _load_json(EXAMPLES_ROOT / "react-inertia-jinja" / "package.json")

    assert react_package["dependencies"] == {
        "react": V["react"],
        "react-dom": V["react-dom"],
        "react-router-dom": V["react-router-dom"],
    }
    assert react_package["devDependencies"] == {
        "@vitejs/plugin-react": V["@vitejs/plugin-react"],
        "@types/react": V["@types/react"],
        "@types/react-dom": V["@types/react-dom"],
        "@tailwindcss/vite": V["@tailwindcss/vite"],
        "tailwindcss": V["tailwindcss"],
        "typescript": V["typescript"],
        "litestar-vite-plugin": "file:../..",
        "vite": V["vite"],
        "@hey-api/openapi-ts": V["@hey-api/openapi-ts"],
    }

    for package in (react_inertia_package, react_inertia_jinja_package):
        assert package["dependencies"] == {
            "@inertiajs/react": V["@inertiajs/react"],
            "react": V["react"],
            "react-dom": V["react-dom"],
            "zod": V["zod"],
        }
        assert package["devDependencies"] == {
            "@types/react": V["@types/react"],
            "@types/react-dom": V["@types/react-dom"],
            "@vitejs/plugin-react": V["@vitejs/plugin-react"],
            "@tailwindcss/vite": V["@tailwindcss/vite"],
            "tailwindcss": V["tailwindcss"],
            "litestar-vite-plugin": "file:../..",
            "typescript": V["typescript"],
            "vite": V["vite"],
            "@hey-api/openapi-ts": V["@hey-api/openapi-ts"],
        }

    assert react_inertia_package["name"] == "react-inertia"
    assert react_inertia_jinja_package["name"] == "react-inertia-jinja"


def test_react_inertia_template_package_pins_current_stable_versions() -> None:
    text = (TEMPLATE_ROOT / "react-inertia" / "package.json.j2").read_text()

    expected_fragments = (
        '"{{ dep }}": "{{ package_version(dep) }}"',
        '"zod": "{{ package_version(\'zod\') }}"',
        '"@tailwindcss/vite": "{{ package_version(\'@tailwindcss/vite\') }}"',
        '"tailwindcss": "{{ package_version(\'tailwindcss\') }}"',
        '"@hey-api/openapi-ts": "{{ package_version(\'@hey-api/openapi-ts\') }}"',
        '"litestar-vite-plugin": "{{ package_version(\'litestar-vite-plugin\') }}"',
    )

    for fragment in expected_fragments:
        assert fragment in text

    assert '"axios": "{{ package_version(\'axios\') }}"' not in text
    assert '"latest"' not in text


def test_react_inertia_jinja_example_uses_script_element_config() -> None:
    hybrid_app_text = (EXAMPLES_ROOT / "react-inertia" / "app.py").read_text()
    app_text = (EXAMPLES_ROOT / "react-inertia-jinja" / "app.py").read_text()

    assert "~37% smaller" not in hybrid_app_text
    assert "Inertia v2" in hybrid_app_text
    assert "Inertia v3" in hybrid_app_text
    assert "use_script_element=True" not in hybrid_app_text
    assert "use_script_element=False" in hybrid_app_text
    assert "use_script_element=True" not in app_text
    assert "use_script_element=False" in app_text
    assert "Inertia v2" in app_text
    assert "Inertia v3" in app_text
    assert "{{ page | tojson | e }}" not in app_text
