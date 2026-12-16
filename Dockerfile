# The API image: FastAPI app, worker, migrations and the one-time secret setup all run from it
# (docker-compose.yml picks the command). Secrets are NOT in the image: docker/entrypoint.sh reads them
# from the volumes the setup container fills (docker/make_secrets.py).
FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
RUN chmod 0755 docker/entrypoint.sh \
 && groupadd --gid 10001 snip \
 && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin snip

# Not root: a bug in the app can't change the image's files or read other containers' secrets.
USER snip
EXPOSE 8000
ENTRYPOINT ["/app/docker/entrypoint.sh"]
# --no-proxy-headers: client_ip() decides which proxies to trust (TRUSTED_PROXIES), not uvicorn (README).
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers"]
