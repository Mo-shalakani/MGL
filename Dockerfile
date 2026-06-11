# syntax=docker/dockerfile:1.7
# MarsGenLab application image (FastAPI + Uvicorn)
# Teaching note:
# - Keep the image minimal but friendly to build native wheels if needed.
# - We run as a non-root user and avoid copying large, mutable data (mount via volumes instead).

FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# System packages (lean). Many wheels exist for our deps; keep this minimal.
# Use host networking for apt because this environment resolves DNS through a
# host-local resolver that is not reachable from the default build network.
RUN --network=host apt-get update \
    && apt-get install -y --no-install-recommends \
       build-essential \
       libffi-dev \
       libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# Install Python deps first to leverage layer caching
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Copy source
COPY app ./app
COPY scripts ./scripts
COPY alembic ./alembic
COPY alembic.ini ./alembic.ini
COPY templates ./templates
COPY static ./static

# Create non-root user
RUN useradd -ms /bin/bash appuser \
    && chown -R appuser:appuser /app
USER appuser

EXPOSE 8787

# Defaults; override envs in docker-compose.local.yml / docker-compose.prod.yml
ENV PORT=8787 \
    MULTIQC_ROOT=/data/MultiQC_data \
    QC_COVERAGE_ROOT=/data/qc-coverage-data \
    RUNS_WATCH_ROOT=/data/runs \
    INTEROP_ROOT=/data/runs \
    SAMPLESHEETS_ROOT=/data/samplesheets

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8787"]
