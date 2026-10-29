#!/usr/bin/env sh
# Nightly database backup for the domain management deployment.
#
# Runs from cron on the application host, not inside a container. It reads the deployment env
# file for paths and identities, dumps with the database owner identity (the bootstrap
# superuser of the self-hosted database, used only by operator tooling, never by the
# application), verifies the archive is listable, optionally encrypts it with a company GPG
# key, prunes old archives and writes the state file the worker reads for backup freshness
# alerts.
#
#   ENV_FILE=/etc/domain-management/env sh scripts/backup.sh
#
# The Compose project name comes from deploy/compose.prod.yaml; set COMPOSE_PROJECT_NAME when
# the stack was started under a different name.
#
# Exit 0 means a verified archive is in place. On failure the state file records the failure so
# the monitoring module raises the backup alert, and previous archives are never deleted.

set -eu

REPO_DIR=$(cd "$(dirname "$0")/.." && pwd)
ENV_FILE=${ENV_FILE:-/etc/domain-management/env}
COMPOSE_FILE=${COMPOSE_FILE:-$REPO_DIR/deploy/compose.prod.yaml}

if [ ! -r "$ENV_FILE" ]; then
  echo "backup: cannot read ENV_FILE=$ENV_FILE" >&2
  exit 2
fi
set -a
. "$ENV_FILE"
set +a

DB_NAME=${DB_NAME:-domain_management}
DB_OWNER_USER=${DB_OWNER_USER:-domain_owner}
BACKUP_DIR=${BACKUP_DIR:-/var/lib/domain-management/backups}
STATE_DIR=${STATE_DIR:-/var/lib/domain-management/state}
BACKUP_KEEP=${BACKUP_KEEP:-14}
STATE_FILE=$STATE_DIR/last_backup.json

umask 077
mkdir -p "$BACKUP_DIR" "$STATE_DIR"
# The worker runs as an unprivileged user and reads the state file through a read-only mount.
# The file holds no secret values (name, size, digest, timestamps), unlike the archives.
chmod 0755 "$STATE_DIR"

STAMP=$(date -u +%Y%m%dT%H%M%SZ)
if [ -n "${BACKUP_GPG_RECIPIENT:-}" ]; then
  NAME="$DB_NAME-$STAMP.dump.gpg"
else
  NAME="$DB_NAME-$STAMP.dump"
fi
TARGET="$BACKUP_DIR/$NAME"
PARTIAL="$BACKUP_DIR/.$NAME.partial"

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

write_state() {
  BACKUP_STATUS=$1 BACKUP_ERROR=${2:-} BACKUP_NAME=$NAME BACKUP_TARGET=$TARGET \
    DATABASE=$DB_NAME STATE_FILE=$STATE_FILE python3 - <<'PY'
import datetime
import hashlib
import json
import os
from pathlib import Path

status = os.environ["BACKUP_STATUS"]
target = Path(os.environ["BACKUP_TARGET"])
state = {
    "version": 1,
    "status": status,
    "database": os.environ["DATABASE"],
    "file": os.environ["BACKUP_NAME"],
    "finished_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
    "error": os.environ.get("BACKUP_ERROR", ""),
    "encrypted": target.suffix == ".gpg",
    "verified": status == "success",
}
if status == "success" and target.is_file():
    digest = hashlib.sha256()
    with target.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    state["bytes"] = target.stat().st_size
    state["sha256"] = digest.hexdigest()
path = Path(os.environ["STATE_FILE"])
temporary = path.with_name(path.name + ".tmp")
temporary.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n")
temporary.chmod(0o644)
os.replace(temporary, path)
PY
}

fail() {
  rm -f "$PARTIAL"
  write_state failed "$1"
  echo "backup: failed ($1)" >&2
  exit 1
}

# pg_dump runs inside the database container, where the owner password arrives as a Compose
# secret; it never appears in a host command line or process listing.
if ! compose exec -T -e DB_OWNER_USER="$DB_OWNER_USER" -e DB_NAME="$DB_NAME" db sh -c \
  'PGPASSWORD="$(cat /run/secrets/db_owner_password)" pg_dump -U "$DB_OWNER_USER" -d "$DB_NAME" --format=custom' \
  >"$PARTIAL"; then
  fail pg_dump_failed
fi
[ -s "$PARTIAL" ] || fail empty_archive
if ! compose exec -T db pg_restore --list <"$PARTIAL" >/dev/null; then
  fail verify_failed
fi

if [ -n "${BACKUP_GPG_RECIPIENT:-}" ]; then
  if ! gpg --batch --yes --trust-model always \
    --encrypt --recipient "$BACKUP_GPG_RECIPIENT" --output "$TARGET" "$PARTIAL"; then
    fail encrypt_failed
  fi
  rm -f "$PARTIAL"
else
  mv "$PARTIAL" "$TARGET"
fi
chmod 600 "$TARGET"

write_state success ""

if [ "$BACKUP_KEEP" -gt 0 ]; then
  # Newest first; everything past the retention count goes. Timestamped names contain no spaces.
  for old in $(ls -1t "$BACKUP_DIR/$DB_NAME"-*.dump* 2>/dev/null | tail -n +$((BACKUP_KEEP + 1))); do
    if [ "$old" = "$TARGET" ]; then
      continue
    fi
    rm -f -- "$old"
  done
fi

echo "backup: $TARGET ($(wc -c <"$TARGET") bytes, keeping $BACKUP_KEEP)"
