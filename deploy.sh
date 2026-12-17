#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_USER="$(whoami)"

echo "==> Updating apt and installing system packages..."
sudo apt update
sudo apt install -y python3-venv python3-pip nginx certbot python3-certbot-nginx

echo "==> Setting up Python virtual environment in $PROJECT_DIR/venv..."
cd "$PROJECT_DIR"
python3 -m venv venv
"$PROJECT_DIR/venv/bin/pip" install --upgrade pip
"$PROJECT_DIR/venv/bin/pip" install -r "$PROJECT_DIR/requirements.txt"

echo "==> Creating systemd service /etc/systemd/system/eventease.service..."
sudo tee /etc/systemd/system/eventease.service > /dev/null <<EOF
[Unit]
Description=Gunicorn instance to serve EventEase Flask App
After=network.target

[Service]
User=$APP_USER
Group=www-data
WorkingDirectory=$PROJECT_DIR
Environment="PATH=$PROJECT_DIR/venv/bin"
ExecStart=$PROJECT_DIR/venv/bin/gunicorn --workers 2 --bind 127.0.0.1:5001 app:app
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable eventease
sudo systemctl restart eventease

echo "==> Configuring Nginx reverse proxy..."
sudo cp "$PROJECT_DIR/nginx_eventease.conf" /etc/nginx/sites-available/eventease
sudo ln -sf /etc/nginx/sites-available/eventease /etc/nginx/sites-enabled/eventease
if [ -e /etc/nginx/sites-enabled/default ]; then
    sudo rm -f /etc/nginx/sites-enabled/default
fi

sudo nginx -t
sudo systemctl restart nginx

echo ""
echo "================================================================="
echo "EventEase is deployed and running behind Nginx on port 80!"
echo "To enable HTTPS with Certbot, run:"
echo "  sudo certbot --nginx -d events.awswithlokesh.xyz"
echo "================================================================="
