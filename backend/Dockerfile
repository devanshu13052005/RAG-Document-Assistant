FROM python:3.12-slim

WORKDIR /app

# Tesseract OCR for scanned PDF pages
RUN apt-get update && apt-get install -y --no-install-recommends \
    tesseract-ocr \
    libgl1 \
    libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY db ./db
COPY docs ./docs
COPY eval ./eval
COPY tests ./tests
COPY pytest.ini .

ENV DATA_DIR=/app/data \
    EMBEDDING_CACHE_DIR=/app/models \
    PYTHONUNBUFFERED=1

RUN useradd --create-home --uid 10001 roaddoc && mkdir -p /app/data /app/models \
    && chown -R roaddoc /app/data /app/models
USER roaddoc

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
