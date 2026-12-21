#!/usr/bin/env bash
# Single entrypoint for the e2e tests, used locally and in CI.
# All arguments are passed to pytest, e.g.:
#   ./run-e2e.sh -v
#   ./run-e2e.sh -k tracker --keep-cluster
#   ./run-e2e.sh --import-images
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")"

bin/install-tools.sh
export PATH="$PWD/.bin:$PATH"

# Never install into a virtualenv that happens to be active in the calling shell
unset VIRTUAL_ENV
poetry install --no-interaction --quiet

exec poetry run pytest "$@"
