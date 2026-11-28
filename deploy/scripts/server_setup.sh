#!/usr/bin/env bash
# One-time preparation of a fresh Hostinger VPS (Ubuntu 24.04 LTS) for DataPilot.
# REVIEW BEFORE RUNNING. Safe to re-run (idempotent).
#
#   sudo bash deploy/scripts/server_setup.sh YOUR_LINUX_USER            # standard setup
#   sudo bash deploy/scripts/server_setup.sh YOUR_LINUX_USER --gvisor   # + gVisor sandbox runtime
#
# What it does:
#   1. updates the system and enables automatic security updates
#   2. installs Docker Engine + Compose plugin from Docker's official repository
#   3. installs Nginx, Certbot, Git, UFW and Fail2ban
#   4. firewall: allows only SSH, HTTP (80) and HTTPS (443)
#   5. creates /srv/datapilot/outputs (shared data) and /var/www/certbot (certificate challenges)
#   6. adds YOUR_LINUX_USER to the docker group (note: docker group = root-equivalent on this host)
#   7. optional: installs gVisor (runsc) and registers it as a Docker runtime
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then echo "Run with sudo."; exit 1; fi
DEPLOY_USER="${1:-${SUDO_USER:-}}"
WITH_GVISOR="no"; [ "${2:-}" = "--gvisor" ] && WITH_GVISOR="yes"
if [ -z "$DEPLOY_USER" ] || ! id "$DEPLOY_USER" >/dev/null 2>&1; then
  echo "Usage: sudo bash $0 YOUR_LINUX_USER [--gvisor]   (the user must already exist)"; exit 1
fi
. /etc/os-release
if [ "${ID}" != "ubuntu" ]; then echo "This script targets Ubuntu (found ${ID})."; exit 1; fi
export DEBIAN_FRONTEND=noninteractive

echo "==> 1/7 System update + automatic security updates"
apt-get update -y
apt-get upgrade -y
apt-get install -y ca-certificates curl gnupg git ufw nginx certbot fail2ban unattended-upgrades apache2-utils
dpkg-reconfigure -f noninteractive unattended-upgrades

echo "==> 2/7 Docker Engine + Compose plugin (official repository)"
if ! command -v docker >/dev/null 2>&1; then
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${VERSION_CODENAME} stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update -y
  apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi
systemctl enable --now docker
docker --version && docker compose version

echo "==> 3/7 Docker log rotation (host-wide default)"
if [ ! -f /etc/docker/daemon.json ]; then
  cat > /etc/docker/daemon.json <<'JSON'
{ "log-driver": "json-file", "log-opts": { "max-size": "10m", "max-file": "3" } }
JSON
  systemctl restart docker
fi

echo "==> 4/7 Firewall: SSH, HTTP, HTTPS only"
ufw allow OpenSSH
ufw allow 'Nginx Full'
ufw --force enable
ufw status verbose

echo "==> 5/7 Data and certificate-challenge folders"
mkdir -p /srv/datapilot/outputs /var/www/certbot
systemctl enable --now nginx fail2ban

echo "==> 6/7 Docker access for ${DEPLOY_USER}"
usermod -aG docker "$DEPLOY_USER"
echo "    ${DEPLOY_USER} must log out and back in for the docker group to take effect."

if [ "$WITH_GVISOR" = "yes" ]; then
  echo "==> 7/7 gVisor (runsc) sandbox runtime"
  if ! command -v runsc >/dev/null 2>&1; then
    curl -fsSL https://gvisor.dev/archive.key | gpg --dearmor -o /usr/share/keyrings/gvisor-archive-keyring.gpg
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/gvisor-archive-keyring.gpg] https://storage.googleapis.com/gvisor/releases release main" \
      > /etc/apt/sources.list.d/gvisor.list
    apt-get update -y && apt-get install -y runsc
  fi
  runsc install          # registers "runsc" in /etc/docker/daemon.json
  systemctl restart docker
  docker run --rm --runtime=runsc hello-world >/dev/null && echo "    gVisor works. Set SANDBOX_RUNTIME=runsc in .env"
else
  echo "==> 7/7 gVisor skipped (re-run with --gvisor to add it)"
fi

echo
echo "Done. Next: log out/in as ${DEPLOY_USER}, clone the project and follow docs/DEPLOYMENT_HOSTINGER.md step 5."
