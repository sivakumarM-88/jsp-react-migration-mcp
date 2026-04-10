"""Minimal TSX project skeleton inside ``output/``.

On first run, ``ensure_output_project`` writes a ``package.json`` and a
``tsconfig.json`` into ``output/.validator-project/`` so that ``npx tsc``
and ``npx eslint`` have a sensible config to work against. We keep it
under a hidden subfolder so generated TSX isn't polluted.

The project is intentionally **read-only config, no dependencies**:
both tsc and eslint are invoked through ``npx --yes`` which will fetch
them on demand. This avoids the corporate-laptop pain of ``npm install``
needing network access to a private registry.
"""
from __future__ import annotations

import json
from pathlib import Path


PROJECT_SUBDIR = ".validator-project"


_TSCONFIG: dict[str, object] = {
    "compilerOptions": {
        "target": "ES2020",
        "module": "ESNext",
        "moduleResolution": "Node",
        "jsx": "react-jsx",
        "strict": True,
        "esModuleInterop": True,
        "skipLibCheck": True,
        "allowSyntheticDefaultImports": True,
        "resolveJsonModule": True,
        "isolatedModules": True,
        "forceConsistentCasingInFileNames": True,
        "noEmit": True,
        "allowImportingTsExtensions": False,
        "lib": ["ES2020", "DOM", "DOM.Iterable"],
        "types": [],
        "baseUrl": "..",
        "paths": {"*": ["*"]},
    },
    "include": ["../**/*.tsx", "../**/*.ts"],
    "exclude": ["node_modules", ".validator-project"],
}


_PACKAGE_JSON: dict[str, object] = {
    "name": "migration-output",
    "private": True,
    "version": "0.0.0",
    "description": "Auto-generated sandbox for tsc/eslint validation.",
    "type": "module",
}


_ESLINT_CONFIG: str = """\
// Flat ESLint config for the migration output sandbox.
// Intentionally lenient: we want lint signal, not policy.
export default [
  {
    files: ["../**/*.tsx", "../**/*.ts"],
    languageOptions: {
      ecmaVersion: 2022,
      sourceType: "module",
      parserOptions: {
        ecmaFeatures: { jsx: true },
      },
    },
    rules: {
      "no-unused-vars": "warn",
      "no-undef": "off",
      "no-empty": "warn",
    },
  },
];
"""


def ensure_output_project(output_root: Path) -> Path:
    """Create (idempotently) the validator project skeleton.

    Returns the path to the project directory — callers pass it as ``cwd``
    to ``subprocess`` so tsc/eslint pick up the config automatically.
    """
    project_dir = output_root / PROJECT_SUBDIR
    project_dir.mkdir(parents=True, exist_ok=True)

    tsconfig = project_dir / "tsconfig.json"
    if not tsconfig.exists():
        tsconfig.write_text(json.dumps(_TSCONFIG, indent=2), encoding="utf-8")

    pkg = project_dir / "package.json"
    if not pkg.exists():
        pkg.write_text(json.dumps(_PACKAGE_JSON, indent=2), encoding="utf-8")

    eslint_cfg = project_dir / "eslint.config.mjs"
    if not eslint_cfg.exists():
        eslint_cfg.write_text(_ESLINT_CONFIG, encoding="utf-8")

    return project_dir
