#!/usr/bin/env bash
# Push this checkout to the reminder container and restart it.
# /etc/reminder.env and database are never touched.
set -euo pipefail
host=${1:-root@reminder}
cd "$(dirname "$0")/.."
rsync -a --delete --exclude .venv --exclude __pycache__ \
  app static requirements.lock deploy "$host:/opt/reminder-service/" 
ssh "$host" 'set -e; cd /opt/reminder-service
  [ -d .venv ] || python3 -m venv .venv
  .venv/bin/pip install -q -r requirements.lock
  install -m644 deploy/reminder.service /etc/systemd/system/reminder.service
  systemctl daemon-reload; systemctl enable -q reminder; systemctl restart reminder
  for _ in $(seq 20); do
    curl -fsS http://127.0.0.1:8765/api/healthz && echo && exit 0; sleep 1
  done
  journalctl -u reminder -n 30 --no-pager; exit 1'
