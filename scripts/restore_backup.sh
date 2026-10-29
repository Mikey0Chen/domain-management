#!/usr/bin/env sh
# Restore a verified backup archive into the deployment database.
#
#   ENV_FILE=/etc/domain-management/env sh scripts/restore_backup.sh --list <archive>
#   CONFIRM_RESTORE=yes ENV_FILE=/etc/domain-management/env sh scripts/restore_backup.sh <archive>
#
# --list only prints the archive contents. The real restore stops the api and worker, loads the
# archive with the migration identity in a single transaction, re-applies the runtime grants and
# audit restrictions, then brings the stack up and waits for health. An encrypted archive must be
# decrypted first: gpg --decrypt archive.dump.gpg > archive.dump
#
# The Compose project name comes from deploy/compose.prod.yaml; set COMPOSE_PROJECT_NAME when
# the stack was started under a different name.

set -eu

REPO_DIR=$(cd "$(dirname "$0")/.." && pwd)
ENV_FILE=${ENV_FILE:-/etc/domain-management/env}
COMPOSE_FILE=${COMPOSE_FILE:-$REPO_DIR/deploy/compose.prod.yaml}

LIST=no
if [ "${1:-}" = "--list" ]; then
  LIST=yes
  shift
fi
ARCHIVE=${1:-}
if [ -z "$ARCHIVE" ] || [ ! -r "$ARCHIVE" ]; then
  echo "restore: pass a readable archive path (and --list for contents only)" >&2
  exit 2
fi

if [ ! -r "$ENV_FILE" ]; then
  echo "restore: cannot read ENV_FILE=$ENV_FILE" >&2
  exit 2
fi
set -a
. "$ENV_FILE"
set +a

DB_NAME=${DB_NAME:-domain_management}
DB_MIGRATE_USER=${DB_MIGRATE_USER:-domain_migrate}

compose() {
  docker compose -f "$COMPOSE_FILE" "$@"
}

# The Compose project name comes from deploy/compose.prod.yaml; operators who started the stack
# under another name set COMPOSE_PROJECT_NAME. Verify the deployment is actually reachable before
# touching anything, so a mistargeted run fails loudly instead of acting on the wrong stack.
PROJECT_NAME=${COMPOSE_PROJECT_NAME:-domain-management}
if ! compose ps --status running db 2>/dev/null | grep -q .; then
  echo "PROJECT_NOT_RUNNING: database service db is not running in Compose project '${PROJECT_NAME}'." >&2
  echo "Set COMPOSE_PROJECT_NAME to the deployment's project name (see docs/DEPLOYMENT.md)." >&2
  exit 2
fi

if [ "$LIST" = yes ]; then
  compose exec -T db pg_restore --list <"$ARCHIVE"
  exit 0
fi

if [ "${CONFIRM_RESTORE:-}" != "yes" ]; then
  echo "restore: this replaces the live database. Set CONFIRM_RESTORE=yes to proceed." >&2
  exit 2
fi

echo "restore: stopping api and worker"
compose stop api worker >/dev/null

echo "restore: loading $(basename "$ARCHIVE") with the migration identity"
if ! compose exec -T -e DB_MIGRATE_USER="$DB_MIGRATE_USER" -e DB_NAME="$DB_NAME" db sh -c \
  'PGPASSWORD="$(cat /run/secrets/db_migrate_password)" pg_restore -U "$DB_MIGRATE_USER" -d "$DB_NAME" --clean --if-exists --no-owner --single-transaction --exit-on-error' \
  <"$ARCHIVE"; then
  echo "restore: failed; the database is unchanged (single transaction). Services stay stopped." >&2
  exit 1
fi

echo "restore: re-applying runtime grants and audit restrictions"
compose run --rm --no-deps db-finalize >/dev/null

echo "restore: starting services and applying any newer migrations"
compose up -d --wait --wait-timeout 180

compose ps
cat <<'EOF'
restore: complete.
Next steps: confirm /api/health/ready, sign in, and spot-check asset and audit counts against
the backup notes. Record the drill or incident in the operations log.
EOF
