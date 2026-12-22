from __future__ import annotations

import asyncio
import logging
import signal
import sys
from datetime import datetime
from typing import Optional

from .ble_client import BLEClient, ScanStuckError
from .config import Config, load_config
from .hub_client import HubClient
from .judge import JudgeEngine, JudgeResult
from .logging_setup import setup_logging
from .notifier import LineNotifier

logger = logging.getLogger(__name__)

TURN_OFF_RETRIES = 3
VERIFY_TIMEOUT = 15  # seconds to wait for illuminance to drop after "off"

RULE_LABELS = {
    JudgeResult.FORCE_OFF: "03:00 hard cutoff",
    JudgeResult.READING_TIMEOUT: "1-hour reading timer",
}

# The hub names the second rule "reading_timer", not "reading_timeout", and
# rejects anything else with a 400. Keep this mapping, do not pass .value.
HUB_RULES = {
    JudgeResult.FORCE_OFF: "force_off",
    JudgeResult.READING_TIMEOUT: "reading_timer",
}


class App:
    def __init__(self, config: Config):
        self.config = config
        self.judge = JudgeEngine(config.judge)
        self.notifier = LineNotifier(config.notification)
        self.hub = HubClient(config.hub)
        self.lux_queue: asyncio.Queue[int] = asyncio.Queue()
        self.ble = BLEClient(config.ble, on_lux=self.lux_queue.put_nowait)
        self.running = True
        self.last_lux: Optional[int] = None
        self._last_light_on: Optional[bool] = None

    async def run(self) -> None:
        logger.info(
            "Starting light-controller (threshold=%d, period=%s-%s, force_off=%s, "
            "reading_timeout=%ds, off_debounce=%ds)",
            self.config.judge.lux_threshold,
            self.config.judge.start_time,
            self.config.judge.end_time,
            self.config.judge.force_off_time,
            self.config.judge.reading_timeout,
            self.config.judge.off_debounce,
        )
        heartbeat = asyncio.create_task(self.heartbeat_loop())
        commands = asyncio.create_task(self.command_loop())
        loop = asyncio.get_running_loop()
        last_data = loop.time()
        try:
            while self.running:
                if not self.ble.is_connected:
                    if not await self.ble.scan_and_connect():
                        await asyncio.sleep(self.config.ble.reconnect_interval)
                        continue
                    last_data = loop.time()

                try:
                    lux = await asyncio.wait_for(self.lux_queue.get(), timeout=10)
                    last_data = loop.time()
                except asyncio.TimeoutError:
                    # Firmware sends lux every ~1s; a silent "connected" link is dead
                    # (CoreBluetooth does not always fire the disconnect callback)
                    if loop.time() - last_data > 30:
                        logger.warning("No data for 30s despite connection, reconnecting")
                        await self.ble.disconnect()
                    continue

                logger.debug("lux=%d", lux)
                self.last_lux = lux
                now = datetime.now()
                result = self.judge.update(lux, now)
                await self.record_light_state(now, lux)
                if result is not JudgeResult.NONE:
                    await self.handle_turn_off(result, lux)
        finally:
            heartbeat.cancel()
            commands.cancel()

        await self.ble.disconnect()
        logger.info("Stopped")

    async def heartbeat_loop(self) -> None:
        """A record every hub.heartbeat_interval seconds, starting now.

        The hub calls the device stale when these stop arriving, so the first
        one goes out before the first sleep: after a restart that is what says
        the hub is being talked to again.
        """
        while self.running:
            now = datetime.now()
            try:
                await asyncio.to_thread(
                    self.hub.record,
                    "heartbeat",
                    now,
                    ble_connected=self.ble.is_connected,
                    lux=self.last_lux,
                    lux_threshold=self.config.judge.lux_threshold,
                    in_judge_period=self.judge.is_in_judge_period(now),
                    judge_state=self.judge.state_name(now),
                    timer_remaining_s=self.judge.timer_remaining_s(now),
                )
            except Exception:
                # Nothing is awaiting this task, so an exception getting out of
                # here would stop the heartbeats for good, without a word in
                # the log. Keep the loop, say what happened.
                logger.exception("Heartbeat record failed; carrying on")
            await asyncio.sleep(self.config.hub.heartbeat_interval)

    async def record_light_state(self, now: datetime, lux: int) -> None:
        """Record on/off once the judge has settled on it, inside the period.

        The judge only tracks the light during the judgment period, and only
        after the off-debounce, which is exactly what the hub wants to store.
        The state the period *starts* in is deliberately not recorded as a
        transition -- the heartbeats carry lux every few minutes, so "was it on
        at 23:00" is already answerable, while a light_state "on" at 23:00 would
        read as someone having switched it on then.
        """
        if not self.judge.is_in_judge_period(now):
            self._last_light_on = None
            return
        is_on = self.judge.light_is_on
        if self._last_light_on is None or is_on == self._last_light_on:
            self._last_light_on = is_on
            return
        self._last_light_on = is_on
        await asyncio.to_thread(
            self.hub.record,
            "light_state",
            now,
            state="on" if is_on else "off",
            lux=lux,
        )

    async def handle_turn_off(self, result: JudgeResult, lux_at_detection: int) -> None:
        await self.turn_off(RULE_LABELS[result], HUB_RULES[result], lux_at_detection)

    async def turn_off(
        self,
        rule: str,
        hub_rule: str,
        lux_at_detection: int,
        *,
        command_id: Optional[str] = None,
    ) -> bool:
        """Send "off" until the illuminance says it worked. True if it did.

        **A turn-off that worked sends no LINE message.** That is what the hub
        is for: Muse reads the records and says the light went off. LINE is kept
        for the case nothing else will raise -- the light that is still on after
        three tries, which is the one worth waking someone for.
        """
        logger.info("Turn-off triggered by %s (lux=%d)", rule, lux_at_detection)
        # Left out entirely when there is no command, rather than sent as null:
        # the rules fire on their own, and a null would read as "asked for, by
        # nobody".
        of_command = {"command_id": command_id} if command_id else {}

        for attempt in range(1, TURN_OFF_RETRIES + 1):
            if not await self.ble.send_command("off"):
                logger.warning("Turn-off attempt %d: send failed", attempt)
                await asyncio.to_thread(
                    self.hub.record,
                    "error",
                    None,
                    kind="turn_off_send_failed",
                    message="BLE send failed on attempt %d (%s)" % (attempt, rule),
                    **of_command,
                )
                continue
            verified, lux_after = await self.verify_light_off()
            # One record per attempt, so a night where the first try failed can
            # be told from one that worked immediately.
            await asyncio.to_thread(
                self.hub.record,
                "turn_off",
                None,
                rule=hub_rule,
                lux_at_detection=lux_at_detection,
                lux_after=lux_after,
                verified=verified,
                attempts=attempt,
                **of_command,
            )
            if verified:
                return True
            logger.warning("Turn-off attempt %d: illuminance did not decrease", attempt)

        logger.error("Turn-off failed after %d attempts", TURN_OFF_RETRIES)
        now = datetime.now()
        await asyncio.to_thread(
            self.hub.record,
            "error",
            None,
            kind="turn_off_unverified",
            message="Turn-off (%s) not confirmed after %d attempts"
            % (rule, TURN_OFF_RETRIES),
            **of_command,
        )
        await asyncio.to_thread(
            self.notifier.notify,
            f"⚠️ 電気を消せませんでした。\n"
            f"時刻: {now:%H:%M} / ルール: {rule} / 照度: {lux_at_detection}\n"
            f"{TURN_OFF_RETRIES} 回試しましたが、暗くなったことを確かめられませんでした。",
            now,
        )
        return False

    async def command_loop(self) -> None:
        """Ask the hub whether anyone has asked for the light to go off.

        The Pi pulls; the hub never reaches in. That is what keeps this device
        off the internet -- see the hub's SPEC.
        """
        while self.running:
            await asyncio.sleep(self.config.hub.command_poll_interval)
            try:
                command = await asyncio.to_thread(self.hub.fetch_command)
                if command:
                    await self.run_command(command)
            except Exception:
                logger.exception("Command check failed; carrying on")

    async def run_command(self, command: dict) -> None:
        command_id = command.get("id")
        reason = command.get("reason") or ""
        logger.info("Hub asked for a turn-off (%s) %s", command_id, reason)

        if self.expired(command):
            # The hub does not hand over an expired command, but it can expire
            # between being handed over and being carried out -- and a "turn the
            # light off" from hours ago, acted on at 04:00 by a Pi that was
            # offline, is exactly what nobody asked for.
            logger.warning("Command %s had expired; not turning the light off", command_id)
            await asyncio.to_thread(
                self.hub.record,
                "error",
                None,
                kind="command_expired",
                message="Command %s expired at %s; not carried out"
                % (command_id, command.get("expires_at")),
                command_id=command_id,
            )
            return

        if not self.ble.is_connected or self.last_lux is None:
            # Without the IR sender there is nothing to send, and the hub needs
            # a real illuminance reading rather than one we made up.
            logger.error("Cannot carry out command %s: BLE not connected", command_id)
            await asyncio.to_thread(
                self.hub.record,
                "error",
                None,
                kind="command_not_executable",
                message="Command %s: not connected to the IR sender" % command_id,
                command_id=command_id,
            )
            return

        await self.turn_off(
            "asked for", "command", self.last_lux, command_id=command_id
        )

    def expired(self, command: dict) -> bool:
        """Whether the command is past its expires_at, as far as we can tell.

        Only when the clock has been set: the Pi Zero W has no RTC, and judging
        an expiry against a wrong clock would throw away good commands (or keep
        stale ones).
        """
        raw = command.get("expires_at")
        if not raw or not self.hub.ntp_synced():
            return False
        try:
            expires_at = datetime.fromisoformat(raw)
        except ValueError:
            logger.warning("Command %s has an unreadable expires_at: %r", command.get("id"), raw)
            return False
        return datetime.now().astimezone() > expires_at

    async def verify_light_off(self) -> tuple[bool, Optional[int]]:
        """Wait for the illuminance to drop. Also reports the last lux seen,
        which is what the hub stores as lux_after."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + VERIFY_TIMEOUT
        last_lux: Optional[int] = None
        while loop.time() < deadline:
            try:
                lux = await asyncio.wait_for(
                    self.lux_queue.get(), timeout=deadline - loop.time()
                )
            except asyncio.TimeoutError:
                break
            last_lux = lux
            self.last_lux = lux
            if lux <= self.config.judge.lux_threshold:
                logger.info("Turn-off verified (lux=%d)", lux)
                return True, lux
        return False, last_lux

    def stop(self) -> None:
        logger.info("Shutdown requested")
        self.running = False


async def main() -> None:
    config_path = sys.argv[1] if len(sys.argv) > 1 else "config.yaml"
    config = load_config(config_path)
    setup_logging(config.logging)

    app = App(config)
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, app.stop)

    try:
        await app.run()
    except ScanStuckError as e:
        logger.error("%s; exiting so systemd restarts the hub", e)
        # Sent before exiting, so the gap in the heartbeats has a reason next to
        # it. Blocking here is fine: the process is on its way out.
        app.hub.record("error", kind="ble_scan_stuck", message=str(e))
        await app.ble.disconnect()
        sys.exit(1)
    finally:
        app.hub.close()


if __name__ == "__main__":
    asyncio.run(main())
