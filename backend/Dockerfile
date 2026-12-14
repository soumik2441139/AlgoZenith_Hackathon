FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    USE_MOCK_AI=false \
    USE_MOCK_VALIDATION=false \
    DATABASE_URL=sqlite:////data/codedna.db

WORKDIR /app

# Install backend dependencies first for layer caching
COPY backend/requirements.txt /app/backend/requirements.txt
RUN pip install --no-cache-dir -r /app/backend/requirements.txt

# Copy backend, database layer, shared contracts, and curated benchmark fixtures
COPY backend /app/backend
COPY database /app/database
COPY contracts /app/contracts
COPY fixtures /app/fixtures
COPY scripts/worker_watchdog.py /app/scripts/worker_watchdog.py

# Persistent SQLite volume mount point with non-root ownership
RUN mkdir -p /data && useradd -r -u 10001 codedna && chown -R codedna:codedna /app /data
USER codedna

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=3)" || exit 1

CMD ["uvicorn", "backend.app.main:app", "--host", "0.0.0.0", "--port", "8000"]
