FROM python:3
WORKDIR /app
USER 1000:1000
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir . \
    && useradd --system --uid 10001 --create-home app \
    && mkdir /data && chown app:app /data
ENV USDX_QUEUE_DB=/data/queue.sqlite3 \
    USDX_ADMIN_PASSWORD= \
    USDX_STATUS_HOST=0.0.0.0 \
    PYTHONUNBUFFERED=1
USER app
EXPOSE 8000 8766
HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/status', timeout=2).read()" || exit 1
CMD ["usdx-requests", "--host", "0.0.0.0"]
