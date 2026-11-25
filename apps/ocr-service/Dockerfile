FROM python:3.12-slim

# Tesseract (second engine) with Vietnamese + English data
RUN apt-get update && apt-get install -y --no-install-recommends \
        tesseract-ocr tesseract-ocr-eng tesseract-ocr-vie libglib2.0-0 libgomp1 libgl1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt requirements-paddle.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    # rapidocr pulls the GUI build of OpenCV; keep only the headless one
    && pip uninstall -y opencv-python \
    && pip install --no-cache-dir --force-reinstall --no-deps opencv-python-headless \
    && python -c "import cv2, rapidocr_onnxruntime, xlwt, xlrd, psycopg; print('deps ok', cv2.__version__)"

# Build with --build-arg WITH_PADDLE=1 to include PaddleOCR (PP-OCRv6).
ARG WITH_PADDLE=0
RUN if [ "$WITH_PADDLE" = "1" ]; then pip install --no-cache-dir -r requirements-paddle.txt; fi

COPY . .

# Hugging Face Spaces run the container as uid 1000: make the data dir writable for it.
RUN useradd -m -u 1000 app || true && mkdir -p /data && chown -R 1000:1000 /data /app
USER 1000
ENV DATA_DIR=/data PYTHONUNBUFFERED=1 OMP_NUM_THREADS=2
EXPOSE 8000
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
