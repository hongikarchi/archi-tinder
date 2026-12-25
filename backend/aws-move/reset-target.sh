#!/usr/bin/env bash
# Rehearsal only: throw the target servers away and start empty ones, with the two buckets that are made by hand on AWS.
# Also drops what an earlier run's way back left on the source: user_data_back and archi_data_back.
set -euo pipefail
cd "$(dirname "$0")"
export MSYS_NO_PATHCONV=1
C="docker compose --env-file rehearsal.env"
$C --profile api rm -sfv api target-db target-files
$C up -d --wait source-db source-files target-db target-files redis tools
for try in {1..60}; do   # the store needs a few seconds before it answers
    if printf 's3.bucket.create -name move-avatars\ns3.bucket.create -name move-works\n' |
        $C exec -T target-files weed shell 2>&1 | grep -q 'create bucket under'; then break; fi
    if [ "$try" = 60 ]; then echo 'the target store did not answer for a minute'; exit 1; fi
    sleep 1
done
for db in user_data_back archi_data_back; do
    $C exec -T source-db psql -qX -v ON_ERROR_STOP=1 -U postgres -c "DROP DATABASE IF EXISTS $db" </dev/null
done
echo 'target is empty'
