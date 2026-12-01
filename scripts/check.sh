#!/usr/bin/env bash
# The quality gate: one command for people, agents and CI. Every tool runs from uv.lock
# (`--locked`), so the versions cannot differ between a laptop and the CI runner.
set -euo pipefail
cd "$(dirname "$0")/.."

# Lock file, ruff (lint incl. complexity), ruff format, ty, markdown (rumdl), file hygiene.
# `protect-main` is skipped here: it guards commits, not the state of a checkout.
SKIP="${SKIP:+$SKIP,}protect-main" uv run --locked pre-commit run --all-files

# Unit and simulation tests (hardware tests are deselected in pyproject.toml), with a
# coverage floor. Writes coverage.xml for CI.
uv run --locked pytest --cov=ussolid_dbs --cov-report=term-missing --cov-report=xml --cov-fail-under=90
