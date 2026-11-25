FROM python:3.12-slim

# Tesseract (second engine) with Vietnamese + English data
RUN apt-get update && apt-get install -y --no-install-recommends \
        tesseract-ocr tesseract-ocr-eng tesseract-ocr-vie libglib2.0-0 libgomp1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt requirements-paddle.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Build with --build-arg WITH_PADDLE=1 to include PaddleOCR (PP-OCRv6).
ARG WITH_PADDLE=0
RUN if [ "$WITH_PADDLE" = "1" ]; then pip install --no-cache-dir -r requirements-paddle.txt; fi

COPY . .
ENV DATA_DIR=/data PYTHONUNBUFFERED=1
VOLUME ["/data"]
EXPOSE 8000
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
