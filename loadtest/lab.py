"""The Module 4 lab's own services (PRD v1.2 section 19, AC24): the pieces the failure drills stop, so your own
Homebrew services are never touched.

    python loadtest/lab.py up                       start them all, and wait until each one answers
    python loadtest/lab.py status
    python loadtest/lab.py stop kafka|mailpit        stop one for real (SIGTERM, like `docker compose stop`)
    python loadtest/lab.py start kafka|mailpit
    python loadtest/lab.py cut postgres|rabbitmq     drop every connection through that switch (switch.py)
    python loadtest/lab.py restore postgres|rabbitmq    (open again, and at full speed)
    python loadtest/lab.py slow postgres|rabbitmq       every reply through that switch held 250 ms
    python loadtest/lab.py db [--fresh]              the throwaway snip_load database, made from scratch
    python loadtest/lab.py down                      stop them all and delete their data

    kafka      its own one-node broker (KRaft) on 127.0.0.1:19092, data in a temp folder. Homebrew's Kafka on
               :9092 keeps running.
    mailpit    its own Mailpit: SMTP 127.0.0.1:11025, web page http://127.0.0.1:18025. Yours keeps :1025/:8025.
    postgres   a cut-off switch on 127.0.0.1:55432 in front of your Postgres (the lab uses only snip_load)
    rabbitmq   a cut-off switch on 127.0.0.1:55672 in front of your RabbitMQ (the lab uses only vhost snip_test)

loadtest/env.py points the lab's API and worker at these. Each one's pid and log are in <temp folder>/snip-lab/.
"""

import argparse
import asyncio
import base64
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
HERE = Path(__file__).resolve().parent
STATE = Path(tempfile.gettempdir()) / "snip-lab"
PY = str(ROOT / ".venv/bin/python")

KAFKA_PORT, KAFKA_CONTROLLER_PORT = 19092, 19093
MAILPIT_SMTP, MAILPIT_WEB = 11025, 18025
SWITCH_PORTS = {"postgres": 55432, "rabbitmq": 55672}
# What each process's command line contains: checked before stopping it, so a reused pid is never signalled.
MARKERS = {"kafka": "kafka.Kafka", "mailpit": "mailpit", "switch-postgres": "switch.py", "switch-rabbitmq": "switch.py"}


def stamp() -> str:
    return time.strftime("%H:%M:%S")


def _dotenv() -> dict:
    from dotenv import dotenv_values

    return dotenv_values(ROOT / ".env")


def real_address(service: str) -> tuple[str, int]:
    """Where your own Postgres or RabbitMQ listens, from .env (the switch passes connections on to it)."""
    env = _dotenv()
    if service == "postgres":
        url = urlsplit(env.get("DATABASE_URL") or "postgresql://127.0.0.1:5432/")
        return url.hostname or "127.0.0.1", url.port or 5432
    url = urlsplit(env.get("RABBITMQ_URL") or "amqp://127.0.0.1:5672/")
    return url.hostname or "127.0.0.1", url.port or 5672


# ---------- processes ----------


def _pidfile(name: str) -> Path:
    return STATE / f"{name}.pid"


def log_path(name: str) -> Path:
    return STATE / f"{name}.log"


def pid_of(name: str) -> int | None:
    """The pid of our own running `name`, or None. Checks the command line too: a stale pid file never counts."""
    path = _pidfile(name)
    if not path.exists():
        return None
    pid = int(path.read_text())
    command = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True).stdout
    if MARKERS[name] not in command:
        path.unlink(missing_ok=True)
        return None
    return pid


def _spawn(name: str, argv: list[str], env: dict | None = None) -> int:
    STATE.mkdir(parents=True, exist_ok=True)
    with open(log_path(name), "a") as log:
        process = subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                   start_new_session=True, env=env, cwd=ROOT)  # its own session: lives on after us
    _pidfile(name).write_text(str(process.pid))
    return process.pid


def answers(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def wait_for(port: int, up: bool, seconds: float) -> bool:
    """Waits until something answers on the port (up=True) or nothing does (up=False)."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        if answers(port) == up:
            return True
        time.sleep(0.2)
    return False


def _stop(name: str, seconds: float = 30) -> bool:
    """SIGTERM, then SIGKILL if it hasn't ended after `seconds`. True if it was running."""
    pid = pid_of(name)
    if pid is None:
        return False
    os.kill(pid, signal.SIGTERM)
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.2)
    else:
        os.kill(pid, signal.SIGKILL)
    _pidfile(name).unlink(missing_ok=True)
    return True


# ---------- Kafka ----------


def _kafka_tool(name: str) -> str:
    return shutil.which(name) or f"/opt/homebrew/opt/kafka/bin/{name}"


def _kafka_env() -> dict:
    # A small heap, and its own log folder (not Homebrew's /opt/homebrew/var/log/kafka).
    return {**os.environ, "KAFKA_HEAP_OPTS": "-Xmx512M -Xms512M", "LOG_DIR": str(STATE / "kafka-logs")}


def _kafka_config() -> Path:
    """Writes the broker's settings, and formats its data folder the first time (KRaft: no ZooKeeper)."""
    STATE.mkdir(parents=True, exist_ok=True)
    path, data = STATE / "kafka.properties", STATE / "kafka-data"
    path.write_text("\n".join([
        "# The Snip lab's own Kafka broker (loadtest/lab.py): one node, broker and controller in one.",
        "process.roles=broker,controller",
        "node.id=1",
        f"controller.quorum.voters=1@127.0.0.1:{KAFKA_CONTROLLER_PORT}",
        f"listeners=PLAINTEXT://127.0.0.1:{KAFKA_PORT},CONTROLLER://127.0.0.1:{KAFKA_CONTROLLER_PORT}",
        f"advertised.listeners=PLAINTEXT://127.0.0.1:{KAFKA_PORT}",
        "controller.listener.names=CONTROLLER",
        "inter.broker.listener.name=PLAINTEXT",
        "listener.security.protocol.map=CONTROLLER:PLAINTEXT,PLAINTEXT:PLAINTEXT",
        f"log.dirs={data}",
        "num.partitions=1",
        "offsets.topic.replication.factor=1",
        "transaction.state.log.replication.factor=1",
        "transaction.state.log.min.isr=1",
        "share.coordinator.state.topic.replication.factor=1",
        "share.coordinator.state.topic.min.isr=1",
        "auto.create.topics.enable=false",  # the app makes its own topics (services/messaging/kafka.py)
        "group.initial.rebalance.delay.ms=0",
    ]) + "\n")
    if not (data / "meta.properties").exists():
        cluster_id = base64.urlsafe_b64encode(uuid.uuid4().bytes).rstrip(b"=").decode()
        done = subprocess.run([_kafka_tool("kafka-storage"), "format", "--cluster-id", cluster_id, "--config", str(path)],
                              capture_output=True, text=True, env=_kafka_env())
        if done.returncode:
            sys.exit(f"kafka-storage format failed:\n{done.stdout[-1500:]}{done.stderr[-1500:]}")
    return path


def start(name: str) -> None:
    if name == "kafka":
        if pid_of("kafka") is None:
            _spawn("kafka", [_kafka_tool("kafka-server-start"), str(_kafka_config())], env=_kafka_env())
        if not wait_for(KAFKA_PORT, True, 90):
            sys.exit(f"the lab's Kafka didn't start: see {log_path('kafka')}")
    elif name == "mailpit":
        if pid_of("mailpit") is None:
            _spawn("mailpit", ["mailpit", "--smtp", f"127.0.0.1:{MAILPIT_SMTP}", "--listen", f"127.0.0.1:{MAILPIT_WEB}",
                               "--database", str(STATE / "mailpit.db"), "--max", "5000", "--disable-version-check", "--quiet"])
        if not wait_for(MAILPIT_SMTP, True, 20):
            sys.exit(f"the lab's Mailpit didn't start: see {log_path('mailpit')}")
    elif name in SWITCH_PORTS:
        if pid_of(f"switch-{name}") is None:
            host, port = real_address(name)
            _spawn(f"switch-{name}", [PY, str(HERE / "switch.py"), "--name", name, "--listen", str(SWITCH_PORTS[name]),
                                      "--to", f"{host}:{port}"])
        if not wait_for(SWITCH_PORTS[name], True, 10):
            sys.exit(f"the {name} switch didn't start: see {log_path(f'switch-{name}')}")
    else:
        sys.exit(f"start what? {name}")
    print(f"{stamp()} lab: {name} up", flush=True)


def stop(name: str) -> None:
    if name not in ("kafka", "mailpit"):
        sys.exit("only kafka and mailpit are stopped; postgres and rabbitmq are cut (the real ones are yours)")
    _stop(name)
    wait_for(KAFKA_PORT if name == "kafka" else MAILPIT_SMTP, False, 30)
    print(f"{stamp()} lab: {name} stopped", flush=True)


def cut(service: str, restore: bool = False) -> None:
    """Flips the switch in front of the real Postgres or RabbitMQ, and waits until the port shows it."""
    pid = pid_of(f"switch-{service}")
    if pid is None:
        sys.exit(f"the {service} switch isn't running: python loadtest/lab.py up")
    os.kill(pid, signal.SIGUSR2 if restore else signal.SIGUSR1)
    if not wait_for(SWITCH_PORTS[service], restore, 10):
        sys.exit(f"the {service} switch didn't {'restore' if restore else 'cut'}")
    if restore:
        _slow_mark(service).unlink(missing_ok=True)  # restoring ends slow mode too
        time.sleep(0.1)  # the switch handles the signal in its own loop
    print(f"{stamp()} lab: {service} {'restored' if restore else 'cut'}", flush=True)


def slow(service: str) -> None:
    """Every reply through the switch is held 250 ms before it's passed on (switch.py), until it's restored."""
    pid = pid_of(f"switch-{service}")
    if pid is None:
        sys.exit(f"the {service} switch isn't running: python loadtest/lab.py up")
    os.kill(pid, signal.SIGHUP)
    _slow_mark(service).touch()  # so status, and a drill's clean-up, can tell
    time.sleep(0.1)  # the switch handles the signal in its own loop
    print(f"{stamp()} lab: {service} slow (every reply held 250 ms)", flush=True)


def is_slow(service: str) -> bool:
    return _slow_mark(service).exists()


def _slow_mark(service: str) -> Path:
    return STATE / f"switch-{service}.slow"


def up() -> None:
    for name in ("postgres", "rabbitmq", "mailpit", "kafka"):
        start(name)


def down() -> None:
    for name in ("kafka", "mailpit", "switch-postgres", "switch-rabbitmq"):
        if _stop(name):
            print(f"{stamp()} lab: {name} stopped", flush=True)
    shutil.rmtree(STATE, ignore_errors=True)
    print(f"{stamp()} lab: data deleted ({STATE})", flush=True)


def status() -> None:
    for name, port in [("kafka", KAFKA_PORT), ("mailpit", MAILPIT_SMTP), ("switch-postgres", SWITCH_PORTS["postgres"]),
                       ("switch-rabbitmq", SWITCH_PORTS["rabbitmq"])]:
        pid = pid_of(name)
        state = "not running" if pid is None else f"pid {pid}, " + ("answering" if answers(port) else "NOT answering (cut?)")
        if pid is not None and name.startswith("switch-") and is_slow(name.removeprefix("switch-")):
            state += ", SLOW (every reply held 250 ms)"
        print(f"{name:16} 127.0.0.1:{port:<6} {state}")


# ---------- the throwaway database ----------

PEOPLE = [  # (role id, name, email): roles 1–3 are admin, coordinator, member (migrations seed them)
    (1, "Riya Kapoor", "riya@sniptest.in"),
    (2, "Meera Shah", "meera@sniptest.in"),
    (3, "Dev Mehta", "dev@sniptest.in"),
]


def db(fresh: bool) -> None:
    """snip_load from scratch: the migrations, one company with three people, and seed.py's 1,000 links. No copy
    of your own database: nothing in it is real."""
    import asyncpg
    from sqlalchemy.engine import make_url

    env = _dotenv()
    owner = make_url(env.get("MIGRATIONS_DATABASE_URL") or env["DATABASE_URL"]).set(drivername="postgresql")

    async def make() -> bool:
        server = await asyncpg.connect(owner.set(database="postgres").render_as_string(hide_password=False))
        try:
            if await server.fetchval("SELECT 1 FROM pg_database WHERE datname = 'snip_load'"):
                if not fresh:
                    return False
                await server.execute('DROP DATABASE "snip_load" WITH (FORCE)')
            await server.execute('CREATE DATABASE "snip_load"')
            return True
        finally:
            await server.close()

    if not asyncio.run(make()):
        print("snip_load is already there (python loadtest/lab.py db --fresh makes it again)")
        return
    for argv in ([PY, "-m", "alembic", "upgrade", "head"], [PY, str(HERE / "seed_people.py")], [PY, str(HERE / "seed.py")]):
        done = subprocess.run([PY, str(HERE / "env.py"), *argv], cwd=ROOT, capture_output=True, text=True)
        if done.returncode:
            sys.exit(f"{' '.join(argv[1:])} failed:\n{done.stderr[-2000:]}")
        if done.stdout.strip():
            print(done.stdout.strip().splitlines()[-1])
    print(f"{stamp()} lab: snip_load made from scratch")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["up", "down", "status", "start", "stop", "cut", "restore", "slow", "db"])
    parser.add_argument("name", nargs="?")
    parser.add_argument("--fresh", action="store_true")
    args = parser.parse_args()
    if args.command in ("start", "stop", "cut", "restore", "slow") and not args.name:
        parser.error(f"{args.command} what?")
    {"up": up, "down": down, "status": status, "db": lambda: db(args.fresh),
     "start": lambda: start(args.name), "stop": lambda: stop(args.name),
     "cut": lambda: cut(args.name), "restore": lambda: cut(args.name, restore=True),
     "slow": lambda: slow(args.name)}[args.command]()
