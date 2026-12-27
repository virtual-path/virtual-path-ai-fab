# syntax=docker/dockerfile:1
#
# Virtual Path AI-Fab backend - FastAPI (Python 3.12) + build123d + SQLite.
# Build context: ./backend
#
# NOTE: authored in an environment without a running Docker daemon; not built
# or executed there. Verify with `docker compose up --build` before relying on it.

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Runtime shared libraries needed by the OpenCascade (OCP) wheels that ship
# with build123d. None of these pull in a compiler toolchain.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      libgl1 \
      libglib2.0-0 \
      libxext6 \
      libxrender1 \
      libgomp1 \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Dependencies first so the layer is cached across app/ edits.
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

# Run as an unprivileged user; only the data directory is writable.
RUN groupadd --gid 10001 aifab \
 && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin aifab \
 && mkdir -p /data \
 && chown -R aifab:aifab /data
USER aifab

ENV AIFAB_DATA_DIR=/data

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
