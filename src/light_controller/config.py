from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import time
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)


def _parse_time(value: str) -> time:
    hour, minute = value.split(":")
    return time(int(hour), int(minute))


@dataclass
class BleConfig:
    device_name: str = "XIAO-Lux"
    reconnect_interval: int = 5


@dataclass
class JudgeConfig:
    lux_threshold: int = 500
    start_time: time = field(default_factory=lambda: time(23, 0))
    end_time: time = field(default_factory=lambda: time(6, 0))
    force_off_time: time = field(default_factory=lambda: time(3, 0))
    reading_timeout: int = 3600
    off_debounce: int = 60


@dataclass
class NotificationConfig:
    channel_access_token: str = ""
    channel_id: str = ""
    channel_secret: str = ""
    user_id: str = ""
    cooldown: int = 600


@dataclass
class LoggingConfig:
    level: str = "INFO"
    file: str = "./logs/app.log"
    max_bytes: int = 10485760
    backup_count: int = 5


@dataclass
class Config:
    ble: BleConfig = field(default_factory=BleConfig)
    judge: JudgeConfig = field(default_factory=JudgeConfig)
    notification: NotificationConfig = field(default_factory=NotificationConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)


def load_config(path: str | Path = "config.yaml") -> Config:
    config = Config()
    path = Path(path)
    if not path.exists():
        logger.warning("Config file %s not found, using defaults", path)
        return config

    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}

    ble = data.get("ble", {})
    config.ble.device_name = ble.get("device_name", config.ble.device_name)
    config.ble.reconnect_interval = int(
        ble.get("reconnect_interval", config.ble.reconnect_interval)
    )

    judge = data.get("judge", {})
    config.judge.lux_threshold = int(judge.get("lux_threshold", config.judge.lux_threshold))
    if "start_time" in judge:
        config.judge.start_time = _parse_time(judge["start_time"])
    if "end_time" in judge:
        config.judge.end_time = _parse_time(judge["end_time"])
    if "force_off_time" in judge:
        config.judge.force_off_time = _parse_time(judge["force_off_time"])
    config.judge.reading_timeout = int(
        judge.get("reading_timeout", config.judge.reading_timeout)
    )
    config.judge.off_debounce = int(judge.get("off_debounce", config.judge.off_debounce))

    notification = data.get("notification", {})
    config.notification.channel_access_token = notification.get(
        "channel_access_token", config.notification.channel_access_token
    )
    config.notification.channel_id = str(
        notification.get("channel_id", config.notification.channel_id)
    )
    config.notification.channel_secret = notification.get(
        "channel_secret", config.notification.channel_secret
    )
    config.notification.user_id = notification.get("user_id", config.notification.user_id)
    config.notification.cooldown = int(
        notification.get("cooldown", config.notification.cooldown)
    )

    log = data.get("logging", {})
    config.logging.level = log.get("level", config.logging.level)
    config.logging.file = log.get("file", config.logging.file)
    config.logging.max_bytes = int(log.get("max_bytes", config.logging.max_bytes))
    config.logging.backup_count = int(log.get("backup_count", config.logging.backup_count))

    return config
