#!/usr/bin/env bash
# MarriGold — deploy script.
# Run as the marrigold user from any directory; script cds itself.
#
# Usage:
#   ./deploy/deploy.sh           # deploy current git HEAD
#   ./deploy/deploy.sh --force   # deploy even if tests fail (escape hatch)
#
# Exit codes:
#   0  success
#   1  deployment failed (leaves previous version running)
#   2  bad input

set -euo pipefail

REPO_ROOT="/srv/marrigold"
BACKEND_DIR="$REPO_ROOT/backend"
VENV="$BACKEND_DIR/.venv"
SERVICE_API="marrigold-api"
SERVICE_WORKER="marrigold-worker"
FORCE=0

for arg in "$@"; do
    case "$arg" in
        --force) FORCE=1 ;;
        *) echo "unknown arg: $arg" >&2; exit 2 ;;
    esac
done

# --- Preflight checks ---
if [ ! -d "$REPO_ROOT/.git" ]; then
    echo "ERROR: $REPO_ROOT is not a git repo" >&2
    exit 1
fi
if [ ! -x "$VENV/bin/python" ]; then
    echo "ERROR: venv missing at $VENV" >&2
    exit 1
fi

cd "$REPO_ROOT"

echo "=== 1. Pull latest ==="
git fetch --all
git reset --hard origin/main
NEW_SHA=$(git rev-parse HEAD)
echo "deploying $NEW_SHA"

echo "=== 2. Install dependencies ==="
"$VENV/bin/pip" install --upgrade pip wheel setuptools
"$VENV/bin/pip" install -e "$BACKEND_DIR"

echo "=== 3. Run tests (skip with --force) ==="
if [ "$FORCE" -eq 1 ]; then
    echo "WARNING: skipping tests (--force)"
else
    cd "$BACKEND_DIR"
    if ! "$VENV/bin/pytest" --tb=short -q; then
        echo "ERROR: tests failed, aborting deploy" >&2
        exit 1
    fi
    if ! "$VENV/bin/ruff" check apps/ tests/; then
        echo "ERROR: ruff failed, aborting deploy" >&2
        exit 1
    fi
    cd "$REPO_ROOT"
fi

echo "=== 4. Migrate database ==="
cd "$BACKEND_DIR"
"$VENV/bin/python" manage.py migrate --noinput

echo "=== 5. Collect static files ==="
"$VENV/bin/python" manage.py collectstatic --noinput --clear

echo "=== 6. Restart services ==="
sudo systemctl restart "$SERVICE_API"
sudo systemctl restart "$SERVICE_WORKER"
sudo systemctl daemon-reload

echo "=== 7. Wait for API to be ready ==="
for i in $(seq 1 30); do
    if curl -sf http://127.0.0.1:8000/api/healthz >/dev/null 2>&1 \
       || curl -sf --unix-socket /run/marrigold/api.sock http://localhost/api/healthz >/dev/null 2>&1; then
        echo "API is up"
        break
    fi
    if [ "$i" -eq 30 ]; then
        echo "ERROR: API did not become healthy in 30s" >&2
        sudo systemctl status "$SERVICE_API" --no-pager || true
        exit 1
    fi
    sleep 1
done

echo "=== 8. Health summary ==="
curl -sS --unix-socket /run/marrigold/api.sock http://localhost/api/healthz || true
echo
curl -sS --unix-socket /run/marrigold/api.sock http://localhost/api/readyz || true
echo

echo "=== Deploy complete ==="
echo "commit: $NEW_SHA"
echo "services: $(sudo systemctl is-active "$SERVICE_API") / $(sudo systemctl is-active "$SERVICE_WORKER")"