#!/usr/bin/env bash
# What server.sh meets on AWS, on this PC: an Amazon Linux 2023 machine, Neon as two servers, RDS, R2, S3, Secrets Manager, ECR.
# Needs a finished small rehearsal in the Docker project archi-setup (its made-up data is copied):
#   cd backend/aws-move && export COMPOSE_PROJECT_NAME=archi-setup DATA_IMAGE=archi-tinder-api:main-amd64 && ./make-data.sh 0.02 150 && ./reset-target.sh
# Then: server-up.sh, and server-run.sh COMMAND for each command of server.sh. All containers are named archi-setup-*.
set -euo pipefail
export MSYS_NO_PATHCONV=1
cd "$(dirname "$0")"
root=$(cygpath -m "$(git rev-parse --show-toplevel)")
net=archi-setup-aws
docker network inspect $net >/dev/null 2>&1 || docker network create $net >/dev/null
database() {   # name, image, address. With TLS, which the real ones insist on
    docker run -d --name "$1" --network $net --network-alias "$3" --shm-size 1g -e POSTGRES_PASSWORD=local -e POSTGRES_INITDB_ARGS="${4-}" "$2" postgres \
        -c ssl=on -c ssl_cert_file=/etc/ssl/certs/ssl-cert-snakeoil.pem -c ssl_key_file=/etc/ssl/private/ssl-cert-snakeoil.key >/dev/null
}
database archi-setup-neon1 aws-move-db:17.12-vector0.8.0 ep-people.neon.test --locale=C.UTF-8
database archi-setup-neon2 aws-move-db:17.12-vector0.8.0 ep-buildings.neon.test --locale=C.UTF-8
database archi-setup-rds aws-move-db:17.12-vector0.8.6 rds.test
docker run -d --name archi-setup-secrets --network $net --network-alias secrets.test motoserver/moto:latest >/dev/null
docker run -d --name archi-setup-registry --network $net --network-alias registry.test registry:2 >/dev/null
docker run -d --name archi-setup-server --privileged --network $net --tmpfs /run --tmpfs /tmp -v archi-setup-docker:/var/lib/docker -v archi-setup-dnf:/var/cache/dnf \
    -e AWS_ENDPOINT_URL=http://secrets.test:5000 -e AWS_ACCESS_KEY_ID=fake -e AWS_SECRET_ACCESS_KEY=fake -p 127.0.0.1:8055:8000 archi-setup-server >/dev/null
docker network connect archi-setup_default archi-setup-server   # the stand-ins for R2 and S3 are there
for c in neon1 neon2 rds; do until docker exec archi-setup-$c pg_isready -q -h 127.0.0.1 -U postgres; do sleep 1; done; done

psql() { docker exec -i "archi-setup-$1" psql -qX -v ON_ERROR_STOP=1 -U postgres "${@:2}"; }
# The owner's objects, as on Neon: one owner role that is no superuser
for c in neon1 neon2; do psql $c <"$root/backend/aws-move/source_init.sql"; done
docker exec archi-setup-source-db-1 pg_dump -U postgres user_data | psql neon1 user_data >/dev/null &
docker exec archi-setup-source-db-1 pg_dump -U postgres archi_data | sed '/^CREATE EXTENSION/d;/^COMMENT ON EXTENSION/d' | psql neon2 archi_data >/dev/null &
wait
psql neon1 -c 'DROP DATABASE archi_data'
psql neon2 -c 'DROP DATABASE user_data'
# RDS: the admin may make roles and databases and is no superuser
psql rds -c "CREATE ROLE archi_admin LOGIN CREATEDB CREATEROLE PASSWORD 'made-by-aws-0001'; GRANT pg_signal_backend TO archi_admin"

./server-names.sh
# API images for this PC's kind of processor (backend/Dockerfile.aws): an old one, a new one with later tables, and one that does not start
docker exec archi-setup-server systemctl start docker 2>/dev/null || docker exec archi-setup-server bash -c 'dnf install -y -q --setopt=keepcache=1 docker >/dev/null && systemctl start docker'
inside() { docker exec -i archi-setup-server "$@"; }
inside docker image inspect archi-tinder-api:main-amd64 >/dev/null 2>&1 || docker save archi-tinder-api:main-amd64 | inside docker load -q
inside docker build -q -t registry.test:5000/archi-tinder-api:broken - <<<$'FROM archi-tinder-api:main-amd64\nCMD ["false"]' >/dev/null
inside docker tag archi-tinder-api:main-amd64 registry.test:5000/archi-tinder-api:one
inside docker tag archi-tinder-api:main-amd64 registry.test:5000/archi-tinder-api:two
inside docker image inspect archi-tinder-api:develop-amd64 >/dev/null 2>&1 || docker save archi-tinder-api:develop-amd64 | inside docker load -q
inside docker tag archi-tinder-api:develop-amd64 registry.test:5000/archi-tinder-api:new
for tag in one two broken new; do inside docker push -q registry.test:5000/archi-tinder-api:$tag; done
echo 'up'
