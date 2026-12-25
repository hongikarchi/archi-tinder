#!/usr/bin/env bash
# Puts made-up secrets into the stand-in for Secrets Manager. secrets.sh [NAME FILE]: only that one, from a file.
set -euo pipefail
export MSYS_NO_PATHCONV=1
cd "$(dirname "$0")"
put() {   # name; the value comes from stdin
    docker exec -i archi-setup-server bash -c 'cat >/tmp/value; aws secretsmanager create-secret --region ap-northeast-2 --name "$0" --secret-string file:///tmp/value >/dev/null 2>&1 ||
        aws secretsmanager put-secret-value --region ap-northeast-2 --secret-id "$0" --secret-string file:///tmp/value >/dev/null' "archi/$1"
}
if [ $# = 2 ]; then put "$1" <"$2"; exit; fi
sed 's/$/\r/' railway-env.txt | sed 's/^REDIS_URL/OPENAI_REASONING_EFFORT=low\r\n&/' | put railway-env
printf 'made-up-reader-0001\n' | put neon-reader
printf 'made-up-reader-0002' | put neon-reader-buildings
printf 'made-by-aws-0001' | put db-admin
printf 'made-app-0001' | put make-web-app
printf 'made-web-0001' | put make-web
printf 'made-loader-0001' | put make-db-loader
printf '{"id": "local", "secret": "local-secret"}' | put app-bucket-key
