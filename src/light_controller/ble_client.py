from __future__ import annotations

import asyncio
import logging
from typing import Callable, Optional

from bleak import BleakClient, BleakScanner

from .config import BleConfig

logger = logging.getLogger(__name__)

# Nordic UART Service (as implemented by the XIAO-Lux firmware)
UART_SERVICE_UUID = "6E400001-B5A3-F393-E0A9-E50E24DCCA9E"
UART_RX_CHAR_UUID = "6E400002-B5A3-F393-E0A9-E50E24DCCA9E"  # central writes commands here
UART_TX_CHAR_UUID = "6E400003-B5A3-F393-E0A9-E50E24DCCA9E"  # peripheral notifies data here


class BLEClient:
    """BLE UART client for the XIAO-Lux device.

    Discovers by device name only (macOS/CoreBluetooth identifies devices by
    local UUIDs, not MAC addresses, so addresses must never be hardcoded).

    The firmware sends lux values as numeric lines ("512\\r\\n") and command
    responses as "OK:*" / "ERR:*" lines on the same UART stream; they are
    routed to separate callbacks.
    """

    def __init__(
        self,
        config: BleConfig,
        on_lux: Callable[[int], None],
        on_response: Optional[Callable[[str], None]] = None,
    ):
        self.config = config
        self.on_lux = on_lux
        self.on_response = on_response
        self.client: Optional[BleakClient] = None
        self._rx_buffer = ""
        self._disconnected = asyncio.Event()

    @property
    def is_connected(self) -> bool:
        return self.client is not None and self.client.is_connected

    async def scan_and_connect(self) -> bool:
        name = self.config.device_name
        logger.info("Scanning for BLE device '%s'...", name)
        device = await self._find_device(name)
        if device is None:
            logger.warning("Device '%s' not found", name)
            return False

        self._disconnected.clear()
        client = BleakClient(device, disconnected_callback=self._on_disconnect)
        try:
            await client.connect()
            await client.start_notify(UART_TX_CHAR_UUID, self._on_notify)
        except Exception as e:
            logger.error("Connection failed: %s", e)
            return False

        self.client = client
        logger.info("Connected to '%s'", name)
        return True

    async def _find_device(self, name: str):
        # The firmware's advertising packet is full (flags + tx power + 128-bit
        # NUS UUID), so the name gets truncated (e.g., "XIAO-Lux" -> "XIAO-").
        # Match on NUS service UUID + name prefix instead of exact name.
        found = await BleakScanner.discover(timeout=10.0, return_adv=True)
        for device, adv in found.values():
            if UART_SERVICE_UUID.lower() not in (u.lower() for u in adv.service_uuids):
                continue
            adv_name = adv.local_name or device.name or ""
            if adv_name == name or (adv_name and name.startswith(adv_name)):
                logger.info(
                    "Matched device: advertised name %r (rssi=%s)", adv_name, adv.rssi
                )
                return device
        return None

    async def send_command(self, cmd: str) -> bool:
        if not self.is_connected:
            logger.warning("Cannot send '%s': not connected", cmd)
            return False
        try:
            await self.client.write_gatt_char(
                UART_RX_CHAR_UUID, (cmd + "\n").encode(), response=False
            )
        except Exception as e:
            logger.error("Failed to send command '%s': %s", cmd, e)
            return False
        logger.info("Command sent: %s", cmd)
        return True

    async def disconnect(self) -> None:
        if self.client is not None:
            try:
                # CoreBluetooth disconnect can hang waiting for a callback
                await asyncio.wait_for(self.client.disconnect(), timeout=10)
            except (Exception, asyncio.TimeoutError) as e:
                logger.warning("Error during disconnect: %s", e)
            self.client = None

    async def wait_disconnected(self) -> None:
        await self._disconnected.wait()

    def _on_disconnect(self, _client: BleakClient) -> None:
        logger.warning("BLE disconnected")
        self._disconnected.set()

    def _on_notify(self, _char, data: bytearray) -> None:
        self._rx_buffer += data.decode(errors="replace")
        while "\n" in self._rx_buffer:
            line, self._rx_buffer = self._rx_buffer.split("\n", 1)
            line = line.strip()
            if not line:
                continue
            self._handle_line(line)

    def _handle_line(self, line: str) -> None:
        if line.lstrip("-").isdigit():
            lux = max(0, min(1023, int(line)))
            self.on_lux(lux)
        elif line.startswith(("OK:", "ERR:", "TEST:")):
            logger.info("Device response: %s", line)
            if self.on_response is not None:
                self.on_response(line)
        else:
            logger.warning("Unparseable line ignored: %r", line)
