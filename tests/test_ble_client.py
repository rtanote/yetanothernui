import asyncio
import logging

from bleak.exc import BleakBluetoothNotAvailableError, BleakBluetoothNotAvailableReason

from light_controller import ble_client
from light_controller.ble_client import BLEClient
from light_controller.config import BleConfig


def _make_client():
    return BLEClient(BleConfig(), on_lux=lambda _: None)


def test_scan_survives_powered_off_adapter(monkeypatch, caplog):
    calls = {"n": 0}

    async def fake_discover(**kwargs):
        calls["n"] += 1
        raise BleakBluetoothNotAvailableError(
            "No powered Bluetooth adapters found.",
            BleakBluetoothNotAvailableReason.POWERED_OFF,
        )

    monkeypatch.setattr(ble_client.BleakScanner, "discover", fake_discover)
    client = _make_client()

    with caplog.at_level(logging.WARNING, logger="light_controller.ble_client"):
        assert asyncio.run(client.scan_and_connect()) is False
        assert asyncio.run(client.scan_and_connect()) is False

    assert calls["n"] == 2
    unavailable = [r for r in caplog.records if "adapter unavailable" in r.getMessage()]
    assert len(unavailable) == 1  # warned once, not every retry
    assert not any("not found" in r.getMessage() for r in caplog.records)


def test_adapter_recovery_is_logged(monkeypatch, caplog):
    state = {"off": True}

    async def fake_discover(**kwargs):
        if state["off"]:
            raise BleakBluetoothNotAvailableError(
                "off", BleakBluetoothNotAvailableReason.POWERED_OFF
            )
        return {}

    monkeypatch.setattr(ble_client.BleakScanner, "discover", fake_discover)
    client = _make_client()

    with caplog.at_level(logging.INFO, logger="light_controller.ble_client"):
        asyncio.run(client.scan_and_connect())
        state["off"] = False
        assert asyncio.run(client.scan_and_connect()) is False  # adapter back, device absent

    msgs = [r.getMessage() for r in caplog.records]
    assert any("available again" in m for m in msgs)
    assert any("not found" in m for m in msgs)


def test_stuck_scan_exits_after_repeated_failures(monkeypatch, caplog):
    import pytest
    from bleak.exc import BleakDBusError

    from light_controller.ble_client import MAX_SCAN_FAILURES, ScanStuckError

    async def fake_discover(**kwargs):
        raise BleakDBusError("org.bluez.Error.InProgress", ["Operation already in progress"])

    monkeypatch.setattr(ble_client.BleakScanner, "discover", fake_discover)
    client = _make_client()

    with caplog.at_level(logging.WARNING, logger="light_controller.ble_client"):
        for _ in range(MAX_SCAN_FAILURES - 1):
            assert asyncio.run(client.scan_and_connect()) is False
        with pytest.raises(ScanStuckError):
            asyncio.run(client.scan_and_connect())

    failures = [r for r in caplog.records if "BLE scan failed" in r.getMessage()]
    assert len(failures) == MAX_SCAN_FAILURES  # every failure is visible
    assert not any("adapter unavailable" in r.getMessage() for r in caplog.records)


def test_successful_scan_resets_failure_count(monkeypatch):
    from bleak.exc import BleakDBusError

    from light_controller.ble_client import MAX_SCAN_FAILURES

    state = {"fail": True}

    async def fake_discover(**kwargs):
        if state["fail"]:
            raise BleakDBusError("org.bluez.Error.InProgress", [])
        return {}

    monkeypatch.setattr(ble_client.BleakScanner, "discover", fake_discover)
    client = _make_client()
    for _ in range(MAX_SCAN_FAILURES - 1):
        asyncio.run(client.scan_and_connect())
    state["fail"] = False
    asyncio.run(client.scan_and_connect())
    state["fail"] = True
    for _ in range(MAX_SCAN_FAILURES - 1):
        assert asyncio.run(client.scan_and_connect()) is False  # no raise: counter was reset
