# Multi-stage so tests run in a production-identical image.
#
#   base    — interpreter, system deps and runtime requirements
#   dev     — base + test/lint tooling (used by the `tests` compose service)
#   runtime — base + a non-root user (default stage; what compose builds)
#
# The dev stage exists because the host's Python may not match the image's. Pinned
# SQLAlchemy 2.0.36, for example, does not import on Python 3.14. Running the suite
# in this image removes "works on my machine" as a failure mode entirely.

# ---------------------------------------------------------------------------
FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# System deps kept minimal; git needed by GitPython (oxidized-reader)
RUN apt-get update && apt-get install -y --no-install-recommends git curl \
    && rm -rf /var/lib/apt/lists/*

# The Oxidized repo is bind-mounted from the host, so it is owned by the host user
# rather than the container's. Git's ownership check would reject it outright
# ("detected dubious ownership"), which is what breaks oxidized-reader. The repos this
# container touches are supplied by the operator and only ever read, so the check adds
# no protection here. Written --system (/etc/gitconfig) rather than --global so it
# applies to the unprivileged runtime user too, not just the root build user.
RUN git config --system --add safe.directory '*'

COPY requirements.txt .
RUN pip install --upgrade pip && pip install -r requirements.txt

COPY app ./app
COPY alembic ./alembic
COPY alembic.ini ./alembic.ini
COPY entrypoint.sh ./entrypoint.sh
RUN chmod +x ./entrypoint.sh

# ---------------------------------------------------------------------------
# Test/lint image. Not part of the runtime image, so pytest/ruff/mypy never ship.
FROM base AS dev

COPY requirements-dev.txt .
RUN pip install -r requirements-dev.txt
ENV PYTHONPATH=/app

# ---------------------------------------------------------------------------
# Default stage — what `docker compose build` produces.
FROM base AS runtime

# Run as an unprivileged user. The processes only ever read the mounted Oxidized
# repo and talk to Postgres/Redis, so root buys nothing and costs containment if
# the API is ever compromised.
RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin nsmp \
    && chown -R nsmp:nsmp /app \
    # Pre-create the Oxidized clone cache owned by nsmp. Docker seeds a fresh named
    # volume from the image directory, ownership included, so the reader can clone
    # into it; without this the volume arrives root-owned and the clone fails.
    && mkdir -p /data/oxidized-cache \
    && chown -R nsmp:nsmp /data
USER nsmp

EXPOSE 8080
# The entrypoint waits for Postgres and applies migrations, then execs the command.
# worker/beat override `command:` in compose and reuse the same wait-for-database step.
ENTRYPOINT ["./entrypoint.sh"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]
