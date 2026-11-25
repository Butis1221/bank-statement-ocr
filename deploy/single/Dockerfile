# Everything in ONE container: Go API (public, $PORT) + Python OCR worker (127.0.0.1:8100).
# For hosts that run a single container or a single VM process. Postgres stays external (DATABASE_URL).
# Build context: the repository root.
#   docker build -f deploy/single/Dockerfile -t saoke-single .
#   docker run -p 8000:8000 -e DATABASE_URL=postgresql://… -e APP_PASSWORD=… saoke-single
FROM golang:1.27-alpine AS build
WORKDIR /src
COPY apps/api/go.mod apps/api/go.sum ./
RUN go mod download
COPY apps/api/ ./
RUN CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /out/api .

FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
        tesseract-ocr tesseract-ocr-eng tesseract-ocr-vie libglib2.0-0 libgomp1 libgl1 \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY apps/ocr-service/requirements.txt apps/ocr-service/requirements-paddle.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && pip uninstall -y opencv-python \
    && pip install --no-cache-dir --force-reinstall --no-deps opencv-python-headless \
    && python -c "import cv2, rapidocr_onnxruntime, xlwt, xlrd, psycopg; print('deps ok', cv2.__version__)"
COPY apps/ocr-service/ ./
RUN rm -rf tests
COPY apps/web /web
COPY --from=build /out/api /usr/local/bin/api
COPY deploy/single/start.sh /usr/local/bin/start.sh
RUN useradd -m -u 1000 app || true && mkdir -p /data && chown -R 1000:1000 /data /app && chmod +x /usr/local/bin/start.sh
USER 1000
ENV DATA_DIR=/data WEB_DIR=/web PORT=8000 OCR_URL=http://127.0.0.1:8100 PYTHONUNBUFFERED=1 OMP_NUM_THREADS=2
EXPOSE 8000
CMD ["start.sh"]
