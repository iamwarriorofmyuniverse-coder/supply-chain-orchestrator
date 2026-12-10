#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT_DIR"

echo "[1/5] Installing Docker, Compose v2, and firewall persistence..."
export DEBIAN_FRONTEND=noninteractive
echo "iptables-persistent iptables-persistent/autosave_v4 boolean true" | sudo debconf-set-selections
echo "iptables-persistent iptables-persistent/autosave_v6 boolean true" | sudo debconf-set-selections
sudo apt-get update -y
sudo apt-get install -y docker.io docker-compose-v2 iptables-persistent ca-certificates curl

sudo systemctl enable --now docker
if ! groups "$USER" | grep -qw docker; then
  sudo usermod -aG docker "$USER" || true
fi

DOCKER_CMD="docker"
if ! docker info >/dev/null 2>&1; then
  DOCKER_CMD="sudo docker"
fi

echo "[2/5] Opening OCI OS firewall (iptables) ports 80 and 443..."
for port in 80 443; do
  if ! sudo iptables -C INPUT -m state --state NEW -p tcp --dport "$port" -j ACCEPT 2>/dev/null; then
    reject_line="$(sudo iptables -L INPUT --line-numbers -n | awk '/REJECT|DROP/ {print $1; exit}')"
    if [ -n "${reject_line:-}" ]; then
      sudo iptables -I INPUT "$reject_line" -m state --state NEW -p tcp --dport "$port" -j ACCEPT
    else
      sudo iptables -A INPUT -m state --state NEW -p tcp --dport "$port" -j ACCEPT
    fi
  fi
done
sudo netfilter-persistent save >/dev/null

if [ "${INSTALL_OLLAMA:-false}" = "true" ]; then
  echo "[3/5] Installing Ollama and pulling qwen2.5:3b on ARM64 CPU..."
  if ! command -v ollama >/dev/null 2>&1; then
    curl -fsSL https://ollama.com/install.sh | sh
  fi
  sudo systemctl enable --now ollama || true
  ollama pull "${OLLAMA_MODEL:-qwen2.5:3b}"
else
  echo "[3/5] Skipping Ollama install (set INSTALL_OLLAMA=true to pull qwen2.5:3b)."
fi

echo "[4/5] Preparing environment and persistent data directory..."
mkdir -p "$ROOT_DIR/data"
if [ ! -f "$ROOT_DIR/.env" ]; then
  cp "$ROOT_DIR/.env.example" "$ROOT_DIR/.env"
  chmod 600 "$ROOT_DIR/.env"
fi
if [ -n "${PUBLIC_DOMAIN:-}" ]; then
  if grep -q '^PUBLIC_DOMAIN=' "$ROOT_DIR/.env"; then
    sed -i "s|^PUBLIC_DOMAIN=.*|PUBLIC_DOMAIN=${PUBLIC_DOMAIN}|" "$ROOT_DIR/.env"
  else
    printf '\nPUBLIC_DOMAIN=%s\n' "$PUBLIC_DOMAIN" >> "$ROOT_DIR/.env"
  fi
fi

echo "[5/5] Building and starting Supply Chain Control Tower containers..."
$DOCKER_CMD compose \
  --env-file "$ROOT_DIR/.env" \
  -f "$ROOT_DIR/deploy/oci/docker-compose.oci.yml" \
  up -d --build

PUBLIC_IP="$(curl -fsS --max-time 3 https://checkip.amazonaws.com 2>/dev/null || echo "<OCI_PUBLIC_IP>")"
echo ""
echo "Deployment complete!"
if [ -n "${PUBLIC_DOMAIN:-}" ]; then
  echo "Permanent HTTPS URL: https://${PUBLIC_DOMAIN}"
else
  echo "Live HTTP URL:       http://${PUBLIC_IP}"
  echo "To upgrade to automatic HTTPS, run with: PUBLIC_DOMAIN=<your-domain.duckdns.org>"
fi
