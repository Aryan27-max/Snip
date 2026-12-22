"""Start-up and health for both brokers (Phase 15), so main.py and worker.py stay short.

    await prepare()     declare the RabbitMQ topology and create the Kafka topics (FR-MQ1)
    await status()      {"rabbitmq": "active" | "not reachable", "kafka": ...} for /health

A broker that's down at start-up is NOT fatal: the API keeps serving (redirects must always answer, FR-MQ4)
and the problem shows on /health. Start the broker and restart the API/worker to declare everything.
"""

import asyncio

from middleware.logs import get_logger
from services.messaging.kafka import declare_topics, kafka_ok
from services.messaging.rabbit import declare_topology, rabbit_ok

log = get_logger("messaging")


async def prepare() -> dict[str, bool]:
    """Declares everything on both brokers. Returns which ones worked; never raises."""
    done = {}
    for name, declare in (("rabbitmq", declare_topology), ("kafka", declare_topics)):
        try:
            await declare()
            done[name] = True
        except Exception as exc:
            log.warning("Couldn't set up %s at start-up (%s: %s); /health will show it", name, type(exc).__name__, exc)
            done[name] = False
    return done


async def status() -> dict[str, str]:
    rabbit, kafka = await asyncio.gather(rabbit_ok(), kafka_ok())
    return {"rabbitmq": "active" if rabbit else "not reachable", "kafka": "active" if kafka else "not reachable"}
