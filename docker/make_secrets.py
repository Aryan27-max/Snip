"""The `setup` container (docker-compose.yml): makes the stack's secrets once, on the first `docker compose up`.

Nothing secret is in the repository, in docker-compose.yml or in an image: each `docker compose up` on a new
machine makes its own, into two Docker volumes that only the containers that need them can read.

    /run/snip-db/postgres_password    the database OWNER (POSTGRES_USER snip). Read by: postgres, migrate
    /run/snip/app_password            snip_app, the API's and worker's login (row-level security applies)
    /run/snip/jwt_secret              signs sessions' CSRF values, click IP hashes …
    /run/snip/signing_key.pem         the RSA key for Login with Snip ID tokens (OIDC)
    /run/snip-mq/rabbitmq_password    RabbitMQ's "snip" user. Read by: rabbitmq (as root, at start), api, worker

Files are only (re)made when missing, so restarts keep the same secrets. Delete the volumes to start over:
    docker compose down -v
Nothing is printed except file names.
"""

import os
import secrets
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

SNIP_UID = SNIP_GID = 10001  # the user the API image runs as (Dockerfile)
POSTGRES_UID = 70  # the postgres user in the postgres:*-alpine image

DB = Path("/run/snip-db")
APP = Path("/run/snip")
MQ = Path("/run/snip-mq")


def write(path: Path, data: bytes, uid: int, gid: int, mode: int) -> None:
    if path.exists():
        print(f"kept   {path}")
        return
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as file:
        file.write(data)
    os.chown(path, uid, gid)
    os.chmod(path, mode)
    print(f"made   {path}")


def main() -> None:
    for folder, uid, gid in ((DB, POSTGRES_UID, SNIP_GID), (APP, SNIP_UID, SNIP_GID), (MQ, 0, SNIP_GID)):
        folder.mkdir(parents=True, exist_ok=True)
        os.chown(folder, uid, gid)
        os.chmod(folder, 0o750)
    # Hex only: these go inside database URLs, where /, @ or : would need escaping.
    # The owner password: postgres reads it as its owner, migrate (user snip) through the group.
    write(DB / "postgres_password", secrets.token_hex(24).encode(), POSTGRES_UID, SNIP_GID, 0o440)
    write(APP / "app_password", secrets.token_hex(24).encode(), SNIP_UID, SNIP_GID, 0o400)
    write(APP / "jwt_secret", secrets.token_hex(32).encode(), SNIP_UID, SNIP_GID, 0o400)
    # Owned by root (the rabbitmq container reads it before dropping to its own user); api and worker read it
    # through the group.
    write(MQ / "rabbitmq_password", secrets.token_hex(24).encode(), 0, SNIP_GID, 0o440)
    if not (APP / "signing_key.pem").exists():
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        write(APP / "signing_key.pem", pem, SNIP_UID, SNIP_GID, 0o400)
    else:
        print(f"kept   {APP / 'signing_key.pem'}")


if __name__ == "__main__":
    main()
