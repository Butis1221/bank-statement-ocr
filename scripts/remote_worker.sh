#!/usr/bin/env bash
# Run the remote OCR worker on this machine (see apps/ocr-service/remote_worker.py).
# Needs: .venv with apps/ocr-service/requirements.txt (./scripts/run_local.sh --check creates it),
# Tesseract (brew install tesseract), cloudflared (brew install cloudflared), and .env.worker:
#   DATABASE_URL=<the deployment's Postgres>   API_URL=https://<deployment>   WORKER_TOKEN=<token>
# Stop with Ctrl+C (or kill): the worker unregisters itself.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT=$(pwd)
[ -f "$ROOT/.env.worker" ] || { echo "Thiếu .env.worker (xem đầu file này)" >&2; exit 1; }
command -v tesseract >/dev/null || { echo "Cần Tesseract: brew install tesseract" >&2; exit 1; }
command -v cloudflared >/dev/null || { echo "Cần cloudflared: brew install cloudflared" >&2; exit 1; }
set -a; . "$ROOT/.env.worker"; set +a
# Measured on an 8-core Apple Silicon Mac (scripts in DEPLOY_LOCAL.md 10c): ONNX Runtime already uses every
# core for one page (≈5 s/page), so 2 pages at a time gains a little and more only costs memory; the cell
# re-reading step scales with OCR_WORKERS. CoreML acceleration was slower (shapes change per page).
CORES=$(sysctl -n hw.perflevel0.physicalcpu 2>/dev/null || nproc 2>/dev/null || echo 4)
export OCR_WORKERS="${OCR_WORKERS:-$(( CORES > 1 ? CORES : 2 ))}"
export OCR_THREADS="${OCR_THREADS:-0}"
export OCR_PAGE_WORKERS="${OCR_PAGE_WORKERS:-2}"
mkdir -p "$DATA_DIR"
cd "$ROOT/apps/ocr-service"
exec "$ROOT/.venv/bin/python" -m remote_worker
