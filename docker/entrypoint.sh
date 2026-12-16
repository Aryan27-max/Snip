#!/bin/sh
# Every API-image container starts here (api, worker, migrate): turns the secret files that the setup
# container made (docker/make_secrets.py) into the settings config.py reads, then runs the command.
# The values only live in this process's environment; nothing is printed.
set -eu

APP=/run/snip
export JWT_SECRET="$(cat "$APP/jwt_secret")"
export OAUTH_SIGNING_KEY_FILE="$APP/signing_key.pem"
export DATABASE_URL="postgresql+asyncpg://snip_app:$(cat "$APP/app_password")@postgres:5432/snip"

# Only the migrate container mounts the owner's password: the API and the worker never see it.
if [ -r /run/snip-db/postgres_password ]; then
  export MIGRATIONS_DATABASE_URL="postgresql+asyncpg://snip:$(cat /run/snip-db/postgres_password)@postgres:5432/snip"
fi

exec "$@"
