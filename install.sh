#!/usr/bin/env bash
set -euo pipefail

APP_DIR="/opt/mudassir-ec2-monitor"
ETC_DIR="/etc/mudassir-ec2-monitor"
SERVICE="mudassir-monitor"
PORT="5000"

if [[ $EUID -ne 0 ]]; then echo "Run as root: sudo bash install.sh"; exit 1; fi
if ! grep -qi "Amazon Linux" /etc/os-release; then echo "This installer is designed for Amazon Linux 2023."; exit 1; fi

echo "=== MUDASSIR ARSALAN EC2 MONITOR INSTALLER ==="
read -rsp "Set dashboard login password (minimum 12 characters): " DASH_PASS; echo
if [[ ${#DASH_PASS} -lt 12 ]]; then echo "Password must be at least 12 characters."; exit 1; fi
read -rp "AWS region [${AWS_REGION:-ap-south-1}]: " REGION
REGION="${REGION:-${AWS_REGION:-ap-south-1}}"
read -rp "EC2 instance ID (e.g. i-0123456789abcdef0; blank to configure later): " INSTANCE_ID
read -rp "Maximum CPU test duration in seconds [60]: " MAX_DURATION
MAX_DURATION="${MAX_DURATION:-60}"
if ! [[ "$MAX_DURATION" =~ ^[0-9]+$ ]] || (( MAX_DURATION < 5 || MAX_DURATION > 60 )); then echo "Duration must be 5–60 seconds."; exit 1; fi

dnf install -y python3 python3-pip nginx
id monitorapp &>/dev/null || useradd --system --home-dir "$APP_DIR" --shell /sbin/nologin monitorapp
mkdir -p "$APP_DIR" "$ETC_DIR"
cp -a app.py requirements.txt templates static "$APP_DIR/"
python3 -m venv "$APP_DIR/venv"
"$APP_DIR/venv/bin/pip" install --upgrade pip
"$APP_DIR/venv/bin/pip" install -r "$APP_DIR/requirements.txt"
chown -R monitorapp:monitorapp "$APP_DIR"

FLASK_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
cat > "$ETC_DIR/environment" <<EOF
DASHBOARD_PASSWORD=$DASH_PASS
FLASK_SECRET_KEY=$FLASK_KEY
AWS_REGION=$REGION
EC2_INSTANCE_ID=$INSTANCE_ID
MAX_CPU_TEST_SECONDS=$MAX_DURATION
MAX_CPU_DUTY=0.35
COOKIE_SECURE=0
EOF
chmod 600 "$ETC_DIR/environment"
chown root:root "$ETC_DIR/environment"
unset DASH_PASS

cat > "/etc/systemd/system/${SERVICE}.service" <<EOF
[Unit]
Description=Mudassir Arsalan EC2 Live Server Monitoring Dashboard
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=monitorapp
Group=monitorapp
WorkingDirectory=$APP_DIR
EnvironmentFile=$ETC_DIR/environment
ExecStart=$APP_DIR/venv/bin/gunicorn --workers 1 --threads 4 --timeout 30 --bind 127.0.0.1:$PORT app:app
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=$APP_DIR
UMask=0077

[Install]
WantedBy=multi-user.target
EOF

cat > /etc/nginx/conf.d/mudassir-monitor.conf <<EOF
server {
    listen 80 default_server;
    server_name _;
    server_tokens off;
    client_max_body_size 1m;
    location / {
        proxy_pass http://127.0.0.1:$PORT;
        proxy_http_version 1.1;
        proxy_set_header Host \\$host;
        proxy_set_header X-Real-IP \\$remote_addr;
        proxy_set_header X-Forwarded-For \\$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \\$scheme;
        proxy_read_timeout 35s;
    }
    add_header X-Content-Type-Options nosniff always;
    add_header X-Frame-Options DENY always;
}
EOF

nginx -t
systemctl daemon-reload
systemctl enable --now "$SERVICE"
systemctl enable --now nginx
systemctl restart nginx

echo
echo "Installation complete."
echo "Dashboard service: systemctl status $SERVICE"
echo "Application logs: journalctl -u $SERVICE -f"
echo "Environment config: $ETC_DIR/environment (root-only)"
echo "Open http://EC2_PUBLIC_IP/ after restricting inbound TCP/80 to your own public IP."
echo "Attach the CloudWatch IAM policy and set EC2_INSTANCE_ID if not entered above."
