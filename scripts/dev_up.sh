#!/usr/bin/env sh
set -eu
cd "$(dirname "$0")/.."
python3 scripts/init_dev.py
python3 scripts/init_preview_tls.py
docker compose config --quiet
docker compose build api web
docker compose up -d --wait --wait-timeout 120
docker compose exec -T api python manage.py seed_demo
docker compose ps
printf '\nDevelopment environment ready. Default URL: https://127.0.0.1:8088\n'
