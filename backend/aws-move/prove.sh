#!/usr/bin/env bash
# Rehearsal only: the three proofs side by side, on an empty target (reset-target.sh). Output in prove-*.log on /work.
set -euo pipefail
cd "$(dirname "$0")"
export MSYS_NO_PATHCONV=1
C="docker compose --env-file rehearsal.env"
$C exec -T tools python3 db_init.py --env rehearsal.env target </dev/null
for part in archi_data user_data photos; do
    $C exec -T tools sh -c "python3 prove.py --env rehearsal.env $part >/work/prove-$part.log 2>&1" </dev/null &
done
failed=0
for job in 1 2 3; do wait "%$job" || failed=1; done
$C exec -T tools sh -c 'tail -n 1 /work/prove-*.log' </dev/null
exit $failed
