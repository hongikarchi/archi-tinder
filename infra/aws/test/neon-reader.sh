#!/usr/bin/env bash
# neon-reader.sql on the two stand-ins for Neon of server-up.sh, as the owner role, which is no superuser there either.
set -euo pipefail
export MSYS_NO_PATHCONV=1
cd "$(dirname "$0")"
on() { docker exec -i "archi-setup-$1" psql -qXAt -v ON_ERROR_STOP=1 "${@:2}" 2>&1; }
part() { sed -n "/^-- $1\\./,/^-- $2\\./p" ../neon-reader.sql; }
password() { on "$1" -U postgres -c "SELECT rolpassword FROM pg_authid WHERE rolname = 'archi_move_reader'"; }
# shellcheck disable=SC2053   # a pattern
say() { if [[ $2 == $3 ]]; then echo "ok   $1"; else echo "FAIL $1: $2"; failed=1; fi; }
failed=0
# shellcheck disable=SC2034   # used by name below
people=(neon1 -U neondb_owner -d user_data) buildings=(neon2 -U neondb_owner -d archi_data)
for db in people buildings; do
    declare -n where=$db
    say "$db: A, B, C" "$(cat ../neon-reader.sql | on "${where[@]}")" 'ok: archi_move_reader reads all*'
    first=$(password "${where[0]}")
    say "$db: the login has a password" "$first" 'SCRAM-SHA-256*'
    say "$db: again" "$(cat ../neon-reader.sql | on "${where[@]}")" 'ok: *'
    say "$db: the password is still the same" "$(password "${where[0]}")" "$first"
done
# Something that belongs to someone else, a table with row security, a right too many
on neon1 -U postgres -d user_data <<<'CREATE TABLE of_another (id int); CREATE SEQUENCE of_another_seq; ALTER TABLE accounts_userprofile ENABLE ROW LEVEL SECURITY;
    GRANT UPDATE ON accounts_userprofile TO archi_move_reader;'
answer=$( (part B C; part C Z) | on "${people[@]}")
say 'C names a table of someone else' "$answer" '*NOT READABLE: public.of_another, owned by postgres*'
say 'C names a sequence of someone else' "$answer" '*NOT READABLE: public.of_another_seq, owned by postgres*'
say 'C names hidden rows' "$answer" '*ROWS MAY BE HIDDEN by row security: public.accounts_userprofile*'
say 'C names what could be changed' "$answer" '*COULD BE CHANGED by archi_move_reader: public.accounts_userprofile*'
say 'C says no ok then' "$([[ $answer == *ok:* ]] || echo none)" none
on neon1 -U postgres -d user_data <<<'DROP TABLE of_another; DROP SEQUENCE of_another_seq; ALTER TABLE accounts_userprofile DISABLE ROW LEVEL SECURITY;
    REVOKE UPDATE ON accounts_userprofile FROM archi_move_reader;'
# "Reset password" of the Neon console, then the login itself
on neon1 -U neondb_owner -d user_data -c "ALTER ROLE archi_move_reader PASSWORD 'made-up-reader-0001'"
on neon2 -U neondb_owner -d archi_data -c "ALTER ROLE archi_move_reader PASSWORD 'made-up-reader-0002'"
reader() { on "$1" -d "postgresql://archi_move_reader:made-up-reader-000${1: -1}@127.0.0.1/$2?sslmode=require" -c "$3" || true; }
say 'reads' "$(reader neon2 archi_data 'SELECT count(*) > 0 FROM canonical_v2_buildings')" t
say 'does not write' "$(reader neon2 archi_data 'DELETE FROM canonical_v2_buildings')" '*permission denied*'
say 'makes nothing' "$(reader neon1 user_data 'CREATE TABLE x (id int)')" '*permission denied*'
exit $failed
