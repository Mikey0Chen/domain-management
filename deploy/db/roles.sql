-- Production database roles and privileges for the domain management system.
--
-- Executed twice by the database owner (see deploy/compose.prod.yaml):
--   1. as db-init, before migrations, to create the roles and grant future objects;
--   2. as db-finalize, after migrations, to apply grants and the audit restrictions to the
--      tables that now exist.
-- Both runs are idempotent. Passwords arrive as psql variables and never appear in this file,
-- in the repository or in release artifacts:
--
--   psql -v ON_ERROR_STOP=1 -v db_name=... -v migrate_user=... -v migrate_password=... \
--        -v app_user=... -v app_password=... -f roles.sql
--
-- Two identities: the migration identity owns the schema and performs DDL; the runtime
-- identity only reads and writes business rows and can never alter or delete audit records.

\set ON_ERROR_STOP on

SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', :'migrate_user', :'migrate_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'migrate_user') \gexec
SELECT format('ALTER ROLE %I WITH LOGIN PASSWORD %L', :'migrate_user', :'migrate_password') \gexec
SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', :'app_user', :'app_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'app_user') \gexec
SELECT format('ALTER ROLE %I WITH LOGIN PASSWORD %L', :'app_user', :'app_password') \gexec

-- The runtime identity must never hold administrative or DDL rights, not even by inheritance.
SELECT format('ALTER ROLE %I NOCREATEDB NOCREATEROLE NOSUPERUSER', :'app_user') \gexec
SELECT format('ALTER ROLE %I NOCREATEDB NOCREATEROLE NOSUPERUSER', :'migrate_user') \gexec

SELECT format('GRANT CONNECT ON DATABASE %I TO %I, %I', :'db_name', :'migrate_user', :'app_user') \gexec
SELECT format('ALTER DATABASE %I OWNER TO %I', :'db_name', :'migrate_user') \gexec

REVOKE CREATE ON SCHEMA public FROM PUBLIC;
ALTER SCHEMA public OWNER TO :"migrate_user";
GRANT USAGE ON SCHEMA public TO :"app_user";

-- Tables created by later migrations inherit these rights automatically.
ALTER DEFAULT PRIVILEGES FOR ROLE :"migrate_user" IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO :"app_user";
ALTER DEFAULT PRIVILEGES FOR ROLE :"migrate_user" IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO :"app_user";

-- Objects that already exist (upgrade path; a no-op before the first migration).
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO :"app_user";
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO :"app_user";

-- Audit records are append-only for the application. Truncate is included because it would
-- otherwise be the cheapest way to erase history. The schema and table are formatted as two
-- identifiers: quoting one string that contains a dot would look for a table literally named
-- "public.inventory_auditevent".
SELECT format('REVOKE UPDATE, DELETE, TRUNCATE ON TABLE %I.%I FROM %I', 'public', 'inventory_auditevent', :'app_user')
WHERE to_regclass('public.inventory_auditevent') IS NOT NULL \gexec
SELECT format('GRANT SELECT, INSERT ON TABLE %I.%I TO %I', 'public', 'inventory_auditevent', :'app_user')
WHERE to_regclass('public.inventory_auditevent') IS NOT NULL \gexec

-- Audit forwarding bookkeeping is operational state, not the audit record itself. The worker
-- has to be able to mark deliveries and retry them.
SELECT format('GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE %I.%I TO %I', 'public', 'inventory_auditforward', :'app_user')
WHERE to_regclass('public.inventory_auditforward') IS NOT NULL \gexec

-- Backups (scripts/backup.sh) connect as the database owner, the bootstrap superuser of a
-- self-hosted database. The application never connects as that identity.
