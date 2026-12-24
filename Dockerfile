# The API image: FastAPI app, worker, migrations and the one-time secret setup all run from it
# (docker-compose.yml picks the command). Secrets are NOT in the image: docker/entrypoint.sh reads them
# from the volumes the setup container fills (docker/make_secrets.py).
FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app

WORKDIR /app
# The exact versions in requirements.lock, not the ranges in requirements.txt: every build installs the same
# packages that the tests passed with (docs/agent/testing.md, "The lock files").
COPY requirements.lock .
RUN pip install --no-cache-dir -r requirements.lock

COPY . .
RUN chmod 0755 docker/entrypoint.sh \
 && groupadd --gid 10001 snip \
 && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin snip \
 && mkdir -p /data/reports && chown snip:snip /data/reports && chmod 0700 /data/reports
# /data/reports: the report-files volume (Phase 21). A new named volume copies this folder's owner, so the
# non-root app can write report files there.

# Not root: a bug in the app can't change the image's files or read other containers' secrets.
USER snip
EXPOSE 8000
ENTRYPOINT ["/app/docker/entrypoint.sh"]
# --no-proxy-headers: client_ip() decides which proxies to trust (TRUSTED_PROXIES), not uvicorn (README).
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers"]
