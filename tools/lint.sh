#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Format and lint checks, as in CI: tools/lint.sh [--fix]
# Needs: pip install clang-format==19.1.6 ruff==0.14.10 mypy==1.19.1 shellcheck-py==0.11.0.1
set -euo pipefail
cd "$(dirname "$0")/.."

mode=(--dry-run -Werror)
[[ ${1:-} == --fix ]] && mode=(-i)
# The designs in tests/vitis_design, tests/forms and tests/settings are in other styles on purpose.
find src tests \( -path tests/vitis_design -o -path tests/forms -o -path tests/settings \) -prune -o \( -name '*.h' -o -name '*.hpp' -o -name '*.cpp' \) -print0 |
    xargs -0 clang-format "${mode[@]}"
ruff check --line-length 100 src tests
mypy --strict src/*.py
shellcheck tools/*.sh
echo "lint: ok"
