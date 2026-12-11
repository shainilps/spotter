# Multi-arch base images and wheels: don't pin --platform (Apple Silicon builds arm64 natively).
FROM python:3.14-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /bin/uv

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

COPY . .

# The database is built into the image (read-only at runtime).
ENV CACHE_DIR=/cache
RUN mkdir -p /cache \
 && python manage.py migrate --noinput \
 && python manage.py import_data \
 && useradd --create-home --uid 1000 app \
 && chown -R app:app /cache /app/db.sqlite3

USER app

ENV DJANGO_DEBUG=false \
    DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1

EXPOSE 8080

CMD ["gunicorn", "config.wsgi", "--bind", "0.0.0.0:8080", "--workers", "2", "--threads", "8", \
     "--preload", "--access-logfile", "-"]
