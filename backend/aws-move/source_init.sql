-- The stand-in for Neon, before any data: one owner that is no superuser, the two web logins, a read-only login.
CREATE ROLE neondb_owner LOGIN CREATEDB CREATEROLE PASSWORD 'local';
CREATE DATABASE user_data OWNER neondb_owner;
CREATE DATABASE archi_data OWNER neondb_owner;
\connect user_data neondb_owner
CREATE ROLE make_web_app LOGIN PASSWORD 'local';
CREATE ROLE make_web LOGIN PASSWORD 'local';
CREATE ROLE dump_reader LOGIN PASSWORD 'local';
ALTER DEFAULT PRIVILEGES GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO make_web_app;
ALTER DEFAULT PRIVILEGES GRANT USAGE, SELECT ON SEQUENCES TO make_web_app;
ALTER DEFAULT PRIVILEGES GRANT SELECT ON TABLES TO dump_reader;
ALTER DEFAULT PRIVILEGES GRANT SELECT ON SEQUENCES TO dump_reader;
\connect archi_data neondb_owner
CREATE EXTENSION vector;
ALTER DEFAULT PRIVILEGES GRANT SELECT ON TABLES TO make_web, dump_reader;
