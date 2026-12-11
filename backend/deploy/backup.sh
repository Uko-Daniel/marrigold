#!/usr/bin/env bash
# MarriGold — daily Postgres backup → Cloudflare R2.
# Triggered by deploy/backup.timer (systemd).
#
# Environment (from /etc/marrigold-backup.env):
#   R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY, R2_BUCKET, R2_ENDPOINT
#
# Retains:
#   - daily backups for 30 days
#   - weekly backups (Sunday) for 90 days
#   - monthly backups (1st) for 365 days

set -euo pipefail

DB_NAME="marrigold"
DB_USER="marrigold"
BACKUP_DIR="/var/backups/marrigold"
TIMESTAMP=$(date -u +"%Y%m%d-%H%M%S")
DAY_OF_WEEK=$(date -u +%u)   # 1..7, Sunday=7
DAY_OF_MONTH=$(date -u +%d)

# Load R2 credentials
if [ ! -f /etc/marrigold-backup.env ]; then
    echo "ERROR: /etc/marrigold-backup.env missing" >&2
    exit 1
fi
# shellcheck disable=SC1091
source /etc/marrigold-backup.env

mkdir -p "$BACKUP_DIR"
cd "$BACKUP_DIR"

# --- 1. Dump ---
DUMP_FILE="marrigold-${TIMESTAMP}.dump"
echo "dumping $DB_NAME → $DUMP_FILE"
pg_dump \
    --format=custom \
    --compress=9 \
    --no-privileges \
    --no-owner \
    -U "$DB_USER" \
    -d "$DB_NAME" \
    -f "$DUMP_FILE"

DUMP_SIZE=$(stat -c%s "$DUMP_FILE")
echo "dump size: $((DUMP_SIZE / 1024 / 1024)) MB"

# --- 2. Upload to R2 (aws-cli compatible) ---
if ! command -v aws >/dev/null 2>&1; then
    echo "ERROR: aws CLI not installed" >&2
    rm -f "$DUMP_FILE"
    exit 1
fi

export AWS_ACCESS_KEY_ID="$R2_ACCESS_KEY_ID"
export AWS_SECRET_ACCESS_KEY="$R2_SECRET_ACCESS_KEY"
export AWS_DEFAULT_REGION="auto"

R2_KEY="daily/$DUMP_FILE"

echo "uploading to r2://$R2_BUCKET/$R2_KEY"
if ! aws s3 cp "$DUMP_FILE" "s3://$R2_BUCKET/$R2_KEY" \
    --endpoint-url "$R2_ENDPOINT"; then
    echo "ERROR: upload failed, keeping local file" >&2
    exit 1
fi

# Weekly copy (Sunday only)
if [ "$DAY_OF_WEEK" = "7" ]; then
    WEEKLY_KEY="weekly/$DUMP_FILE"
    echo "uploading weekly copy → $WEEKLY_KEY"
    aws s3 cp "$DUMP_FILE" "s3://$R2_BUCKET/$WEEKLY_KEY" \
        --endpoint-url "$R2_ENDPOINT"
fi

# Monthly copy (1st of month)
if [ "$DAY_OF_MONTH" = "01" ]; then
    MONTHLY_KEY="monthly/$DUMP_FILE"
    echo "uploading monthly copy → $MONTHLY_KEY"
    aws s3 cp "$DUMP_FILE" "s3://$R2_BUCKET/$MONTHLY_KEY" \
        --endpoint-url "$R2_ENDPOINT"
fi

# --- 3. Prune local files older than 7 days ---
find "$BACKUP_DIR" -name 'marrigold-*.dump' -mtime +7 -delete
echo "local backups pruned"

# --- 4. Prune R2 daily bucket via lifecycle policy (server-side) ---
# R2 lifecycle rule is configured in the Cloudflare dashboard:
#   daily/ prefix → 30-day delete
#   weekly/ prefix → 90-day delete
#   monthly/ prefix → 365-day delete
# No CLI pruning needed — cheaper and atomic.

echo "backup complete: $DUMP_FILE"