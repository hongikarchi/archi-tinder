#!/usr/bin/env bash
# The text that archi.sh gives to Systems Manager, run on the stand of server-up.sh the way Systems Manager does: sh, almost no environment.
# Only what is committed is sent, as in archi.sh.
# shellcheck disable=SC2034,SC2317,SC2329   # used by the function taken from archi.sh
set -euo pipefail
export MSYS_NO_PATHCONV=1
cd "$(dirname "$0")/.."
REGION=ap-northeast-2 failed=0
# By number: moto takes the first part of a name for a bucket
moto=http://$(docker inspect -f '{{(index .NetworkSettings.Networks "archi-setup-aws").IPAddress}}' archi-setup-secrets):5000
machine() { docker exec -i -e AWS_DEFAULT_REGION=$REGION -e AWS_ENDPOINT_URL="$moto" archi-setup-server "$@"; }
die() { echo "STOPPED: $*"; exit 1; }
stack_status() { echo CREATE_COMPLETE; }
output() {
    case $2 in
    ServerId) echo i-0 ;; ToolsBucket) echo stub-tools ;; DatabaseAddress) echo rds.test ;; AvatarsBucket) echo move-avatars ;;
    WorksBucket) echo move-works ;; SiteAddress) echo https://site.example.com ;; PicturesAddress) echo https://pictures.example.com ;;
    esac
}
aws() {
    case "$1 $2" in
    's3api head-object' | 's3 cp') machine aws "$@" ;;
    'ssm describe-instance-information') echo Online ;;
    'ssm send-command')
        while [ "$1" != --parameters ]; do shift; done
        python -c 'import json,sys; sys.stdout.write(json.loads(sys.argv[1])["commands"][0])' "$2" >/tmp/archi-setup-line
        if machine env -i PATH=/usr/sbin:/usr/bin AWS_ENDPOINT_URL="$moto" AWS_ACCESS_KEY_ID=fake AWS_SECRET_ACCESS_KEY=fake \
            sh -c "$(cat /tmp/archi-setup-line)" >/tmp/archi-setup-line.out 2>/tmp/archi-setup-line.err; then echo Success; else echo Failed; fi >/tmp/archi-setup-line.status
        echo command ;;
    'ssm get-command-invocation')
        if [[ $* == *'--query Status'* ]]; then cat /tmp/archi-setup-line.status; else cat /tmp/archi-setup-line.out /tmp/archi-setup-line.err; fi ;;
    esac
}
eval "$(sed -n '/^on_server() {/,/^}/p' archi.sh)"
expect() {   # result, words, command
    local want=$1 words=$2 out rc=0
    shift 2
    out=$(on_server "$@" 2>&1) || rc=1
    if [ $rc = "$want" ] && [[ $out == *"$words"* ]]; then echo "ok   $*: $words"; else failed=1; printf 'FAIL %s: %s\n%s\n' "$*" $rc "$out"; fi
}
machine aws s3api head-bucket --bucket stub-tools >/dev/null 2>&1 || machine aws s3 mb s3://stub-tools >/dev/null
expect 0 'logins and grants: done' databases
expect 0 'googleusercontent.com' google-client-id
expect 1 'STOPPED: ' nonsense
exit $failed
