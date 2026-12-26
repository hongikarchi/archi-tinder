#!/usr/bin/env bash
# Rehearsal only: throw the source servers away and fill new ones with made-up data.
#   ./make-data.sh [scale of archi_data, 1 = production's row counts] [number of photos]
set -euo pipefail
cd "$(dirname "$0")"
export MSYS_NO_PATHCONV=1
C="docker compose --env-file rehearsal.env"
$C --profile api rm -sfv api source-db source-files
$C up -d --wait source-db source-files redis tools
$C exec -T -e PGPASSWORD=local tools psql -qX -v ON_ERROR_STOP=1 postgresql://postgres@source-db/postgres -f source_init.sql </dev/null
$C exec -T tools python3 make_archi_data.py --env rehearsal.env --scale "${1:-1}" </dev/null &
$C --profile data run --rm -T -e PHOTOS="${2:-1500}" data </dev/null &
wait %1
wait %2
echo 'source is ready'
