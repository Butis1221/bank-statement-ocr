#!/usr/bin/env bash
# Run without Docker (macOS / Linux): the Python OCR worker (127.0.0.1:8100) + the Go API (APP_PORT).
# Needs Go 1.24+, Python 3.10-3.12, Tesseract and a Postgres (DATABASE_URL in .env).
#   ./scripts/run_local.sh            # install (first time) + start on http://127.0.0.1:8000
#   ./scripts/run_local.sh --check    # install + run the Python and Go test suites, do not start
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT=$(pwd)
OCR="$ROOT/apps/ocr-service"

PY=""
for c in python3.12 python3.11 python3.10; do
  if command -v "$c" >/dev/null 2>&1; then PY="$c"; break; fi
done
if [ -z "$PY" ]; then
  echo "Cần Python 3.10-3.12 (RapidOCR chưa hỗ trợ 3.13). macOS: brew install python@3.12 · Ubuntu: apt install python3.12-venv" >&2
  exit 1
fi
if ! command -v tesseract >/dev/null 2>&1; then
  echo "Cần Tesseract. macOS: brew install tesseract tesseract-lang · Ubuntu: apt install tesseract-ocr tesseract-ocr-vie" >&2
  exit 1
fi
if ! command -v go >/dev/null 2>&1; then
  echo "Cần Go 1.24+. macOS: brew install go · Ubuntu: apt install golang (hoặc https://go.dev/dl)" >&2
  exit 1
fi

if [ ! -x "$ROOT/.venv/bin/python" ]; then
  "$PY" -m venv "$ROOT/.venv"
fi
VPY="$ROOT/.venv/bin/python"
if [ ! -f "$ROOT/.venv/.installed" ] || [ "$OCR/requirements.txt" -nt "$ROOT/.venv/.installed" ]; then
  "$VPY" -m pip install -q --upgrade pip
  "$VPY" -m pip install -q -r "$OCR/requirements-dev.txt"
  # rapidocr pulls the GUI build of OpenCV; keep only the headless one
  "$VPY" -m pip uninstall -q -y opencv-python || true
  "$VPY" -m pip install -q --force-reinstall --no-deps opencv-python-headless
  touch "$ROOT/.venv/.installed"
fi
"$VPY" -c "import cv2, rapidocr_onnxruntime, xlwt, xlrd, psycopg, fastapi" || { echo "Cài thư viện lỗi" >&2; exit 1; }

if [ "${1:-}" = "--check" ]; then
  (cd "$OCR" && DATABASE_URL= "$VPY" -m pytest -q)
  (cd "$ROOT/apps/api" && go vet ./... && go test ./...)
  exit 0
fi

# load .env (KEY=VALUE lines) if present
if [ -f "$ROOT/.env" ]; then
  set -a; . "$ROOT/.env"; set +a
fi
if [ -z "${DATABASE_URL:-}" ]; then
  echo "Cần DATABASE_URL=postgresql://... trong .env (template và hàng đợi job nằm trong Postgres)." >&2
  exit 1
fi
export DATA_DIR="${DATA_DIR:-$ROOT/data}"
export INTERNAL_TOKEN="${INTERNAL_TOKEN:-$("$VPY" -c 'import secrets; print(secrets.token_hex(16))')}"
export OCR_URL="http://127.0.0.1:8100" WEB_DIR="$ROOT/apps/web"
export API_ADDR="${APP_BIND:-127.0.0.1}:${APP_PORT:-8000}"
mkdir -p "$DATA_DIR"

(cd "$ROOT/apps/api" && go build -o "$ROOT/.venv/saoke-api" .)
(cd "$OCR" && exec "$VPY" -m uvicorn main:app --host 127.0.0.1 --port 8100) &
WORKER=$!
trap 'kill $WORKER 2>/dev/null || true' EXIT INT TERM
"$ROOT/.venv/saoke-api"
