#!/bin/sh
set -eu
exec /bin/sh "$(dirname "$0")/mac/run.sh" "rollback" "$@"
