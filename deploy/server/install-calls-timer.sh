#!/usr/bin/env bash
# One-time, run with sudo on the server (Session Manager): installs a systemd timer that reads Smartflo's call
# records every 5 minutes and keeps the Marketing calls nobody answered, so Dials and the connect rate are true.
#   sudo bash /opt/crm/current/server-tools/install-calls-timer.sh
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Run with sudo." >&2; exit 1; }

cat > /etc/systemd/system/crm-calls-pull.service <<'UNIT'
[Unit]
Description=AlphaRupee CRM: read Smartflo call records for Marketing (read-only)
After=network-online.target
ConditionPathExists=/opt/crm/current/backend/manage.py

[Service]
Type=oneshot
User=deploy
Group=deploy
WorkingDirectory=/opt/crm/current/backend
EnvironmentFile=/opt/crm/shared/.env
ExecStart=/opt/crm/current/venv/bin/python manage.py pull_calls
TimeoutStartSec=600
NoNewPrivileges=true
PrivateTmp=true
UNIT

cat > /etc/systemd/system/crm-calls-pull.timer <<'UNIT'
[Unit]
Description=Run the CRM call-records pull every 5 minutes

[Timer]
OnBootSec=2min
OnUnitActiveSec=5min
Persistent=true

[Install]
WantedBy=timers.target
UNIT

systemctl daemon-reload
systemctl enable --now crm-calls-pull.timer
systemctl list-timers crm-calls-pull.timer --no-pager
