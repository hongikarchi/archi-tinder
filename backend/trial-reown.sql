-- Run in archi_data as the admin, after a restore that did not use --role=make_db_loader.
-- Such tables belong to the admin: the loader cannot change them, and make_web cannot read them, because its
-- default privileges cover only tables the loader created. A new owner alone does not fix the second part.
SELECT format('ALTER TABLE %I.%I OWNER TO make_db_loader', n.nspname, c.relname)
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm') AND c.relowner <> 'make_db_loader'::regrole
\gexec
GRANT SELECT ON ALL TABLES IN SCHEMA public TO make_web;
