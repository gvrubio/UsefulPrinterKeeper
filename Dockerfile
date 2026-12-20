FROM python:3.12-slim

# ipptool talks IPP to the printer
RUN apt-get update \
 && apt-get install -y --no-install-recommends cups-ipp-utils \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /srv
COPY pyproject.toml LICENSE README.md ./
COPY app ./app
RUN pip install --no-cache-dir . \
 && useradd --system --uid 1000 --home /data upk \
 && mkdir -p /data && chown upk /data

USER upk
ENV DATA_DIR=/data PYTHONUNBUFFERED=1
VOLUME /data
EXPOSE 8000
CMD ["uvicorn", "--factory", "app.web:create_app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
