#!/usr/bin/env bash
# Run the app without Docker (macOS / Linux). Templates go to SQLite unless DATABASE_URL is set in .env.
#   ./scripts/run_local.sh            # install (first time) + start on http://127.0.0.1:8000
#   ./scripts/run_local.sh --check    # install + run the test suite, do not start
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT=$(pwd)
APP="$ROOT/apps/ocr-service"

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

if [ ! -x "$ROOT/.venv/bin/python" ]; then
  "$PY" -m venv "$ROOT/.venv"
fi
VPY="$ROOT/.venv/bin/python"
if [ ! -f "$ROOT/.venv/.installed" ] || [ "$APP/requirements.txt" -nt "$ROOT/.venv/.installed" ]; then
  "$VPY" -m pip install -q --upgrade pip
  "$VPY" -m pip install -q -r "$APP/requirements-dev.txt"
  # rapidocr pulls the GUI build of OpenCV; keep only the headless one
  "$VPY" -m pip uninstall -q -y opencv-python || true
  "$VPY" -m pip install -q --force-reinstall --no-deps opencv-python-headless
  touch "$ROOT/.venv/.installed"
fi
"$VPY" -c "import cv2, rapidocr_onnxruntime, xlwt, xlrd, psycopg, fastapi" || { echo "Cài thư viện lỗi" >&2; exit 1; }

# load .env (KEY=VALUE lines) if present
if [ -f "$ROOT/.env" ]; then
  set -a; . "$ROOT/.env"; set +a
fi
export DATA_DIR="${DATA_DIR:-$ROOT/data}"
mkdir -p "$DATA_DIR"

if [ "${1:-}" = "--check" ]; then
  cd "$APP" && exec "$VPY" -m pytest -q
fi
cd "$APP"
exec "$VPY" -m uvicorn main:app --host "${APP_BIND:-127.0.0.1}" --port "${APP_PORT:-8000}" --proxy-headers --forwarded-allow-ips '*'
