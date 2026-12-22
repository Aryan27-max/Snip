"""RabbitMQ going away and coming back (the Module 4 lab's RabbitMQ drill, AC24): a consumer starts consuming again
by itself. Found by that drill: after RabbitMQ came back, events were published again but nobody consumed them.

RabbitMQ is reached through the lab's cut-off switch (loadtest/switch.py) on a free port. A cut drops every open
connection and refuses new ones, as `docker compose stop rabbitmq` would; opening it again lets them in."""

import asyncio
import socket
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import config
from services.messaging import rabbit
from services.messaging.events import new_event

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "loadtest"))
from switch import Switch  # noqa: E402

COMPANY = 1
QUEUE = rabbit.WorkQueue("test.outage", retry_seconds=(1,))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def through(url: str, port: int) -> str:
    """The same RabbitMQ URL (same login, same vhost) but to 127.0.0.1:port, where the switch listens."""
    parts = urlsplit(url)
    login = parts.netloc.rsplit("@", 1)[0] + "@" if "@" in parts.netloc else ""
    return urlunsplit(parts._replace(netloc=f"{login}127.0.0.1:{port}"))


async def within(seconds: float, check) -> bool:
    """True as soon as `check()` (async) is true; False if it isn't within `seconds`."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if await check():
            return True
        await asyncio.sleep(0.2)
    return False


def test_a_consumer_starts_again_by_itself_after_rabbitmq_comes_back(monkeypatch):
    real = urlsplit(config.RABBITMQ_URL)
    switch = Switch("rabbitmq", free_port(), real.hostname, real.port or 5672)
    monkeypatch.setattr(config, "RABBITMQ_URL", through(config.RABBITMQ_URL, switch.listen_port))
    done: list[str] = []

    async def work(db, event):
        done.append(event.event_id)

    async def sent(event) -> bool:
        try:
            await rabbit.publish(event, exchange=rabbit.DEFAULT, routing_key=QUEUE.name)
            return True
        except Exception:  # RabbitMQ unreachable, or the connection is still coming back
            return False

    async def go() -> dict:
        await switch.open()
        channel = await (await rabbit.connection()).channel()
        await rabbit.declare_queue(channel, QUEUE)
        await (await channel.get_queue(QUEUE.name, ensure=False)).purge()
        await channel.close()
        stop = asyncio.Event()
        consumer = asyncio.create_task(rabbit.consume(QUEUE, "test", work, stop))
        before, after = new_event("user.invited", COMPANY), new_event("user.invited", COMPANY)
        try:
            await sent(before)
            got_before = await within(5, lambda: asyncio.sleep(0, before.event_id in done))
            dropped = await switch.cut()  # RabbitMQ "stops": every connection drops
            await asyncio.sleep(1)
            await switch.open()  # ... and "starts" again
            published = await within(20, lambda: sent(after))  # aio_pika reconnects every 5 s
            got_after = await within(20, lambda: asyncio.sleep(0, after.event_id in done))
        finally:
            stop.set()
            await asyncio.wait_for(consumer, 10)
            await rabbit.close_rabbit()
            await switch.cut()
        return {"before": got_before, "dropped": dropped > 0, "published": published, "after": got_after}

    assert asyncio.run(go()) == {"before": True, "dropped": True, "published": True, "after": True}
