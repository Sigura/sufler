#!/usr/bin/env bash
# The one check command: lint, types, the TypeScript build and the scenario tests.
set -euo pipefail
cd "$(dirname "$0")/.."

for tool in uv npm; do
    command -v "$tool" >/dev/null || { echo "check.sh needs '$tool' on PATH"; exit 1; }
done

echo "== python: lint and format"
uv run ruff check .
uv run ruff format --check .
echo "== python: types"
uv run mypy
echo "== typescript: page"
[[ -d node_modules ]] || npm install --no-audit --no-fund
npm run --silent build
echo "== scenarios (with the pdf extra: the PDF tests convert real files)"
uv run --extra pdf pytest -q
echo "== speech service: lint, types, tests (without the models)"
(cd speech && uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest -q)
echo "check.sh: all passed"
