"""The Module 4 drills' guards (loadtest/drills.py, AC24). A drill stops if the computer sleeps, and its cleanup still
runs. The traffic skips sends it is late for instead of firing them all at once. Nothing real is started: the
"drills" here are tiny stand-ins, and no request leaves this process."""

import asyncio
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "loadtest"))
import drills  # noqa: E402


def test_a_sleep_stops_the_drill_and_its_cleanup_still_runs(monkeypatch):
    real, began = time.time, time.time()
    # Half a second in, the wall clock jumps a minute ahead of the monotonic clock: what a 60 s sleep looks like.
    monkeypatch.setattr(time, "time", lambda: real() + (60 if real() - began > 0.5 else 0))
    cleaned = []

    async def drill():
        try:
            await asyncio.sleep(30)  # still running when the computer "sleeps"
        finally:
            cleaned.append("lab put back")

    with pytest.raises(drills.Slept, match="slept for about 60 s"):
        asyncio.run(drills.awake(drill()))
    assert cleaned == ["lab put back"]


def test_a_drill_that_ends_normally_is_left_alone():
    async def drill():
        await asyncio.sleep(0.01)

    asyncio.run(drills.awake(drill()))  # no error, and it doesn't wait for the watcher


def test_a_drill_error_still_comes_out():
    async def drill():
        raise ValueError("broken drill")

    with pytest.raises(ValueError, match="broken drill"):
        asyncio.run(drills.awake(drill()))


def test_traffic_skips_late_sends_instead_of_bursting(monkeypatch):
    sent = []

    async def visit(client, start, answers):  # stands in for a real redirect
        sent.append(time.time())

    monkeypatch.setattr(drills, "visit", visit)
    drills.SKIPPED.clear()
    # 10 sends a second for 6 s, but the drill "started" 4.95 s ago, as if the computer had stalled. Sends 0–39 are
    # more than a second late and are skipped. Sends 40–59 still go out, paced over the next second.
    began = time.time()
    asyncio.run(drills.traffic(10, 6, began - 4.95, []))
    assert drills.SKIPPED["sends"] == 40
    assert len(sent) == 20
    assert sent[-1] - sent[0] > 0.8  # paced, not one burst


def test_when_a_step_fails_a_scheduled_outage_never_starts():
    # Found by the mail drill: one step failed at once, but the step that stops Mailpit a second later still ran,
    # after the clean-up had checked the lab, so Mailpit was left stopped. Now the other steps are cancelled.
    stopped = []

    async def fails_at_once():
        raise RuntimeError("the drill's own bug")

    async def run():
        start, marks = time.time(), []
        await drills.together(fails_at_once(), drills.at(start, 0.2, "Mailpit stopped",
                                                         drills.in_thread(stopped.append, "mailpit"), marks))

    with pytest.raises(RuntimeError, match="the drill's own bug"):  # the error itself, not a group around it
        asyncio.run(run())
    time.sleep(0.3)  # past the moment the stop was planned for
    assert stopped == []


def test_a_lab_action_under_way_finishes_and_the_clean_up_can_wait_for_it():
    done = []

    def slow_stop(service):
        time.sleep(0.3)  # lab.py waits for the port to close
        done.append(service)

    async def fails_while_stopping():
        await asyncio.sleep(0.05)
        raise RuntimeError("failed mid-outage")

    async def run():
        with pytest.raises(RuntimeError):
            await drills.together(drills.in_thread(slow_stop, "kafka")(), fails_while_stopping())
        assert drills.STARTED and done == []  # the stop is still under way after the failure
        await asyncio.wait(set(drills.STARTED))  # what drill_stack's clean-up does before it checks the lab
        assert done == ["kafka"] and not drills.STARTED

    asyncio.run(run())


def test_the_lab_switch_slow_mode_holds_each_reply_and_full_speed_comes_back():
    # The kill -9 drill slows the Postgres switch so a kill can land after a batch is saved and before Kafka is
    # told. Here the switch sits in front of a tiny echo server in this process: nothing real is touched.
    import switch

    async def timed(reader, writer) -> float:
        began = time.perf_counter()
        writer.write(b"ping")
        await writer.drain()
        assert await reader.read(100) == b"ping"
        return time.perf_counter() - began

    async def run():
        async def echo(reader, writer):
            while data := await reader.read(100):
                writer.write(data)
                await writer.drain()
            writer.close()

        service = await asyncio.start_server(echo, "127.0.0.1", 0)
        lab_switch = switch.Switch("test", 0, "127.0.0.1", service.sockets[0].getsockname()[1])
        await lab_switch.open()
        reader, writer = await asyncio.open_connection("127.0.0.1", lab_switch.server.sockets[0].getsockname()[1])
        try:
            fast = await timed(reader, writer)
            lab_switch.slow = 0.2
            slow = await timed(reader, writer)  # the same connection: it stays open while slow
            lab_switch.slow = 0.0
            again = await timed(reader, writer)
        finally:
            writer.close()
            await lab_switch.cut()
            service.close()
        assert fast < 0.1 and slow >= 0.2 and again < 0.1

    asyncio.run(run())
