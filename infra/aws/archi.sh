#!/usr/bin/env bash
# ArchiTinder on AWS, from Windows (Git Bash) or a Mac as it comes (bash 3.2, BSD tools). What to run when: RUN.md. Every command is safe to run again.
#   ./archi.sh check                                 may this account do all we need? Run it first
#   ./archi.sh status
#   ./archi.sh up   network|data|server|web|all      all = everything, with empty databases, up to a site that
#                                                    answers. Never asks Neon for anything. `up network nat`: see RUN.md
#   ./archi.sh down network|data|server|web          the undo: deletes the stack
#   ./archi.sh protect                               from here on `down` needs a longer answer. Before the first real copy
#   ./archi.sh server COMMAND                        the commands listed in server/server.sh
#   ./archi.sh server migrate plan|apply [COMMIT]    the database changes that are due; apply asks, takes a snapshot, then makes them
#   ./archi.sh deploy-api  [back | COMMIT]           without COMMIT: origin/main, as GitHub has it now
#   ./archi.sh deploy-api push [COMMIT]              only builds the image and brings it to AWS: nothing live changes
#   ./archi.sh deploy-site [back | COMMIT]
set -euo pipefail
cd "$(dirname "$0")"
export AWS_PROFILE=archi AWS_PAGER='' MSYS_NO_PATHCONV=1   # Git Bash would rewrite arguments such as /archi/x
unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN AWS_REGION AWS_DEFAULT_REGION AWS_DEFAULT_PROFILE
REGION=ap-northeast-2
RECORD=~/.archi-aws   # outside the repository: the account used at the first check

aws() { command aws "$@" | LC_ALL=C tr -d '\r'; }   # C: a Mac's tr stops at half a character, and the server's output may begin with one
die() { printf 'STOPPED: %s\n' "$*" >&2; exit 1; }

who() {   # first step of every run
    local region identity arn
    region=$(aws configure get region || true)
    [ "$region" = $REGION ] || die "the profile's region is '${region:-not set}', not $REGION. Nothing was done.
    aws configure set region $REGION --profile archi"
    identity=$(aws sts get-caller-identity --query '[Account,Arn]' --output text 2>&1) ||
        die "not signed in to AWS, or the 12 hours of the last sign-in are over. Sign in, then give the same command again:
    aws login --profile archi
    (AWS says: $(tail -1 <<<"$identity"))"
    read -r ACCOUNT arn <<<"$identity"
    echo "account $ACCOUNT   identity ${arn##*:}   region $region"
    [[ $arn != *:root ]] || die 'this is the root user. Sign in as the IAM user archi-admin.'
    if [ ! -f $RECORD/account ]; then
        [ "$1" = check ] || die 'give ./archi.sh check first: it records which account is ours.'
        mkdir -p $RECORD
        echo "$ACCOUNT $region" >$RECORD/account
        echo "recorded in $RECORD/account: from now on any other account or region is refused"
    fi
    [ "$(cat $RECORD/account)" = "$ACCOUNT $region" ] ||
        die "another account or region than at the first run ($(cat $RECORD/account)). Nothing was done."
}

# ---------------------------------------------------------------- check
problems=0
good() { echo "ok    $*"; }
bad() { problems=$((problems + 1)); printf 'FIX   %s\n' "$*"; }
ask() { answer=$(aws "$@" 2>&1); }   # the answer, or AWS's refusal, in $answer

cloudfront_probe() {   # a new account may be refused until AWS has verified it, and only a real request shows that
    local id status etag config
    if [ -f $RECORD/probe ]; then
        id=$(cat $RECORD/probe)
        if ! ask cloudfront get-distribution --id "$id" --query '[Distribution.Status,ETag]' --output text; then
            [[ $answer == *NoSuchDistribution* ]] && rm $RECORD/probe
        elif read -r status etag <<<"$answer" && [ "$status" = Deployed ]; then   # only then may it be deleted
            aws cloudfront delete-distribution --id "$id" --if-match "$etag" && rm $RECORD/probe
        fi
        good 'CloudFront makes distributions for this account (tried earlier)'
        return
    fi
    config='{"CallerReference":"archi-check-'$(date +%s)'","Comment":"made by archi.sh check, may be deleted","Enabled":false,
        "Origins":{"Quantity":1,"Items":[{"Id":"none","DomainName":"example.com","CustomOriginConfig":
            {"HTTPPort":80,"HTTPSPort":443,"OriginProtocolPolicy":"https-only","OriginReadTimeout":120}}]},
        "DefaultCacheBehavior":{"TargetOriginId":"none","ViewerProtocolPolicy":"https-only",
            "CachePolicyId":"4135ea2d-6df8-44a3-9df3-4b5a84be39ad"}}'
    if ask cloudfront create-distribution --distribution-config "$config" --query Distribution.Id --output text; then
        echo "$answer" >$RECORD/probe
        good 'CloudFront makes distributions for this account and may wait 120 s for the API (the trial one is off; a later check deletes it)'
    elif [[ $answer == *ReadTimeout* || $answer == *'esponse timeout'* ]]; then
        bad "CloudFront may not wait 120 s for the API here, and shorter waits break report pictures. Raise the quota
      \"Response timeout per origin\" of Amazon CloudFront to 120, in us-east-1:
      https://us-east-1.console.aws.amazon.com/servicequotas/home/services/cloudfront/quotas
      $answer"
    else
        bad "CloudFront refuses. If the text below says the account must be verified, ask at once, it can take days:
      https://console.aws.amazon.com/support/home#/case/create > Account and billing > service Account, category Activation:
      \"Please verify my account so that I can create CloudFront distributions.\" Everything except 'up web' works meanwhile.
      $answer"
    fi
}

check() {
    local master zones quota s
    cloudfront_probe
    if ask freetier get-account-plan-state --region us-east-1 --query accountPlanType --output text; then
        if [ "$answer" = PAID ]; then good 'paid plan'; else
            bad "$answer plan: it refuses some services and sizes, and AWS closes the account when the credits or the months end.
      https://console.aws.amazon.com/billing/home#/freetier > Upgrade plan"
        fi
    else echo "?     plan not readable: look at https://console.aws.amazon.com/billing/home#/freetier  ($(tail -1 <<<"$answer"))"; fi

    if ask organizations describe-organization --query Organization.MasterAccountId --output text; then
        master=$answer
        if [ "$master" = "$ACCOUNT" ]; then
            echo '?     this account leads an organization. If you did not make one, this is the wrong kind of sign-up (see next line)'
        else
            bad "the account belongs to an organization of account $master. That is what the simple kind of sign-up makes: fixed region,
      fewer services, no IAM users. We need an account from \"Sign up for AWS (advanced)\": https://docs.aws.amazon.com/accounts/latest/reference/manage-acct-creating.html"
        fi
    elif [[ $answer == *AWSOrganizationsNotInUse* ]]; then good 'a stand-alone account (the advanced kind of sign-up)'
    else echo "?     organization not readable: $(tail -1 <<<"$answer")"; fi
    if ask iam list-users --query 'length(Users)' --output text; then good 'IAM users are allowed'; else
        bad "IAM users are refused. Wrong kind of sign-up, or the user lacks AdministratorAccess: $(tail -1 <<<"$answer")"; fi

    # One harmless question to each service. A new account answers "subscription required" until AWS has activated it.
    for s in 'cloudformation list-stacks' 'ec2 describe-vpcs' 'ssm describe-instance-information' 's3api list-buckets' \
        'secretsmanager list-secrets' 'ecr describe-repositories' 'rds describe-db-instances' 'cloudfront list-vpc-origins' \
        "budgets describe-budgets --account-id $ACCOUNT"; do
        # shellcheck disable=SC2086
        if ask $s --max-items 1 --output text; then good "${s%% *} answers"; else
            bad "${s%% *} refuses. Right after sign-up: wait for the activation mail (up to 24 hours), then check again.
      $(tail -1 <<<"$answer")"; fi
    done

    if ask service-quotas get-service-quota --service-code ec2 --quota-code L-1216C47A --query Quota.Value --output text; then
        quota=${answer%.*}
        if [ "$quota" -ge 2 ]; then good "server size: $quota vCPU allowed, 2 needed"; else
            bad "server size: only $quota vCPU allowed, 2 needed. Usually answered within hours:
      aws service-quotas request-service-quota-increase --service-code ec2 --quota-code L-1216C47A --desired-value 8 --profile archi"; fi
    else bad "vCPU quota not readable: $(tail -1 <<<"$answer")"; fi
    zones=$(server_zones) || true
    if [ "$(wc -w <<<"$zones")" -ge 2 ]; then good "t4g.small is offered in $zones"; else bad "t4g.small is offered only in '$zones': two zones are needed"; fi
    if ask rds describe-orderable-db-instance-options --engine postgres --engine-version 17.12 --db-instance-class db.t4g.small \
        --vpc --query 'length(OrderableDBInstanceOptions)' --output text && [ "$answer" != 0 ]; then
        good 'PostgreSQL 17.12 on db.t4g.small can be ordered'
    else bad "PostgreSQL 17.12 on db.t4g.small cannot be ordered ($(tail -1 <<<"$answer")). Versions offered now:
      aws rds describe-db-engine-versions --engine postgres --query 'DBEngineVersions[].EngineVersion' --profile archi"; fi

    if docker info >/dev/null 2>&1; then good 'Docker, for building the API'; else bad 'Docker is not running'; fi
    if npm --version >/dev/null; then good 'npm, for building the site'; else bad 'npm is missing'; fi
    echo
    [ $problems = 0 ] || die "$problems thing(s) marked FIX above"
    echo 'Nothing stands in the way as far as this can tell. Not tried: whether a VPC origin accepts a server that has a public address.'
}

server_zones() {   # zones of the region where the server's size exists, on one line
    aws ec2 describe-instance-type-offerings --location-type availability-zone --filters Name=instance-type,Values=t4g.small \
        --query 'sort(InstanceTypeOfferings[].Location)' --output text | tr '\t' ' '
}

# ---------------------------------------------------------------- stacks
stack_status() {
    local answer
    if answer=$(aws cloudformation describe-stacks --stack-name "archi-$1" --query 'Stacks[0].StackStatus' --output text 2>&1); then
        echo "$answer"
    elif [[ $answer == *'does not exist'* ]]; then echo none
    else die "$answer"; fi
}
output() {   # part, name
    local value
    value=$(aws cloudformation describe-stacks --stack-name "archi-$1" --query "Stacks[0].Outputs[?OutputKey=='$2'].OutputValue" --output text)
    [[ -n $value && $value != None ]] || die "archi-$1 is not finished: ./archi.sh up $1"
    echo "$value"
}
settled() {   # waits until the stack is not being worked on, and answers its status
    local now
    now=$(stack_status "$1")
    while [[ $now == *_IN_PROGRESS && $now != REVIEW_IN_PROGRESS ]]; do sleep 10; now=$(stack_status "$1"); done
    echo "$now"
}
why() {   # the first failures of the last run, which are the cause of the others
    aws cloudformation describe-stack-events --stack-name "archi-$1" --max-items 60 --output text \
        --query "reverse(StackEvents[?contains(ResourceStatus,'FAILED')].[LogicalResourceId,ResourceStatusReason])" | grep -v '^None$' | head -5 >&2
}

deploy() {   # part, NAME=value ... Parameters that are not given keep their value
    local part=$1 before now keys failed=
    shift
    before=$(settled "$part")
    case $before in
    ROLLBACK_* | DELETE_* | UPDATE_ROLLBACK_FAILED) die "archi-$part is $before: ./archi.sh down $part, then up again" ;;
    none | REVIEW_IN_PROGRESS | *_FAILED) set -- "$@" --disable-rollback ;;   # what was made stays, and a second run goes on from there
    esac
    echo "$(date +%T) archi-$part: working"
    # shellcheck disable=SC2046
    aws cloudformation deploy --stack-name "archi-$part" --template-file "$part.yaml" --capabilities CAPABILITY_IAM --no-fail-on-empty-changeset \
        $([[ ${1-} != *=* ]] || echo --parameter-overrides) "$@" || failed=yes
    now=$(settled "$part")
    if [[ -z $failed && $before == *_FAILED && $now == *_FAILED ]]; then   # nothing in the template changed, so AWS has to be told to try again
        keys=$(aws cloudformation describe-stacks --stack-name "archi-$part" --query 'Stacks[0].Parameters[].ParameterKey' --output text)
        # shellcheck disable=SC2046,SC2086
        aws cloudformation update-stack --stack-name "archi-$part" --use-previous-template --disable-rollback --capabilities CAPABILITY_IAM \
            --parameters $(printf 'ParameterKey=%s,UsePreviousValue=true ' $keys) >/dev/null
        now=$(settled "$part")
    fi
    if [[ -n $failed || $now != *_COMPLETE || $now == *ROLLBACK* ]]; then
        why "$part"
        die "archi-$part is $now. The first line above is the cause. When it is solved: the same command again"
    fi
    echo "$(date +%T) archi-$part: $now"
}

up_network() {
    local zones
    if [ "$(stack_status network)" = none ]; then
        read -ra zones <<<"$(server_zones)"
        deploy network "ServerZone=${zones[0]}" "SecondZone=${zones[1]}" "Nat=$([ "${1-}" = nat ] && echo yes || echo no)"
    else deploy network ${1:+Nat=yes}; fi
}
up_data() { deploy data; connect_site; }
connect_site() {   # browsers may upload to the photo buckets from the site's address only
    if [[ $(stack_status data) == *_COMPLETE && $(stack_status web) == *_COMPLETE ]]; then deploy data "SiteAddress=$(output web SiteAddress)"; fi
}
ask_budget() {
    [ "$(stack_status server)" = none ] || return 0
    read -r -p 'Send spending alerts to which e-mail address? ' EMAIL
    read -r -p 'From how many US dollars a month? ' AMOUNT
    [[ $EMAIL == *@*.* && $AMOUNT =~ ^[1-9][0-9]*$ ]] || die 'an address and a whole number are needed. Nothing was done.'
}
up_server() {
    local image
    if [ "$(stack_status server)" = none ]; then
        [ -n "${EMAIL-}" ] || ask_budget
        image=$(aws ssm get-parameter --name /aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-arm64 --query Parameter.Value --output text)
        deploy server "ImageId=$image" "Nat=$(output network Nat)" "BudgetEmail=$EMAIL" "BudgetAmount=$AMOUNT"
    else deploy server; fi
    on_server setup
}
up_web() {
    local bucket group try
    for bucket in archi-avatars archi-works; do   # `up data` makes them in its first minute
        for try in {1..60}; do
            if aws s3api head-bucket --bucket "$bucket-$(output network Suffix)" >/dev/null 2>&1; then break; fi
            [ "$try" -lt 60 ] || die 'the photo buckets are not there: ./archi.sh up data'
            sleep 5
        done
    done
    deploy web "$@"   # SiteName=... SiteCertificate=... once, when the site gets its own name
    group=$(aws ec2 describe-security-groups --query 'SecurityGroups[0].GroupId' --output text \
        --filters Name=group-name,Values=CloudFront-VPCOrigins-Service-SG "Name=vpc-id,Values=$(output network VpcId)")
    [[ $group == sg-* ]] || die 'AWS has not made the group CloudFront-VPCOrigins-Service-SG yet. Wait a minute, then the same command again'
    deploy web "CloudFrontGroup=$group"
    connect_site
    echo "site      $(output web SiteAddress)      this address goes into the Google console now"
    echo "pictures  $(output web PicturesAddress)"
}
up_all() {
    local data image
    ask_budget
    up_network
    deploy data > >(sed 's/^/    [data] /') 2>&1 &   # the database takes longest: the rest does not wait for it
    data=$!
    up_server
    deploy_api push > >(sed 's/^/    [image] /') 2>&1 &
    image=$!
    up_web
    echo 'waiting for the database and the image'
    wait $data || die 'the data stack has failed, see the [data] lines. When it is solved: the same command again'
    wait $image || die 'the image did not get to AWS, see the [image] lines. When it is solved: the same command again'
    connect_site
    on_server databases
    deploy_api
    deploy_site
    status
}

protected() { [ "$(aws cloudformation describe-stacks --stack-name "archi-$1" --query 'Stacks[0].EnableTerminationProtection' --output text)" = True ]; }
protect() {
    local part
    deploy data Protected=true
    for part in network data server web; do
        [ "$(stack_status $part)" = none ] ||
            aws cloudformation update-termination-protection --stack-name archi-$part --enable-termination-protection >/dev/null
    done
    echo 'protected: the stacks, and the database itself'
}
down() {
    local part=$1 phrase answer bucket name
    [ "$(stack_status "$part")" != none ] || { echo "archi-$part does not exist"; return; }
    phrase="delete archi-$part"
    if protected "$part"; then
        phrase="delete archi-$part and everything in it"
        echo 'THIS STACK IS IN USE. People lose the site, and in the data stack everything they made. Only a last snapshot of the database is kept.'
    fi
    if [ "$part" = web ]; then echo 'Making it again gives other addresses: the Google console and the redirect would have to follow.'; fi
    read -r -p "To go on, type: $phrase
> " answer
    [ "$answer" = "$phrase" ] || die 'not deleted'
    aws cloudformation update-termination-protection --stack-name "archi-$part" --no-enable-termination-protection >/dev/null
    case $part in
    data) if [[ $(stack_status data) == *_COMPLETE ]]; then deploy data Protected=false; fi ;;
    server) bucket=$(output server ToolsBucket) ;;
    web) bucket=$(output web SiteBucket) ;;
    esac
    if [ -n "${bucket-}" ]; then aws s3 rm "s3://$bucket" --recursive --only-show-errors; fi   # tools and the built site: both can be made again
    echo "$(date +%T) archi-$part: deleting"
    aws cloudformation delete-stack --stack-name "archi-$part"
    if [ "$(settled "$part")" != none ]; then
        why "$part"
        if [ "$part" = data ]; then echo 'Buckets with photos in them stay. Emptying one is your own step: aws s3 rm s3://NAME --recursive --profile archi'; fi
        die "archi-$part is not deleted completely. When the cause above is solved: the same command again"
    fi
    if [ "$part" = data ]; then   # otherwise their names stay taken for a month
        for name in db-admin make-web make-web-app make-db-loader app-bucket-key; do
            aws secretsmanager delete-secret --secret-id archi/$name --force-delete-without-recovery >/dev/null 2>&1 || true
        done
    fi
    echo "$(date +%T) archi-$part: deleted"
}

status() {
    local part now
    for part in network data server web; do
        now=$(stack_status $part)
        [ "$now" = none ] || ! protected $part || now="$now, protected"
        printf '%-8s %s\n' $part "$now"
    done
    [[ $now != *_COMPLETE* ]] || printf 'site      %s\npictures  %s\n' "$(output web SiteAddress)" "$(output web PicturesAddress)"
}

# ---------------------------------------------------------------- the server, through Systems Manager: no key, no open port
on_server() {   # a command of server/server.sh. Its secrets stay there; what it prints comes back when it has ended
    local id version bucket line command result began waited=0 told=0
    id=$(output server ServerId)
    bucket=$(output server ToolsBucket)
    version=$(git rev-parse HEAD)   # only what is committed runs there
    aws s3api head-object --bucket "$bucket" --key "$version.tgz" >/dev/null 2>&1 ||
        git -C ../.. archive --format=tgz "$version" backend/aws-move backend/trial-init.sql infra/aws/server infra/aws/neon-reader.sql |
        aws s3 cp - "s3://$bucket/$version.tgz" --only-show-errors
    until [ "$(aws ssm describe-instance-information --filters "Key=InstanceIds,Values=$id" --query 'InstanceInformationList[0].PingStatus' --output text)" = Online ]; do
        waited=$((waited + 1))
        [ $waited -lt 60 ] || die 'the server does not report to Systems Manager. EC2 console > archi > Reboot, then the same command again'
        sleep 5
    done
    line="set -eo pipefail; d=/opt/archi/$version; [ -d \$d ] || { mkdir -p \$d.new; aws s3 cp --region $REGION s3://$bucket/$version.tgz - | tar xz -C \$d.new; mv \$d.new \$d; }"
    if [[ $1 != setup && $(stack_status data) == *_COMPLETE ]]; then
        line+="; export DATABASE=$(output data DatabaseAddress) AVATARS=$(output data AvatarsBucket) WORKS=$(output data WorksBucket)"
    fi
    if [[ $1 != setup && $(stack_status web) == *_COMPLETE ]]; then
        line+="; export SITE=$(output web SiteAddress) PICTURES=$(output web PicturesAddress)"
    fi
    line+="; bash \$d/infra/aws/server/server.sh $* 2>&1 | tail -c 20000"   # Systems Manager keeps 24000 characters
    began=$SECONDS
    # base64, because the text passes several programs that each have their own idea of quotes
    command=$(aws ssm send-command --instance-ids "$id" --document-name AWS-RunShellScript --comment "archi: $1" --query Command.CommandId --output text \
        --parameters "{\"commands\":[\"echo $(base64 <<<"$line" | tr -d '\n') | base64 -d | bash\"],\"executionTimeout\":[\"21600\"]}")
    while true; do
        sleep 3
        result=$(aws ssm get-command-invocation --command-id "$command" --instance-id "$id" --query Status --output text 2>&1) || {
            [[ $result == *InvocationDoesNotExist* ]] && continue
            die "the connection is gone; '$1' goes on on the server. Sign in again if needed, then the same command again.
    $(tail -1 <<<"$result")"
        }
        case $result in Pending | InProgress | Delayed) ;; *) break ;; esac
        if [ $((SECONDS - began)) -gt $((told + 60)) ]; then told=$((SECONDS - began)); echo "    $1: working for $((told / 60)) min" >&2; fi
    done
    aws ssm get-command-invocation --command-id "$command" --instance-id "$id" --query '[StandardOutputContent,StandardErrorContent]' --output text
    [ "$result" = Success ] || die "'$1' on the server: $result"
}

server() {
    local answer
    case $1 in
    buildings | people | open) protected data || protect ;;
    release)
        read -r -p 'What people wrote on AWS since the switch can be overwritten after this. Type: release
> ' answer
        [ "$answer" = release ] || die 'nothing was done' ;;
    esac
    if [ "$1" = migrate ]; then migrate "${@:2}"; else on_server "$@"; fi
}

migrate() {   # plan|apply, commit
    local commit image plan answer snapshot
    [[ ${1-} == plan || ${1-} == apply ]] || die 'server migrate plan, or server migrate apply'
    push_image "${2-}"
    plan=$(on_server migrate plan "$image" | tee /dev/stderr)
    if [[ $1 == plan || $plan == *'No planned migration operations'* ]]; then return; fi
    read -r -p 'These change the live database, right after a snapshot of it. Type: migrate
> ' answer
    [ "$answer" = migrate ] || die 'nothing was done'
    snapshot=archi-before-${commit:0:12}-$(date -u +%Y%m%d%H%M%S)
    echo "$(date +%T) snapshot $snapshot: working"
    aws rds create-db-snapshot --db-instance-identifier "$(output data DatabaseId)" --db-snapshot-identifier "$snapshot" >/dev/null
    aws rds wait db-snapshot-completed --db-snapshot-identifier "$snapshot"
    echo "$(date +%T) snapshot $snapshot: complete"
    on_server migrate apply "$image"
}

# ---------------------------------------------------------------- the two programs
named() {   # the commit to build: the one given, or origin/main
    git fetch -q origin
    commit=$(git rev-parse -q --verify "${1:-origin/main}^{commit}") || die "there is no commit '$1' on this PC"
    echo "from $(git log -1 --format='%h %s' "$commit")"
}
WORKDIR=
new_folder() {   # Docker and others are Windows programs under Git Bash: they take /tmp/... for a folder of drive C
    local folder
    folder=$(mktemp -d)
    cygpath -m "$folder" 2>/dev/null || echo "$folder"
}
cleanup() { [ -z "$WORKDIR" ] || rm -rf "$WORKDIR"; WORKDIR=; }
trap cleanup EXIT

push_image() {   # commit. Leaves the image's address in $image of whoever calls
    local registry try
    named "${1-}"
    registry=$ACCOUNT.dkr.ecr.$REGION.amazonaws.com
    image=$registry/archi-tinder-api:${commit:0:12}
    for try in {1..60}; do   # `up data` makes it in its first minutes
        if aws ecr describe-repositories --repository-names archi-tinder-api >/dev/null 2>&1; then break; fi
        [ "$try" -lt 60 ] || die 'the image repository is not there: ./archi.sh up data'
        sleep 5
    done
    if aws ecr describe-images --repository-name archi-tinder-api --image-ids "imageTag=${commit:0:12}" >/dev/null 2>&1; then return; fi
    git cat-file -e "$commit:backend/Dockerfile.aws" 2>/dev/null || die 'this commit is older than the move to AWS: it has no backend/Dockerfile.aws'
    WORKDIR=$(new_folder)
    trap cleanup EXIT   # again, because in `up all` this runs in the background, where the outer one does not count
    git -C ../.. archive "$commit" backend | tar -xf - -C "$WORKDIR"   # only what is committed: no .env
    docker buildx build --platform linux/arm64 --load -f "$WORKDIR/backend/Dockerfile.aws" -t "$image" "$WORKDIR/backend"
    # A Docker settings folder of its own, gone afterwards: the 12-hour ECR login does not stay on this PC
    DOCKER_HOST=$(docker context inspect --format '{{.Endpoints.docker.Host}}')
    export DOCKER_HOST DOCKER_CONFIG=$WORKDIR
    # Not `docker login`: it would use the Windows password store, which refuses tokens as long as those after `aws login`
    printf '{"auths":{"%s":{"auth":"%s"}}}' "$registry" "$(printf 'AWS:%s' "$(aws ecr get-login-password)" | base64 | tr -d '\n')" >"$WORKDIR/config.json"
    # Only the image: with its build record beside it, a second push of the same image can leave the tag on that record
    docker push -q --platform linux/arm64 "$image"
    docker rmi "$image" >/dev/null
    cleanup
    unset DOCKER_HOST DOCKER_CONFIG
}
deploy_api() {
    local commit image
    case ${1-} in
    back) on_server api-back ;;
    push) push_image "${2-}" ;;   # early, while the database is still being made, or before a release
    *) push_image "${1-}"; on_server api "$image" ;;
    esac
}

upload() { aws s3 cp "$1" "s3://$bucket/$2" --cache-control "$3" --content-type "$4" --only-show-errors; }
type_of() {   # named here, because the AWS command would ask Windows
    case $1 in
    js) echo text/javascript ;; css) echo text/css ;; svg) echo image/svg+xml ;; png) echo image/png ;; webp) echo image/webp ;; jpg) echo image/jpeg ;;
    ico) echo image/x-icon ;; woff2) echo font/woff2 ;; json) echo application/json ;; txt) echo text/plain ;;
    *) die "no type is known here for built files that end in .$1" ;;
    esac
}
deploy_site() {
    local bucket commit release public file kind type
    bucket=$(output web SiteBucket)
    if [ "${1-}" = back ]; then
        release=$(aws s3api list-objects-v2 --bucket "$bucket" --prefix releases/ --query 'sort_by(Contents,&Key)[-2].Key' --output text)
        [[ $release == releases/* ]] || die 'there is no earlier build'
        aws s3 rm "s3://$bucket/$(aws s3api list-objects-v2 --bucket "$bucket" --prefix releases/ --query 'sort_by(Contents,&Key)[-1].Key' --output text)" --only-show-errors
        aws s3 cp "s3://$bucket/$release" "s3://$bucket/index.html" --only-show-errors
    else
        named "${1-}"
        public=$(on_server site-settings)
        public=$(grep -oE 'VITE_[A-Z_]+=[0-9A-Za-z.-]+' <<<"$public") || true
        [[ $public == *VITE_GOOGLE_CLIENT_ID=* ]] ||
            echo 'NOTE: built without Google sign-in. When GOOGLE_CLIENT_ID is in archi/railway-env: ./archi.sh deploy-api, then deploy-site again'
        [[ $public == *VITE_KAKAO_REST_KEY=* ]] || echo 'NOTE: built without Kakao sign-in: KAKAO_CLIENT_ID is not in archi/railway-env'
        WORKDIR=$(new_folder)
        git -C ../.. archive "$commit" frontend | tar -xf - -C "$WORKDIR"
        (
            cd "$WORKDIR/frontend"
            npm ci --no-audit --no-fund --loglevel=error
            # shellcheck disable=SC2086
            env $public VITE_API_BASE_URL=/api/v1 VERCEL_GIT_COMMIT_SHA="$commit" npm run build
        ) | tail -5
        cd "$WORKDIR/frontend/dist"
        for kind in $(find assets -type f | sed 's/.*\.//' | sort -u); do   # these names change with their content
            type=$(type_of "$kind")
            aws s3 cp assets "s3://$bucket/assets" --recursive --exclude '*' --include "*.$kind" --content-type "$type" \
                --cache-control 'public, max-age=31536000, immutable' --only-show-errors
        done
        while read -r file; do
            type=$(type_of "${file##*.}")
            upload "$file" "${file#./}" 'public, max-age=3600' "$type"
        done < <(find . -type f -not -path './assets/*' -not -name index.html)
        release=releases/$(date -u +%Y%m%dT%H%M%S)-${commit:0:7}.html
        upload index.html "$release" no-cache 'text/html; charset=utf-8'
        upload index.html index.html no-cache 'text/html; charset=utf-8'   # last: from here on visitors get the new files
        cd - >/dev/null
        cleanup
    fi
    aws cloudfront create-invalidation --distribution-id "$(output web SiteId)" --paths /index.html --query Invalidation.Status --output text
    echo "$(output web SiteAddress) now shows $release"
}

one_of() { [[ " network data server web $2 " == *" ${1:-none} "* ]] || die "which part? network data server web $2"; }
case ${1-} in
check | status | protect) who "$1"; "$1" ;;
up) one_of "${2-}" all; who up; "up_$2" "${@:3}" ;;
down) one_of "${2-}" ''; who down; down "$2" ;;
server) [ -n "${2-}" ] || die 'which command? See server/server.sh'; who server; server "${@:2}" ;;
deploy-api) who deploy; deploy_api "${@:2}" ;;
deploy-site) who deploy; deploy_site "${2-}" ;;
*) sed -n '2,/^set/{/^#/p;}' archi.sh; exit 1 ;;
esac
