FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

WORKDIR /app

RUN addgroup --system appgroup && adduser --system --ingroup appgroup appuser

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY pyproject.toml ./
COPY shared/ ./shared/
COPY mcp_servers/ ./mcp_servers/
COPY agents/ ./agents/
COPY api/ ./api/
COPY scripts/ ./scripts/
COPY data/sops/ ./data/sops/

RUN mkdir -p /app/data && chown -R appuser:appgroup /app

USER appuser

EXPOSE 8080

HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import os, urllib.request; port = os.environ.get('PORT', '8000'); urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=3)"

CMD ["sh", "-c", "DB_TARGET=\"${DATABASE_PATH:-/app/data/enterprise.db}\"; if [ ! -s \"$DB_TARGET\" ]; then python scripts/seed_db.py --db-path \"$DB_TARGET\"; fi && exec uvicorn api.main:app --host 0.0.0.0 --port \"${PORT:-8000}\" --workers 1"]
