#!/usr/bin/env bash
# Install the remote OCR worker as a macOS LaunchAgent: it starts when you log in and is restarted if
# it stops. ProcessType Standard: "Background" would confine OCR to the efficiency cores (measured 4x slower). Run it from the copy of the repository the worker should use (it must stay where it is).
#   ./scripts/install_remote_worker_macos.sh             install (or update) and start
#   ./scripts/install_remote_worker_macos.sh --uninstall stop and remove
# Needs .env.worker in the repository root (see scripts/remote_worker.sh), Homebrew tesseract + cloudflared.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT=$(pwd)
LABEL=com.saoke.remote-worker
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG_DIR="$HOME/.saoke-worker"
DOMAIN="gui/$(id -u)"

if [ "${1:-}" = "--uninstall" ]; then
  launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
  rm -f "$PLIST"
  echo "Đã gỡ $LABEL"
  exit 0
fi

[ -f "$ROOT/.env.worker" ] || { echo "Thiếu $ROOT/.env.worker" >&2; exit 1; }
chmod 600 "$ROOT/.env.worker"
for c in tesseract cloudflared; do
  command -v "$c" >/dev/null || { echo "Cần $c: brew install $c" >&2; exit 1; }
done

# Python environment for the worker (uv when available: fast, brings its own Python 3.12)
if [ ! -x "$ROOT/.venv/bin/python" ]; then
  if command -v uv >/dev/null; then
    uv venv -q --python 3.12 "$ROOT/.venv"
  else
    python3.12 -m venv "$ROOT/.venv"
  fi
fi
if [ ! -f "$ROOT/.venv/.installed" ] || [ "$ROOT/apps/ocr-service/requirements.txt" -nt "$ROOT/.venv/.installed" ]; then
  if command -v uv >/dev/null; then
    uv pip install -q --python "$ROOT/.venv/bin/python" -r "$ROOT/apps/ocr-service/requirements.txt"
    uv pip uninstall -q --python "$ROOT/.venv/bin/python" opencv-python || true
    uv pip install -q --python "$ROOT/.venv/bin/python" --reinstall --no-deps opencv-python-headless
  else
    "$ROOT/.venv/bin/python" -m pip install -q -r "$ROOT/apps/ocr-service/requirements.txt"
    "$ROOT/.venv/bin/python" -m pip uninstall -q -y opencv-python || true
    "$ROOT/.venv/bin/python" -m pip install -q --force-reinstall --no-deps opencv-python-headless
  fi
  touch "$ROOT/.venv/.installed"
fi
"$ROOT/.venv/bin/python" -c "import cv2, rapidocr_onnxruntime, psycopg, httpx, fastapi" \
  || { echo "Cài thư viện lỗi" >&2; exit 1; }

mkdir -p "$LOG_DIR" "$HOME/Library/LaunchAgents"
BREW_PREFIX=$(brew --prefix 2>/dev/null || echo /opt/homebrew)
cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>$ROOT/scripts/remote_worker.sh</string></array>
  <key>WorkingDirectory</key><string>$ROOT</string>
  <key>EnvironmentVariables</key><dict>
    <key>PATH</key><string>$BREW_PREFIX/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>ProcessType</key><string>Standard</string>
  <key>StandardOutPath</key><string>$LOG_DIR/worker.log</string>
  <key>StandardErrorPath</key><string>$LOG_DIR/worker.log</string>
</dict>
</plist>
PLIST

launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
for _ in 1 2 3 4 5 6 7 8 9 10; do              # bootout finishes asynchronously
  launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1 || break
  sleep 1
done
launchctl bootstrap "$DOMAIN" "$PLIST"
launchctl enable "$DOMAIN/$LABEL"
echo "Đã cài $LABEL: tự chạy khi đăng nhập, tự khởi động lại nếu dừng."
echo "Log: $LOG_DIR/worker.log · Trạng thái: launchctl print $DOMAIN/$LABEL | grep state"
echo "Gỡ: $ROOT/scripts/install_remote_worker_macos.sh --uninstall"
