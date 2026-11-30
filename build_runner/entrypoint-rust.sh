#!/bin/bash
# build_runner/entrypoint-rust.sh: build_runner/entrypoint.sh for the Rust server `nbstool-be`.
# Differences on purpose:
#   - no `printenv`: it would write every secret to the container log.
#   - no `flask db upgrade`: the Rust server changes no schema; migrations stay a manual step.
#   - the binary is PID 1 (exec): it gets SIGTERM and finishes open requests.
set -euo pipefail

export PORT="${PORT:-8080}"
export NBSTOOL_HOME="${NBSTOOL_HOME:-/app}"

# generated-file/, Uploaded-File/, temp_file/ are relative paths under NBSTOOL_HOME.
cd "$NBSTOOL_HOME"

exec /usr/local/bin/nbstool-be "$@"
