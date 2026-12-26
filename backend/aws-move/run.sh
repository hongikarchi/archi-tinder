#!/usr/bin/env bash
# The whole move, timed, from an empty target to the way back, in cutover order; then the switch once more.
# Rehearsal only: it uses rehearsal.env.
set -euo pipefail
cd "$(dirname "$0")"
export MSYS_NO_PATHCONV=1
C="docker compose --env-file rehearsal.env"
OLD=https://pub-old.example.com NEW=https://img.example.com

now() { echo $((${EPOCHREALTIME/[.,]/} / 1000)); }
began=$(now)
mark() { printf '\n== %d.%d s  %s\n' $((($(now) - began) / 1000)) $((($(now) - began) % 1000 / 100)) "$*"; }
step() { printf '   freeze + %d ms: %s\n' $(($(now) - frozen)) "$*"; }
downtime() { printf '\n== DOWNTIME %s: %d ms\n' "$1" $(($(now) - frozen)); }
tool() { $C exec -T tools python3 "$1" --env rehearsal.env "${@:2}" </dev/null; }
api() {   # which side it uses: see compose.yml. Each server has its own Redis in reality; it is emptied before its server starts
    $C exec -T redis redis-cli flushall </dev/null >/dev/null
    env "$@" $C --profile api up -d api 2>&1 | tail -1
}
copied() { tool db_copy.py --from "$1" --to "$2"; tool db_compare.py --from "$1" --to "$2" "${@:3}"; }
photos() { tool photos.py --from SOURCE --to TARGET "$1"; }
sql() { $C exec -T -e PGPASSWORD=local tools psql -qXAt -v ON_ERROR_STOP=1 -h "$1" -U "$2" "$3" -c "$4" </dev/null; }
admin_in_archi_data() {   # GRANT opens it, REVOKE closes it again
    local change="GRANT make_db_loader TO CURRENT_USER"
    if [ "$1" = REVOKE ]; then change="REVOKE make_db_loader FROM CURRENT_USER"; fi
    sql target-db trial_admin user_data "$change"
    echo "the admin in archi_data: $1"
}

./reset-target.sh
$C exec -T tools rm -f /work/times.txt
began=$(now)
mark 'the old server is running and people use it'
api API_DB=source
tool api_smoke.py --side SOURCE --files SOURCE:avatars --photo-base $OLD
tool db_compare.py --from SOURCE:archi_data --save /work/old-archi_data.json

mark 'ahead of time: Make DB loads paused, archi_data copied'
tool db_init.py target
copied SOURCE:archi_data TARGET:archi_data --neighbours
admin_in_archi_data REVOKE

mark 'WRITE FREEZE BEGINS: the old server stops'
frozen=$(now)
$C stop api 2>&1 | tail -1
step 'old server stopped, copy begins'
copied SOURCE:user_data TARGET:user_data
step 'copied and compared, logins next'
tool db_roles.py --side TARGET
admin_in_archi_data GRANT
tool db_copy.py --to TARGET:archi_data --open
admin_in_archi_data REVOKE
tool db_copy.py --to TARGET:user_data --open
step 'new server starts'
api API_DB=target
tool api_smoke.py --side TARGET --files SOURCE:avatars --photo-base $OLD
downtime 'of the database switch'
mark 'WRITE FREEZE ENDS: the new server is open, photos still in the old store'
tool db_compare.py --from SOURCE:user_data --save /work/old-user_data.json

mark 'photos, while people use the site'
photos plan
photos copy
photos verify
tool api_smoke.py --side TARGET --files SOURCE:avatars --photo-base $OLD   # one more photo arrives in the old store
frozen=$(now)
api API_DB=target API_FILES=target API_BUCKET=move- API_AVATARS=$NEW
tool api_smoke.py --side TARGET --files TARGET:move-avatars --photo-base $NEW
downtime 'of the photo switch, at most (one server restarting and its check)'
photos plan
photos copy
photos verify
tool avatar_urls.py --on TARGET:user_data --old $OLD --new $NEW
tool avatar_urls.py --on TARGET:user_data --old $OLD --new $NEW --apply

mark 'Make DB loads into the new database: one row changed, one added, one deleted'
$C exec -T -e PGPASSWORD=local tools psql -qX -v ON_ERROR_STOP=1 -h target-db -U make_db_loader archi_data <<'SQL'
UPDATE canonical_v2_buildings SET name = name || ' (새 이름)' WHERE canonical_bld_id = 'bld_000003';
INSERT INTO building_images SELECT (jsonb_populate_record(b, jsonb_build_object('image_asset_id', 'new-asset',
    'url', b.url || '?new', 'sort_order', 9999))).* FROM building_images b WHERE canonical_bld_id = 'bld_000003' LIMIT 1;
DELETE FROM building_images WHERE canonical_bld_id = 'bld_000005';
SQL

mark 'WAY BACK, ahead of time: loads paused, archi_data copied into a new database next to the old one; photos'
tool db_init.py back
admin_in_archi_data GRANT
copied TARGET:archi_data SOURCE:archi_data_back
admin_in_archi_data REVOKE
tool photos.py --from TARGET --to SOURCE plan
tool photos.py --from TARGET --to SOURCE copy

mark 'SECOND WRITE FREEZE BEGINS: the new server stops'
frozen=$(now)
$C stop api 2>&1 | tail -1
step 'new server stopped, copy begins'
copied TARGET:user_data SOURCE:user_data_back
step 'copied and compared; addresses, last photos, logins next'
tool avatar_urls.py --on SOURCE:user_data_back --old $NEW --new $OLD --apply
tool photos.py --from TARGET --to SOURCE copy
tool db_roles.py --side SOURCE --suffix _back
tool db_copy.py --to SOURCE:archi_data_back --open
tool db_copy.py --to SOURCE:user_data_back --open
step 'old server starts'
api API_DB=source API_DB_SUFFIX=_back
tool api_smoke.py --side SOURCE --suffix _back --files SOURCE:avatars --photo-base $OLD
downtime 'of the way back'
mark 'SECOND WRITE FREEZE ENDS: the old server is open again, with everything written on the new one'
tool photos.py --from TARGET --to SOURCE verify
tool db_compare.py --from SOURCE:archi_data --to FILE:/work/old-archi_data.json
tool db_compare.py --from SOURCE:user_data --to FILE:/work/old-user_data.json
mark 'the way back is finished'

mark 'Make DB loads into archi_data_back, which the old server reads now: one row changed, one added'
sql source-db neondb_owner archi_data_back "UPDATE canonical_v2_buildings SET name = name || ' (세 번째 이름)' WHERE canonical_bld_id = 'bld_000003';
    INSERT INTO building_images SELECT (jsonb_populate_record(b, jsonb_build_object('image_asset_id', 'third-asset',
    'url', b.url || '?third', 'sort_order', 9998))).* FROM building_images b WHERE canonical_bld_id = 'bld_000003' LIMIT 1"

mark 'SWITCHING AGAIN, ahead of time: loads paused, both databases on the target released, archi_data copied from archi_data_back'
admin_in_archi_data GRANT
for db in archi_data user_data; do sql target-db trial_admin user_data "COMMENT ON DATABASE $db IS 'aws-move: copied'"; done
for db in archi_data user_data; do   # these two are out of date since the first switch
    if tool db_copy.py --from SOURCE:$db --to TARGET:$db; then echo "FAIL the outdated $db was copied"; exit 1; fi
    echo "ok   the outdated $db is refused"
done
copied SOURCE:archi_data_back TARGET:archi_data --neighbours
admin_in_archi_data REVOKE
photos plan
photos copy

mark 'THIRD WRITE FREEZE BEGINS: the old server stops'
people="SELECT string_agg(display_name, ' ' ORDER BY user_id) FROM accounts_userprofile WHERE display_name ~ '^t[0-9a-f]{12}$'"
before_first=$(sql source-db neondb_owner user_data "$people")
on_new=$(sql target-db trial_admin user_data "$people")
frozen=$(now)
$C stop api 2>&1 | tail -1
copied SOURCE:user_data_back TARGET:user_data
tool avatar_urls.py --on TARGET:user_data --old $OLD --new $NEW --apply
photos copy
tool db_roles.py --side TARGET
admin_in_archi_data GRANT
tool db_copy.py --to TARGET:archi_data --open
admin_in_archi_data REVOKE
tool db_copy.py --to TARGET:user_data --open
step 'new server starts'
all=$(sql target-db trial_admin user_data "$people")
api API_DB=target API_FILES=target API_BUCKET=move- API_AVATARS=$NEW
tool api_smoke.py --side TARGET --files TARGET:move-avatars --photo-base $NEW
downtime 'of the second switch'
mark 'THIRD WRITE FREEZE ENDS: the new server is open again'
photos verify
# Accounts are listed oldest first, so each list must begin with the one before it, and be longer.
echo "accounts made before the first switch: $(wc -w <<<"$before_first"), until the way back: $(wc -w <<<"$on_new"), until the second switch: $(wc -w <<<"$all")"
if [[ $all == "$on_new "* && $on_new == "$before_first "* ]]; then echo 'ok   the accounts of all three periods are on the target'; else echo 'FAIL accounts lost'; exit 1; fi
loads=$(sql target-db make_web archi_data "SELECT name LIKE '%(새 이름) (세 번째 이름)', (SELECT count(*) FROM building_images
    WHERE image_asset_id IN ('new-asset', 'third-asset')) FROM canonical_v2_buildings WHERE canonical_bld_id = 'bld_000003'")
if [ "$loads" = 't|2' ]; then echo 'ok   what Make DB loaded on either side is on the target'; else echo "FAIL loads lost: $loads"; exit 1; fi
mark 'finished'
