# MarriGold — Deployment Runbook

Single-VPS deployment. All backend. Frontend on Vercel.

## Architecture
┌──────────────┐
HTTPS │ Caddy │ auto-TLS, reverse proxy
(443) ─────────▶ │ :443 │
└──────┬───────┘
│ unix socket
┌──────▼───────┐
│ gunicorn │ marrigold-api.service
│ (2 workers) │ runs as marrigold user
└──────┬───────┘
│
┌─────────────┴─────────────┐
│ │
┌──────▼───────┐ ┌──────▼───────┐
│ PostgreSQL │ │ Procrastinate│ marrigold-worker.service
│ :5432 │ │ worker │
└──────────────┘ └───────────────┘

text

- **API:** `api.marrigold.com.ng` → Caddy → gunicorn (unix socket)
- **Admin:** same origin, `/admin/*`
- **Static files:** Caddy serves `/srv/marrigold/backend/staticfiles` directly
- **Worker:** separate systemd unit, runs Procrastinate with scheduler
- **DB:** Postgres 16 on the same VPS, tuned for 1 GB RAM

## First-time deploy

### 1. Provision the VPS

- **Provider:** Hetzner CX11 or DigitalOcean basic droplet (1 vCPU, 1 GB RAM, 25 GB SSD)
- **OS:** Ubuntu 24.04 LTS
- **Region:** closest to Lagos — Hetzner has no Africa region; DigitalOcean has `fra` (Frankfurt, ~100ms RTT) and `lon` (London, ~90ms RTT). **Recommended: DigitalOcean `lon1`** for the best Lagos latency
- **DNS:** point `api.marrigold.com.ng` A-record to the VPS IP

### 2. System setup (as root)

```bash
# Updates
apt update && apt upgrade -y

# Create deploy user
adduser --disabled-password --gecos "" marrigold
usermod -aG sudo marrigold

# Install packages
apt install -y \
    python3.13 python3.13-venv python3.13-dev \
    postgresql-16 postgresql-contrib-16 \
    caddy \
    git curl build-essential libpq-dev \
    awscli \
    ufw

# Firewall
ufw default deny incoming
ufw default allow outgoing
ufw allow ssh
ufw allow 80/tcp
ufw allow 443/tcp
ufw --force enable

# Fail2ban (SSH brute force)
apt install -y fail2ban
systemctl enable --now fail2ban