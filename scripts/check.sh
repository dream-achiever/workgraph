#!/bin/sh
# Every quality gate, run on this machine at no cost (ADR-0090: workgraph
# uses nothing that costs money, so there is no hosted CI).
#
#   scripts/check.sh          all gates (what the removed GitHub Actions CI ran)
#   scripts/check.sh --quick  lint, types, import contracts and tests only (no docs, no pre-commit)
#
# `workgraph agents evolve` reads the `uv run ruff check|mypy|pytest` lines
# below to probe this repo the same way (probes.ci_commands).
set -eu
cd "$(git rev-parse --show-toplevel)"

QUICK=0
[ "${1:-}" = "--quick" ] && QUICK=1

step() { printf '\n==> %s\n' "$1"; }

step "uv sync --frozen"
uv sync --frozen --quiet
step "ruff"
uv run ruff check src tests
step "black"
uv run black --check src tests
step "mypy"
uv run mypy
step "R28: no resolved paths baked into persisted state"
uv run python3 scripts/check_persisted_path_resolve.py
step "R30: every external binary is documented"
uv run python3 scripts/check_external_binary_deps.py
step "import-linter: layers, feature independence, no package cycles (ADR-0105)"
uv run lint-imports
uv run python3 scripts/import_contracts.py --check
step "pytest (parallel: one worker per core; real-launchd tests left for the next step)"
uv run pytest -n auto --dist loadgroup -m "not launchd" --cov --cov-report= --cov-fail-under=0
# launchd starts these daemons as ProcessType=Background: while every core runs
# the parallel tests macOS starves them past the tests' waits, so they run
# alone, adding their coverage; the 90% floor applies to both runs together.
step "pytest (real LaunchAgent tests, alone)"
uv run pytest -m launchd --cov --cov-append --cov-report=term-missing

if [ "$QUICK" -eq 0 ]; then
    step "mkdocs (strict)"
    uv run mkdocs build --strict
    # ruff, black, mypy, R28 and R30 already ran above in the project venv;
    # skip their pre-commit copies (pre-commit's ruff would also --fix files).
    step "pre-commit (all files, the hooks not run above)"
    SKIP=ruff,black,mypy,check-persisted-path-resolve,check-external-binary-deps \
        uv run pre-commit run --all-files
fi

printf '\nall checks passed\n'
