#!/usr/bin/env bash
# Runs on the server as root; archi.sh sends the commands there ("./archi.sh server COMMAND"). Every one may be repeated.
#
# Part of `up`            setup                Docker, swap, Redis, the tools image
#                         databases            logins, both databases (empty), grants. Neither asks Neon for anything
# Before the switch       secrets              is everything there that was pasted into Secrets Manager? Names only
# (all of these read      reader               can the Neon login read everything?
# the live Neon)          pictures-where       where profile photos are now
#                         buildings            copy archi_data, compare every row (about: RUN.md)
#                         people               stops the API; copies user_data, compares, changes photo addresses, copies photos
# The switch              people, then: open   from now on nothing overwrites the two databases
#                         start | stop         the API; start empties Redis and waits for a healthy answer
#                         photos               copy what is new, then compare every byte
#                         release              undo of open: the next copy may overwrite what people wrote
# Way back after it       back-buildings       copy archi_data to Neon as archi_data_back
#                         back-people          stops the API; copies user_data to user_data_back, and the photos
# The API                 api IMAGE            start this image, or go back to the running one if it is not healthy
#                         api-back             the previous image
#                         migrate plan|apply IMAGE   the database changes that this image brings. apply comes from archi.sh,
#                                              which takes a snapshot first
#                         log                  its last lines
set -euo pipefail
export AWS_DEFAULT_REGION=ap-northeast-2 DOCKER_CONFIG=/run/archi/docker HOME=/root
umask 077
here=$(cd "$(dirname "$0")" && pwd)
code=$(cd "$here/../../.." && pwd)
mkdir -p /run/archi /var/archi/work /var/log/archi   # /run is memory: nothing in it is left after a restart
LOG_LIMIT=(--log-opt max-size=10m --log-opt max-file=5)

die() { echo "STOPPED: $*"; exit 1; }
needs() { local n; for n; do [ -n "${!n-}" ] || die "the address $n is not known: is that stack up? ./archi.sh status"; done; }
settings() { python3 "$here/settings.py" "$@"; }

patiently() {   # public registries refuse some requests without a login: "toomanyrequests"
    local try
    for try in {1..6}; do "$@" && return; [ "$try" = 6 ] || sleep 15; done
    die "tried six times: $*"
}
setup() {
    dnf install -y -q docker >/dev/null
    systemctl enable -q --now docker
    if [ ! -f /swapfile ]; then
        dd if=/dev/zero of=/swapfile.new bs=1M count=2048 status=none
        mkswap /swapfile.new >/dev/null
        mv /swapfile.new /swapfile
        echo '/swapfile swap swap defaults 0 0' >>/etc/fstab
    fi
    swapon -a
    docker network inspect archi >/dev/null 2>&1 || docker network create archi >/dev/null
    patiently docker pull -q public.ecr.aws/docker/library/redis:7-alpine >/dev/null
    docker inspect redis >/dev/null 2>&1 || docker run -d --name redis --network archi --restart unless-stopped "${LOG_LIMIT[@]}" \
        public.ecr.aws/docker/library/redis:7-alpine redis-server --maxmemory 128mb --maxmemory-policy allkeys-lru --save '' >/dev/null
    patiently docker build -q -t aws-move-tools -f "$code/backend/aws-move/tools.Dockerfile" "$here" >/dev/null
    echo "ready: $(docker --version), $(free -m | awk '/^Swap/ {print $2}') MB swap, $(df -h --output=avail / | tail -1 | tr -d ' ') free"
}

prepare_settings() { needs DATABASE; settings move /run/archi/move.env; }
tool() {   # one of the scripts, in the tools container. The settings go in as a file, never on a command line
    docker run --rm --network archi -v "$code/backend/aws-move:/aws-move:ro" -v "$here:/server:ro" \
        -v "$code/backend/trial-init.sql:/trial-init.sql:ro" -v "$here/../neon-reader.sql:/neon-reader.sql:ro" \
        -v /var/archi/work:/work -v /run/archi/move.env:/settings.env:ro \
        aws-move-tools python3 "$1" --env /settings.env --allow-remote "${@:2}"
}
copied() { tool db_copy.py --from "$1" --to "$2"; tool db_compare.py --from "$1" --to "$2" "${@:3}"; }
old_pictures() { sed -n 's/^OLD_PICTURES=//p' /run/archi/move.env; }

secrets() { settings check; }
reader() { prepare_settings; tool /server/look.py reader; }
pictures_where() { prepare_settings; tool /server/look.py pictures; }
databases() {
    needs DATABASE
    settings databases /run/archi/move.env
    tool /server/databases.py prepare
    tool /server/databases.py leave
}
buildings() {
    rm -f /var/archi/buildings.done
    prepare_settings
    tool /server/databases.py match archi_data
    tool /server/databases.py enter
    copied SOURCE:archi_data TARGET:archi_data --neighbours
    tool /server/databases.py leave
    touch /var/archi/buildings.done
    echo 'archi_data: copied, every row the same'
}
people() {
    rm -f /var/archi/people.done
    needs PICTURES
    prepare_settings
    stop
    tool /server/databases.py match user_data
    copied SOURCE:user_data TARGET:user_data
    tool avatar_urls.py --on TARGET:user_data --old "$(old_pictures)" --new "$PICTURES" --apply
    tool photos.py --from SOURCE --to TARGET copy
    tool db_roles.py --side TARGET
    touch /var/archi/people.done
    echo 'user_data: copied, every row the same; photos copied. The API is stopped'
}
photos() {
    prepare_settings
    tool photos.py --from SOURCE --to TARGET copy
    tool photos.py --from SOURCE --to TARGET verify
}
open() {
    local other
    for other in buildings people; do [ -f /var/archi/$other.done ] || die "the last '$other' did not end well: ./archi.sh server $other"; done
    needs DATABASE SITE PICTURES
    settings check
    settings api /run/archi/api.env strict
    exists api || die 'there is no API yet: ./archi.sh deploy-api'
    other=$(comm -23 <(sort /run/archi/api.env) <(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' api | sort) | sed 's/=.*//' | xargs)
    [ -z "$other" ] || die "the API was started before these settings changed: $other. ./archi.sh deploy-api, then people and open again"
    prepare_settings
    tool /server/databases.py enter
    tool db_copy.py --to TARGET:archi_data --open
    tool /server/databases.py leave
    tool db_copy.py --to TARGET:user_data --open
    touch /var/archi/live
    echo 'both databases are live: db_copy.py refuses to overwrite them'
}
release() {
    prepare_settings
    tool /server/databases.py enter
    tool /server/databases.py release
    tool /server/databases.py leave
    rm -f /var/archi/live
}

owner_known() { grep -q '^SOURCE_DB_ADMIN=' /run/archi/move.env || die 'the secret archi/neon-owner is needed: see RUN.md, "Way back"'; }
back_buildings() {
    prepare_settings
    owner_known
    tool db_init.py back
    tool /server/databases.py enter
    copied TARGET:archi_data SOURCE:archi_data_back
    tool /server/databases.py leave
    tool photos.py --from TARGET --to SOURCE copy
}
back_people() {
    needs PICTURES
    prepare_settings
    owner_known
    stop
    copied TARGET:user_data SOURCE:user_data_back
    tool avatar_urls.py --on SOURCE:user_data_back --old "$PICTURES" --new "$(old_pictures)" --apply
    tool photos.py --from TARGET --to SOURCE copy
    tool db_roles.py --side SOURCE --suffix _back
    tool db_copy.py --to SOURCE:archi_data_back --open
    tool db_copy.py --to SOURCE:user_data_back --open
    echo 'Neon has everything in user_data_back and archi_data_back. The API here is stopped'
}

exists() { docker inspect "$1" >/dev/null 2>&1; }
healthy() {   # answers under the public name, and reaches both databases
    local try
    for try in {1..60}; do
        if curl -sf -m 5 -o /dev/null -H "Host: ${SITE#https://}" http://127.0.0.1:8000/api/v1/meta/roles/ &&
            docker exec api python manage.py shell -c "from django.db import connections as c; [c[a].cursor().execute('SELECT 1') for a in c]" >/dev/null; then
            echo "healthy: $(docker inspect -f '{{.Config.Image}}' api | sed 's/.*://')"
            return
        fi
        [ "$(docker inspect -f '{{.State.Restarting}}' api)" = false ] || [ "$try" -lt 5 ] || break   # starts and dies again
        sleep 2
    done
    echo 'not healthy. Its last lines:'
    docker logs --tail 30 api 2>&1
    return 1
}
start() {
    needs SITE
    exists api || die 'there is no API yet: ./archi.sh deploy-api'
    docker exec redis redis-cli flushall >/dev/null   # it may hold what was true before the last copy
    docker start api >/dev/null
    healthy
}
stop() { if exists api; then docker stop -t 30 api >/dev/null; echo 'the API is stopped'; else echo 'there is no API yet'; fi; }
swap_api() { docker stop -t 30 api >/dev/null; docker rename api api-swap; docker rename api-previous api; docker rename api-swap api-previous; }
pull() {
    aws ecr get-login-password | docker login -u AWS --password-stdin "${1%%/*}" >/dev/null 2>&1 || die 'ECR refuses the server'
    patiently docker pull -q "$1" >/dev/null
}
migrate() {   # as the owner of the tables: the API's own login may not change them
    local how
    case $1 in plan) how=--plan ;; apply) how=--noinput ;; *) die 'plan or apply?' ;; esac
    needs DATABASE SITE PICTURES
    settings migrate /run/archi/migrate.env
    pull "$2"
    # A change that has to wait for a busy table makes everyone behind it wait too: after 5 s it gives up, undone, and can be repeated
    docker run --rm --network archi --env-file /run/archi/migrate.env -e PGOPTIONS='-c lock_timeout=5s' "$2" python manage.py migrate $how
}
api() {
    needs DATABASE SITE PICTURES
    settings api /run/archi/api.env "$([ ! -f /var/archi/live ] || echo strict)"
    pull "$1"
    if exists api; then   # stopped first: two of them do not fit into the memory
        docker rm -f api-previous >/dev/null 2>&1 || true
        docker stop -t 30 api >/dev/null
        docker rename api api-previous
    fi
    docker run -d --name api --network archi --restart unless-stopped "${LOG_LIMIT[@]}" -p 8000:8000 --env-file /run/archi/api.env "$1" >/dev/null
    if healthy; then
        docker images -q "${1%:*}" | xargs -r docker rmi >/dev/null 2>&1 || true   # those in use, now or as the previous one, refuse
        return
    fi
    exists api-previous || die 'and there is no previous one'
    swap_api
    docker rm -f api-previous >/dev/null
    docker start api >/dev/null
    healthy
    die 'the new image does not work; the previous one runs again'
}
api_back() { exists api-previous || die 'there is no previous one'; swap_api; docker start api >/dev/null; healthy; }
log() { docker logs --tail 80 api 2>&1; }
site_settings() { settings site; }

command=${1-}
case $command in
setup | secrets | reader | pictures-where | databases | buildings | people | open | start | stop | photos | release) ;;
back-buildings | back-people | api | api-back | migrate | log | site-settings) ;;
*) die "unknown command '$command'" ;;
esac
exec 9>/run/archi/lock
flock -n 9 || die "another command is still working: $(cat /run/archi/now 2>/dev/null). Try again when it has ended"
echo "$command" >/run/archi/now
{ echo "== $(date '+%F %T') $command"; "${command//-/_}" "${@:2}"; } 2>&1 | python3 "$here/settings.py" mask /run/archi | tee -a /var/log/archi/server.log
