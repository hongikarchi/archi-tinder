#!/usr/bin/env bash
# server-run.sh COMMAND ...: server.sh on the test machine, with the addresses that archi.sh would send.
# Changed for the test: S3 is a store on this PC, so its address and its rclone provider name.
set -euo pipefail
export MSYS_NO_PATHCONV=1
cd "$(git rev-parse --show-toplevel)"
docker exec archi-setup-server bash -c 'find /opt/archi -mindepth 1 -delete'
tar c backend/aws-move backend/trial-init.sql infra/aws/server infra/aws/neon-reader.sql | docker exec -i archi-setup-server tar x -C /opt/archi
docker exec archi-setup-server sed -i "s,^S3 = .*,S3 = 'http://target-files.test:8333',;s/'TARGET_FILES_PROVIDER': 'AWS'/'TARGET_FILES_PROVIDER': 'SeaweedFS'/" /opt/archi/infra/aws/server/settings.py
docker exec -e DATABASE=rds.test -e AVATARS=move-avatars -e WORKS=move-works -e SITE=https://site.example.com -e PICTURES=https://pictures.example.com \
    archi-setup-server bash /opt/archi/infra/aws/server/server.sh "$@"
