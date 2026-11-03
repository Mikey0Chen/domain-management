#!/usr/bin/env sh
set -eu
cd "$(dirname "$0")/.."
.venv/bin/ruff check backend scripts
.venv/bin/ruff format --check backend scripts
.venv/bin/bandit -r backend -x backend/inventory/tests.py,backend/inventory/test_auditforward.py,backend/inventory/test_monitoring.py,backend/accounts/tests.py,backend/accounts/test_helpers.py,backend/cloudsync/tests.py,backend/cloudsync/test_business.py,backend/cloudsync/test_tencent.py,backend/reminders/tests.py,backend/config/tests.py -q
python3 scripts/check_secrets.py
.venv/bin/python -m unittest discover -s scripts -p 'test_*.py'
docker compose config --quiet
# The production stack is never started by the dev checks, but its wiring is still asserted
# statically here. This guards the defect the phase 6 drill found: /api/v1/ops/status reads the
# backup state file, so every service that serves it has to mount the state directory. The dev
# compose file is used above; this renders the production one with placeholder values so no real
# deployment inputs are needed. ENV_FILE=/dev/null stands in for the host env file.
API_IMAGE=check WEB_IMAGE=check DJANGO_ALLOWED_HOSTS=check.example \
  CSRF_TRUSTED_ORIGINS=https://check.example ENV_FILE=/dev/null \
  docker compose -f deploy/compose.prod.yaml config --format json | python3 -c '
import json
import sys

config = json.load(sys.stdin)
target = "/run/backup_state"
for name in ("api", "worker"):
    service = config["services"][name]
    mounted = [volume.get("target") for volume in (service.get("volumes") or [])]
    if target not in mounted:
        raise SystemExit("check: service %s does not mount %s" % (name, target))
    if service.get("environment", {}).get("BACKUP_STATE_FILE") != target + "/last_backup.json":
        raise SystemExit("check: service %s has an unexpected BACKUP_STATE_FILE" % name)
'
docker compose exec -T api python manage.py check
docker compose exec -T api python manage.py makemigrations --check --dry-run
docker compose exec -T api python manage.py test config inventory accounts cloudsync reminders --noinput
cd frontend
npm run build
./node_modules/.bin/prettier --check 'src/**/*.{vue,ts,css}' '*.json' '*.ts' '*.html' 'tests/*.ts'
