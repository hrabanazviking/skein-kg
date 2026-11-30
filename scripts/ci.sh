#!/usr/bin/env bash
# Local CI for Skein: byte-compile + canonical test suite (tests/).
# One command:  bash scripts/ci.sh
set -euo pipefail
cd "$(dirname "$0")/.."
PY=.venv/bin/python
[ -x "$PY" ] || PY=python3
"$PY" -m compileall -q skein tests
"$PY" -m pytest tests/ -q
