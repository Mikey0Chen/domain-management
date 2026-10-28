ARG PYTHON_IMAGE=python:3.12-slim@sha256:05cda9777409a9c3ffddd94a4c476b79f0769a0b4857f0c7ed9226b6800b0d6f
FROM ${PYTHON_IMAGE}
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
# Internal dependency sources: the release build forwards PIP_INDEX_URL / PIP_TRUSTED_HOST so an
# internal mirror can serve the locked requirements. Empty values keep the public defaults.
ARG PIP_INDEX_URL=
ARG PIP_TRUSTED_HOST=
WORKDIR /app
COPY backend/requirements.lock ./requirements.lock
RUN if [ -n "$PIP_INDEX_URL" ]; then pip config set global.index-url "$PIP_INDEX_URL"; fi \
 && if [ -n "$PIP_TRUSTED_HOST" ]; then pip config set global.trusted-host "$PIP_TRUSTED_HOST"; fi \
 && pip install --no-cache-dir --require-hashes -r requirements.lock
COPY --chown=10001:10001 backend/ ./
USER 10001:10001
EXPOSE 8000
CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "2", "--timeout", "30", "--worker-tmp-dir", "/tmp"]
