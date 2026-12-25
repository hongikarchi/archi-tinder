-- Local trial only (compose.joined-local.yml). Runs once, on an empty server.
-- One instance, two databases, one login per job: docs/research/2026-12-aws-move/all-on-aws.md, section 3.

-- Stand-in for Amazon RDS: its admin is not a superuser, but may create roles and databases.
CREATE ROLE trial_admin LOGIN CREATEDB CREATEROLE PASSWORD 'local';
ALTER DATABASE user_data OWNER TO trial_admin;
-- RDS lets its admin install pgvector, plain PostgreSQL only a superuser. So databases made here start with it.
\connect template1
CREATE EXTENSION vector;
\connect user_data trial_admin

-- From here on: what the admin runs on RDS, whatever its name, connected to user_data, with real passwords.
CREATE ROLE make_web_app   LOGIN PASSWORD 'local';  -- web server on user_data: rows only, no DDL
CREATE ROLE make_db_loader LOGIN PASSWORD 'local';  -- Make DB's loaders: owns archi_data, nothing else
CREATE ROLE make_web       LOGIN PASSWORD 'local';  -- web server on archi_data: SELECT only
GRANT make_db_loader TO CURRENT_USER;               -- PostgreSQL 16+: creating a role does not let you act as it

CREATE DATABASE archi_data OWNER make_db_loader;
REVOKE CONNECT ON DATABASE user_data, archi_data FROM PUBLIC;
GRANT CONNECT ON DATABASE user_data TO make_web_app;
GRANT CONNECT ON DATABASE archi_data TO make_web;

-- user_data: this admin runs the Django migrations (or the restore) later, so the grants are default privileges.
ALTER DEFAULT PRIVILEGES GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO make_web_app;
ALTER DEFAULT PRIVILEGES GRANT USAGE, SELECT ON SEQUENCES TO make_web_app;

\connect archi_data
CREATE EXTENSION IF NOT EXISTS vector;

-- archi_data: covers tables that make_db_loader creates. For tables created by anyone else: trial-reown.sql.
ALTER DEFAULT PRIVILEGES FOR ROLE make_db_loader GRANT SELECT ON TABLES TO make_web;
