FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TESSDATA_PREFIX=/usr/share/tesseract-ocr/5/tessdata

RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng tesseract-ocr-hin \
    && useradd --system --uid 10001 --create-home --home-dir /home/starr starr \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv/starr
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY README.md ./README.md
RUN mkdir -p /srv/starr/data/claims \
    && chown -R 10001:10001 /srv/starr/data

ENV HOME=/home/starr
USER 10001:10001

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

