#!/bin/sh
# One container, two processes: the OCR worker (internal) and the API (public). If either exits,
# the container exits so the host restarts it.
set -eu
: "${INTERNAL_TOKEN:=$(python -c 'import secrets; print(secrets.token_hex(16))')}"
export INTERNAL_TOKEN
cd /app
uvicorn main:app --host 127.0.0.1 --port 8100 &
WORKER=$!
api &
API=$!
trap 'kill $WORKER $API 2>/dev/null || true' INT TERM
while kill -0 $WORKER 2>/dev/null && kill -0 $API 2>/dev/null; do sleep 2; done
kill $WORKER $API 2>/dev/null || true
exit 1
