#!/usr/bin/env bash
# archi.sh against moto, with stub templates: order, repeats, refusals, undo. About two minutes. Needs the container of fake-aws.sh.
# Deletes nothing on this PC: its copy and its home folder stay in the temporary folder.
set -u
cd "$(dirname "$0")" || exit 1
copy=$(mktemp -d) root=$(git rev-parse --show-toplevel)
git -C ../../.. archive HEAD infra backend/aws-move backend/trial-init.sql | tar x -C "$copy"   # only what is committed: no .env
python stub-templates.py "$(cygpath -m "$copy")/infra/aws"
PATH=$PWD/fake:$PATH
# shellcheck source=infra/aws/test/fake-aws.sh
. ./fake-aws.sh
curl -s -X POST "$AWS_ENDPOINT_URL/moto-api/reset" >/dev/null
cd "$copy" && git init -q . && git add -A 2>/dev/null && git -c user.name=t -c user.email=t@example.com commit -qm t
git fetch -q "$root" refs/remotes/origin/main:refs/remotes/origin/main refs/heads/feature/claude-aws-image:refs/heads/feature/claude-aws-image
cd infra/aws || exit 1
failed=0
expect() {   # result, words that must be in the output, command
    local want=$1 words=$2 out rc=0
    shift 2
    out=$("$@" 2>&1) || rc=1
    if [ $rc = "$want" ] && [[ $out == *"$words"* ]]; then echo "ok   $(date +%T) $*: $words"; else
        failed=$((failed + 1)); printf 'FAIL %s: wanted %s and "%s", got %s\n%s\n' "$*" "$want" "$words" $rc "$out"; fi
}
a=./archi.sh
expect 1 'give ./archi.sh check first' $a up network
expect 1 'FIX' $a check                                    # moto lacks some services
expect 1 'which part?' $a up everything
expect 1 'a whole number are needed' $a up all <<<$'nobody\nmuch'
expect 0 'https://site.example.com now shows releases/' $a up all <<<$'nobody@example.com\n50'   # builds the real site
expect 0 'text/html' aws s3api head-object --bucket stub-site --key index.html --profile archi
expect 1 'there is no earlier build' $a deploy-site back
expect 0 'now shows releases/' $a deploy-site
expect 0 'now shows releases/' $a deploy-site back
expect 0 'docker push -q --platform linux/arm64 123456789012.dkr.ecr.ap-northeast-2.amazonaws.com/archi-tinder-api:0123456789ab' cat "$HOME/docker.log"
expect 0 'https://site.example.com' $a status
expect 0 'archi-data: UPDATE_COMPLETE' $a up data
FAIL_DEPLOY='refused by the test' expect 1 'refused by the test' $a up network
expect 1 'not deleted' $a down server <<<yes
expect 0 'protected' $a protect
expect 1 'not deleted' $a down data <<<'delete archi-data'
expect 0 'archi-data: deleted' $a down data <<<'delete archi-data and everything in it'
expect 0 'archi-web: deleted' $a down web <<<'delete archi-web and everything in it'
expect 0 'archi-web does not exist' $a down web
expect 0 'archi-server: deleted' $a down server <<<'delete archi-server and everything in it'
expect 0 'archi-network: deleted' $a down network <<<'delete archi-network and everything in it'
echo "$failed failed"
exit $failed
