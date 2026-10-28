#!/usr/bin/env sh
set -eu
cd "$(dirname "$0")/.."
.venv/bin/ruff check backend scripts
.venv/bin/ruff format --check backend scripts
.venv/bin/bandit -r backend -x backend/inventory/tests.py,backend/inventory/test_auditforward.py,backend/inventory/test_monitoring.py,backend/accounts/tests.py,backend/accounts/test_helpers.py,backend/cloudsync/tests.py,backend/cloudsync/test_business.py,backend/reminders/tests.py,backend/config/tests.py -q
python3 scripts/check_secrets.py
.venv/bin/python -m unittest discover -s scripts -p 'test_*.py'
docker compose config --quiet
docker compose exec -T api python manage.py check
docker compose exec -T api python manage.py makemigrations --check --dry-run
docker compose exec -T api python manage.py test config inventory accounts cloudsync reminders --noinput
cd frontend
npm run build
./node_modules/.bin/prettier --check 'src/**/*.{vue,ts,css}' '*.json' '*.ts' '*.html' 'tests/*.ts'
