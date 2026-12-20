#!/usr/bin/env bash
set -euo pipefail

# Alwaysdata User Program startup script for FileCodeBox (256MB RAM friendly)
APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$APP_DIR"

export APP_ENV="${APP_ENV:-production}"
export LOG_LEVEL="${LOG_LEVEL:-warning}"
export ACCESS_LOG="${ACCESS_LOG:-false}"
export MALLOC_TRIM_THRESHOLD_="${MALLOC_TRIM_THRESHOLD_:-65536}"

BIND_HOST="${IP:-${HOST:-0.0.0.0}}"
BIND_PORT="${PORT:-12345}"

# Only trust loopback and private/internal proxy networks by default to prevent
# external clients from spoofing X-Forwarded-For to bypass IP rate limits.
DEFAULT_TRUSTED_PROXIES="127.0.0.0/8,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,::1/128,fc00::/7,fe80::/10"

ACCESS_LOG_ARG="--no-access-log"
ACCESS_LOG_LOWER="$(printf '%s' "$ACCESS_LOG" | tr '[:upper:]' '[:lower:]')"
if [ "$APP_ENV" != "production" ] || [[ "$ACCESS_LOG_LOWER" =~ ^(1|true|yes|on)$ ]]; then
  ACCESS_LOG_ARG="--access-log"
fi

# Prefer local virtualenv if present
if [ -x "$APP_DIR/.venv/bin/uvicorn" ]; then
  UVICORN_BIN="$APP_DIR/.venv/bin/uvicorn"
else
  UVICORN_BIN="uvicorn"
fi

exec "$UVICORN_BIN" main:app \
  --host "$BIND_HOST" \
  --port "$BIND_PORT" \
  --workers 1 \
  --log-level "$LOG_LEVEL" \
  "$ACCESS_LOG_ARG" \
  --timeout-keep-alive 5 \
  --proxy-headers \
  --forwarded-allow-ips "${FORWARDED_ALLOW_IPS:-$DEFAULT_TRUSTED_PROXIES}"
