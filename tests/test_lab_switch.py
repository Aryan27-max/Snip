"""The Module 4 lab's cut-off switch (loadtest/switch.py, AC24): it passes bytes both ways, a cut drops every open
connection and refuses new ones (what `docker compose stop` looks like to the app), and a restore lets them in again.
Runs against a tiny echo server on a free port: no Postgres or RabbitMQ is involved."""

import asyncio
import socket
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "loadtest"))
from switch import Switch  # noqa: E402


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    while data := await reader.read(1024):
        writer.write(data)
        await writer.drain()
    writer.close()


async def say(port: int, text: bytes) -> bytes:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(text)
    await writer.drain()
    answer = await asyncio.wait_for(reader.read(1024), 2)
    writer.close()
    return answer


async def hung_up(reader: asyncio.StreamReader) -> bool:
    """True once the other end has closed the connection: a clean end, or a reset (both happen, by timing)."""
    try:
        return await asyncio.wait_for(reader.read(1024), 2) == b""
    except ConnectionResetError:
        return True


def test_switch_passes_cuts_and_restores():
    async def drill():
        server = await asyncio.start_server(echo, "127.0.0.1", 0)
        real_port = server.sockets[0].getsockname()[1]
        switch = Switch("echo", free_port(), "127.0.0.1", real_port)
        await switch.open()
        try:
            assert await say(switch.listen_port, b"hello") == b"hello"  # bytes pass through both ways

            # An open connection, like the app's pooled one, is dropped the moment the switch is cut.
            reader, writer = await asyncio.open_connection("127.0.0.1", switch.listen_port)
            writer.write(b"ping")
            await writer.drain()
            assert await asyncio.wait_for(reader.read(1024), 2) == b"ping"
            assert await switch.cut() == 1
            assert await hung_up(reader)
            writer.close()
            assert not switch.is_open

            # New connections are refused while it's cut ...
            try:
                await say(switch.listen_port, b"anyone?")
                raise AssertionError("a cut switch let a connection through")
            except ConnectionRefusedError:
                pass

            # ... and let through again once it's restored. The real server never went away.
            await switch.open()
            assert await say(switch.listen_port, b"back") == b"back"
            assert switch.passed == 3
        finally:
            await switch.cut()
            server.close()
            await server.wait_closed()

    asyncio.run(drill())


def test_cut_twice_and_restore_twice_are_harmless():
    async def drill():
        server = await asyncio.start_server(echo, "127.0.0.1", 0)
        switch = Switch("echo", free_port(), "127.0.0.1", server.sockets[0].getsockname()[1])
        await switch.open()
        await switch.open()  # already open: nothing changes
        assert await switch.cut() == 0
        assert await switch.cut() == 0  # already cut
        await switch.open()
        assert await say(switch.listen_port, b"ok") == b"ok"
        await switch.cut()
        server.close()
        await server.wait_closed()

    asyncio.run(drill())


def test_real_service_missing_closes_the_connection():
    async def drill():
        switch = Switch("echo", free_port(), "127.0.0.1", free_port())  # nothing listens on the real port
        await switch.open()
        reader, writer = await asyncio.open_connection("127.0.0.1", switch.listen_port)
        assert await hung_up(reader)  # closed straight away, not left hanging
        writer.close()
        assert switch.passed == 0
        await switch.cut()

    asyncio.run(drill())
