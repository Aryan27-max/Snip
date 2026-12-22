"""A cut-off switch for one service, for the Module 4 failure drills (PRD v1.2 section 19, AC24).

    python loadtest/switch.py --name postgres --listen 55432 --to 127.0.0.1:5432

It passes every byte between 127.0.0.1:<listen> and the real service, so the lab's API and worker, pointed at
<listen> (loadtest/env.py SWITCHED=1), talk to the real Postgres or RabbitMQ through it. Cutting it is what
`docker compose stop db` looks like from the app's side: every open connection drops at once, and new ones are
refused until it's restored. Your own apps use the real port directly, so they never notice.

    kill -USR1 <pid>    cut       (or: python loadtest/lab.py cut postgres)
    kill -USR2 <pid>    restore   (or: python loadtest/lab.py restore postgres): open, and at full speed
    kill -HUP <pid>     slow      (or: python loadtest/lab.py slow postgres): every reply from the real service
                                  is held 250 ms before it's passed on, as over a slow network. Connections stay
                                  open. The kill -9 drill uses it to land a kill after Postgres has saved a batch
                                  and before the worker has heard back (and told Kafka).

Every change is printed with the time, so a drill's log shows when the outage began and ended.
"""

import argparse
import asyncio
import signal
import time


SLOW_SECONDS = 0.25  # slow mode: how long each reply is held


def stamp() -> str:
    return time.strftime("%H:%M:%S")


class Switch:
    def __init__(self, name: str, listen_port: int, host: str, port: int):
        self.name = name
        self.listen_port = listen_port
        self.target = (host, port)
        self.server: asyncio.Server | None = None
        self.upstreams: set[asyncio.StreamWriter] = set()  # our side of every connection to the real service
        self.passed = 0  # connections let through since the start
        self.slow = 0.0  # seconds every reply from the real service is held before it's passed on (0: at once)

    @property
    def is_open(self) -> bool:
        return self.server is not None

    async def open(self) -> None:
        """Starts listening: connections are let through again."""
        if self.server is None:
            self.server = await asyncio.start_server(self._client, "127.0.0.1", self.listen_port)

    async def cut(self) -> int:
        """Stops listening (new connections are refused) and drops every open connection. Returns how many."""
        if self.server is None:
            return 0
        server, self.server = self.server, None
        server.close()  # no more accepting: connecting now gets "connection refused", like a stopped server
        dropped = len(self.upstreams)
        server.abort_clients()  # the app's side of every connection, at once (Python 3.13+)
        for upstream in list(self.upstreams):
            upstream.transport.abort()  # and our side towards the real service
        await server.wait_closed()
        return dropped

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            up_reader, up_writer = await asyncio.open_connection(*self.target)
        except OSError:
            writer.transport.abort()  # the real service itself isn't there
            return
        self.passed += 1
        self.upstreams.add(up_writer)
        try:
            await asyncio.gather(self._pipe(reader, up_writer), self._pipe(up_reader, writer, replies=True))
        finally:
            self.upstreams.discard(up_writer)
            for side in (writer, up_writer):
                side.transport.abort()

    async def _pipe(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, replies: bool = False) -> None:
        """Copies one direction until that side closes; then closes the other side too. `replies`: this is the real
        service answering the app, which slow mode holds back."""
        try:
            while data := await reader.read(65536):
                if replies and self.slow:
                    await asyncio.sleep(self.slow)
                writer.write(data)
                await writer.drain()
        except (ConnectionError, OSError):
            pass
        finally:
            writer.transport.abort()


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--name", required=True)
    parser.add_argument("--listen", type=int, required=True)
    parser.add_argument("--to", required=True, help="host:port of the real service")
    args = parser.parse_args()
    host, port = args.to.rsplit(":", 1)
    switch = Switch(args.name, args.listen, host, int(port))
    await switch.open()
    print(f"{stamp()} {args.name}: open, 127.0.0.1:{args.listen} → {args.to}", flush=True)

    async def cut():
        dropped = await switch.cut()
        print(f"{stamp()} {args.name}: CUT ({dropped} open connection(s) dropped, new ones refused)", flush=True)

    async def restore():
        await switch.open()
        switch.slow = 0.0
        print(f"{stamp()} {args.name}: restored (connections let through again, at full speed)", flush=True)

    def slow():
        switch.slow = SLOW_SECONDS
        print(f"{stamp()} {args.name}: SLOW (every reply held {SLOW_SECONDS * 1000:.0f} ms)", flush=True)

    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    loop.add_signal_handler(signal.SIGUSR1, lambda: asyncio.ensure_future(cut()))
    loop.add_signal_handler(signal.SIGUSR2, lambda: asyncio.ensure_future(restore()))
    loop.add_signal_handler(signal.SIGHUP, slow)
    loop.add_signal_handler(signal.SIGTERM, stop.set)
    loop.add_signal_handler(signal.SIGINT, stop.set)
    await stop.wait()
    await switch.cut()
    print(f"{stamp()} {args.name}: stopped ({switch.passed} connection(s) passed in all)", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
