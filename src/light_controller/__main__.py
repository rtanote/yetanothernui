from __future__ import annotations

import asyncio
import logging
import signal
import sys
from datetime import datetime

from .ble_client import BLEClient, ScanStuckError
from .config import Config, load_config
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


class App:
    def __init__(self, config: Config):
        self.config = config
        self.judge = JudgeEngine(config.judge)
        self.notifier = LineNotifier(config.notification)
        self.lux_queue: asyncio.Queue[int] = asyncio.Queue()
        self.ble = BLEClient(config.ble, on_lux=self.lux_queue.put_nowait)
        self.running = True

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
        loop = asyncio.get_running_loop()
        last_data = loop.time()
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
            result = self.judge.update(lux, datetime.now())
            if result is not JudgeResult.NONE:
                await self.handle_turn_off(result, lux)

        await self.ble.disconnect()
        logger.info("Stopped")

    async def handle_turn_off(self, result: JudgeResult, lux_at_detection: int) -> None:
        rule = RULE_LABELS[result]
        logger.info("Turn-off triggered by %s (lux=%d)", rule, lux_at_detection)

        for attempt in range(1, TURN_OFF_RETRIES + 1):
            if not await self.ble.send_command("off"):
                logger.warning("Turn-off attempt %d: send failed", attempt)
                continue
            if await self.verify_light_off():
                now = datetime.now()
                message = (
                    f"おやすみなさい 💤 電気を消しました。\n"
                    f"時刻: {now:%H:%M} / ルール: {rule} / 照度: {lux_at_detection}"
                )
                await asyncio.to_thread(self.notifier.notify, message, now)
                return
            logger.warning("Turn-off attempt %d: illuminance did not decrease", attempt)

        logger.error("Turn-off failed after %d attempts", TURN_OFF_RETRIES)

    async def verify_light_off(self) -> bool:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + VERIFY_TIMEOUT
        while loop.time() < deadline:
            try:
                lux = await asyncio.wait_for(
                    self.lux_queue.get(), timeout=deadline - loop.time()
                )
            except asyncio.TimeoutError:
                break
            if lux <= self.config.judge.lux_threshold:
                logger.info("Turn-off verified (lux=%d)", lux)
                return True
        return False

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
        await app.ble.disconnect()
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
