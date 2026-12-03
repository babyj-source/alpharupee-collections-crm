#!/usr/bin/env bash
# One-time, run with sudo on the server (Session Manager): installs a systemd timer that copies the stopped LOS
# applications (Marketing's customers, with their offer terms) into the CRM every 10 minutes.
#   sudo bash /opt/crm/current/server-tools/install-los-sync-timer.sh
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Run with sudo." >&2; exit 1; }

cat > /etc/systemd/system/crm-los-sync.service <<'UNIT'
[Unit]
Description=AlphaRupee CRM: copy stopped LOS applications for Marketing (read-only)
After=network-online.target
ConditionPathExists=/opt/crm/current/backend/manage.py

[Service]
Type=oneshot
User=deploy
Group=deploy
WorkingDirectory=/opt/crm/current/backend
EnvironmentFile=/opt/crm/shared/.env
ExecStart=/opt/crm/current/venv/bin/python manage.py sync_los
TimeoutStartSec=600
NoNewPrivileges=true
PrivateTmp=true
UNIT

cat > /etc/systemd/system/crm-los-sync.timer <<'UNIT'
[Unit]
Description=Run the CRM LOS sync every 10 minutes

[Timer]
OnBootSec=2min
OnUnitActiveSec=10min
Persistent=true

[Install]
WantedBy=timers.target
UNIT

systemctl daemon-reload
systemctl enable --now crm-los-sync.timer
systemctl list-timers crm-los-sync.timer --no-pager
