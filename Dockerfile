FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TESSDATA_PREFIX=/usr/share/tesseract-ocr/5/tessdata

RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng tesseract-ocr-hin gosu \
    && useradd --system --uid 10001 --create-home --home-dir /home/starr starr \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv/starr
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY README.md ./README.md
COPY docker-entrypoint.sh /usr/local/bin/starr-entrypoint
RUN chmod 0755 /usr/local/bin/starr-entrypoint \
    && mkdir -p /srv/starr/data/claims \
    && chown -R 10001:10001 /srv/starr/data

ENV HOME=/home/starr
ENTRYPOINT ["/usr/local/bin/starr-entrypoint"]

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

