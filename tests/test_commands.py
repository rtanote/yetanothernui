"""Carrying out a turn-off the hub was asked for.

This is the one path where something outside the house makes the hardware act,
so the rules it has to keep are spelled out one per test.
"""

import asyncio
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from light_controller.__main__ import App
from light_controller.config import Config, HubConfig


class FakeBle:
    def __init__(self, connected=True, sends=True):
        self.is_connected = connected
        self.sends = sends
        self.commands: list[str] = []

    async def send_command(self, command: str) -> bool:
        self.commands.append(command)
        return self.sends

    async def disconnect(self) -> None:
        self.is_connected = False


class FakeHub:
    """Records what would have gone to the hub, and answers for the clock."""

    def __init__(self, synced=True, command=None):
        self.records: list[tuple[str, dict]] = []
        self.synced = synced
        self.command = command

    def record(self, type_, now=None, **fields):
        self.records.append((type_, fields))
        return "id-%d" % len(self.records)

    def ntp_synced(self):
        return self.synced

    def fetch_command(self):
        return self.command

    def close(self):
        pass

    def of_type(self, type_):
        return [f for t, f in self.records if t == type_]


def make_app(ble=None, hub=None, last_lux=131):
    config = Config()
    config.hub = HubConfig(enabled=True, url="http://hub.test", ingest_token="t")
    config.judge.lux_threshold = 30  # as calibrated on the real device
    app = App.__new__(App)  # no BLE stack, no outbox on disk
    app.config = config
    app.ble = ble or FakeBle()
    app.hub = hub or FakeHub()
    app.notifier = MagicMock()
    app.lux_queue = asyncio.Queue()
    app.running = True
    app.last_lux = last_lux
    app._last_light_on = None
    from light_controller.judge import JudgeEngine

    app.judge = JudgeEngine(config.judge)
    return app


def command(expires_in_seconds=300, **extra):
    expires = datetime.now().astimezone() + timedelta(seconds=expires_in_seconds)
    c = {
        "id": "cmd-1",
        "action": "turn_off",
        "reason": "Muse から",
        "expires_at": expires.isoformat(timespec="seconds"),
        "report_with": {"type": "turn_off", "rule": "command", "command_id": "cmd-1"},
    }
    c.update(extra)
    return c


def run(app, coro_fn, dark_after=True):
    """Run one command, with the illuminance dropping as if the IR worked."""
    if dark_after:
        app.lux_queue.put_nowait(0)
    return asyncio.run(coro_fn())


def test_a_command_turns_the_light_off_and_is_reported_as_asked_for():
    hub = FakeHub()
    app = make_app(hub=hub)
    run(app, lambda: app.run_command(command()))

    assert app.ble.commands == ["off"]
    (sent,) = hub.of_type("turn_off")
    assert sent["rule"] == "command"
    assert sent["command_id"] == "cmd-1"
    assert sent["verified"] is True
    assert sent["attempts"] == 1


def test_an_expired_command_is_not_carried_out():
    """A "turn the light off" from hours ago, acted on at 04:00 by a Pi that
    was offline, is the one outcome this whole path must never produce."""
    hub = FakeHub()
    app = make_app(hub=hub)
    run(app, lambda: app.run_command(command(expires_in_seconds=-1)))

    assert app.ble.commands == []
    assert hub.of_type("turn_off") == []
    (err,) = hub.of_type("error")
    assert err["kind"] == "command_expired"
    assert err["command_id"] == "cmd-1"


def test_expiry_is_ignored_when_the_clock_was_never_set():
    """Without an RTC the Pi can boot into 1970, where everything looks expired.
    Judging an expiry against a clock we know is wrong would throw away every
    command instead of the stale ones."""
    hub = FakeHub(synced=False)
    app = make_app(hub=hub)
    run(app, lambda: app.run_command(command(expires_in_seconds=-99999)))

    assert app.ble.commands == ["off"]
    assert hub.of_type("turn_off")[0]["command_id"] == "cmd-1"


def test_a_turn_off_that_worked_says_nothing_on_line():
    """LINE used to announce the thing that went right and stay silent about
    the thing that went wrong. The record is the hub's job now; Muse reads it
    and says the light went off."""
    app = make_app()
    run(app, lambda: app.run_command(command()))

    app.notifier.notify.assert_not_called()


def test_the_rules_also_say_nothing_when_they_work():
    from light_controller.judge import JudgeResult

    app = make_app()
    app.lux_queue.put_nowait(0)
    asyncio.run(app.handle_turn_off(JudgeResult.READING_TIMEOUT, 131))

    app.notifier.notify.assert_not_called()
    (sent,) = app.hub.of_type("turn_off")
    assert sent["rule"] == "reading_timer"
    # No command: the field is left out, not sent as null
    assert "command_id" not in sent


def test_a_light_still_on_after_three_tries_does_reach_the_phone():
    """The one case worth interrupting someone for: nobody is going to ask the
    hub at 03:00, and the light burns until morning."""
    from light_controller.judge import JudgeResult

    app = make_app(ble=FakeBle(sends=True))
    for _ in range(6):
        app.lux_queue.put_nowait(131)  # never gets dark: the IR did not land
    with patch("light_controller.__main__.VERIFY_TIMEOUT", 0.05):
        asyncio.run(app.handle_turn_off(JudgeResult.FORCE_OFF, 131))

    app.notifier.notify.assert_called_once()
    message = app.notifier.notify.call_args.args[0]
    assert "消せませんでした" in message
    assert app.hub.of_type("error")[-1]["kind"] == "turn_off_unverified"


def test_without_the_ir_sender_it_says_so_instead_of_pretending():
    hub = FakeHub()
    app = make_app(ble=FakeBle(connected=False), hub=hub)
    run(app, lambda: app.run_command(command()))

    assert hub.of_type("turn_off") == []
    (err,) = hub.of_type("error")
    assert err["kind"] == "command_not_executable"
    assert err["command_id"] == "cmd-1"


def test_without_a_lux_reading_it_does_not_invent_one():
    hub = FakeHub()
    app = make_app(hub=hub, last_lux=None)
    run(app, lambda: app.run_command(command()))

    assert hub.of_type("turn_off") == []
    assert hub.of_type("error")[0]["kind"] == "command_not_executable"


def test_a_failed_send_is_reported_against_the_command():
    hub = FakeHub()
    app = make_app(ble=FakeBle(sends=False), hub=hub)
    run(app, lambda: app.run_command(command()), dark_after=False)

    errors = hub.of_type("error")
    assert [e["kind"] for e in errors] == [
        "turn_off_send_failed",
        "turn_off_send_failed",
        "turn_off_send_failed",
        "turn_off_unverified",
    ]
    assert all(e["command_id"] == "cmd-1" for e in errors)
    app.notifier.notify.assert_called_once()


def test_an_unreadable_expires_at_does_not_stop_the_command():
    hub = FakeHub()
    app = make_app(hub=hub)
    run(app, lambda: app.run_command(command(expires_at="whenever")))

    assert app.ble.commands == ["off"]


@pytest.mark.parametrize("missing", [{"expires_at": None}, {}])
def test_a_command_without_an_expiry_still_runs(missing):
    hub = FakeHub()
    app = make_app(hub=hub)
    c = command()
    if missing:
        c.update(missing)
    else:
        c.pop("expires_at")
    run(app, lambda: app.run_command(c))

    assert app.ble.commands == ["off"]
