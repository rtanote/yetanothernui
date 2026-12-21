from __future__ import annotations

import logging
from datetime import datetime, time, timedelta
from enum import Enum
from typing import Optional

from .config import JudgeConfig

logger = logging.getLogger(__name__)


class JudgeResult(Enum):
    NONE = "none"
    FORCE_OFF = "force_off"          # Rule 1: 03:00 hard cutoff
    READING_TIMEOUT = "reading_timeout"  # Rule 2: 1-hour reading timer expired


def _in_window(now: time, start: time, end: time) -> bool:
    if start <= end:
        return start <= now < end
    return now >= start or now < end


class JudgeEngine:
    """Sleep detection engine.

    Rule 1 (priority): if the light is ON at force_off_time, turn off
    immediately. Fires at most once per night.
    Rule 2: an ON transition during the judgment period (re)starts a
    reading timer; when it expires with the light still ON, turn off.
    Brief dips below the threshold (< off_debounce) are ignored.
    """

    def __init__(self, config: JudgeConfig):
        self.config = config
        self.light_is_on = False
        self.reading_timer_start: Optional[datetime] = None
        self.below_threshold_since: Optional[datetime] = None
        self.force_off_fired = False
        self._was_in_period = False

    def is_in_judge_period(self, now: datetime) -> bool:
        return _in_window(now.time(), self.config.start_time, self.config.end_time)

    def _in_force_off_window(self, now: datetime) -> bool:
        return _in_window(now.time(), self.config.force_off_time, self.config.end_time)

    def state_name(self, now: datetime) -> str:
        """One word for what the engine is doing, for a heartbeat record.

        The hub stores this as an opaque string and hands it back unread, so
        these names are only for a person (or Muse) reading the records.
        """
        if not self.is_in_judge_period(now):
            return "idle"
        if not self.light_is_on:
            return "dark"
        # Checked before the reading timer because Rule 1 wins in update(): with
        # the light on inside the cutoff window, the next sample turns it off.
        if not self.force_off_fired and self._in_force_off_window(now):
            return "waiting_force_off"
        if self.reading_timer_start is not None:
            return "reading_timer"
        return "lit"

    def timer_remaining_s(self, now: datetime) -> Optional[int]:
        """Seconds left on the reading timer, or None when none is running."""
        if self.reading_timer_start is None:
            return None
        remaining = timedelta(seconds=self.config.reading_timeout) - (
            now - self.reading_timer_start
        )
        return max(0, int(remaining.total_seconds()))

    def update(self, lux: int, now: datetime) -> JudgeResult:
        in_period = self.is_in_judge_period(now)

        if not in_period:
            if self._was_in_period:
                logger.info("Judgment period ended, resetting state")
            self._reset()
            self._was_in_period = False
            self.light_is_on = lux > self.config.lux_threshold
            return JudgeResult.NONE

        if not self._was_in_period:
            self._was_in_period = True
            if lux > self.config.lux_threshold:
                # Light already ON when the period starts: timer starts now
                self.light_is_on = True
                self.reading_timer_start = now
                logger.info("Period started with light ON, reading timer started")

        # --- Rule 1: hard cutoff (priority, once per night) ---
        if (
            not self.force_off_fired
            and self._in_force_off_window(now)
            and lux > self.config.lux_threshold
        ):
            self.force_off_fired = True
            self.reading_timer_start = None
            logger.info("Rule 1: force off at %s (lux=%d)", now.time(), lux)
            return JudgeResult.FORCE_OFF

        # --- OFF debounce ---
        if lux <= self.config.lux_threshold:
            if self.below_threshold_since is None:
                self.below_threshold_since = now
            elapsed = now - self.below_threshold_since
            if elapsed >= timedelta(seconds=self.config.off_debounce):
                if self.light_is_on:
                    logger.info("Light confirmed OFF (below threshold for %s)", elapsed)
                self.light_is_on = False
                self.reading_timer_start = None
            return JudgeResult.NONE

        self.below_threshold_since = None

        # --- ON transition detection ---
        if not self.light_is_on:
            self.light_is_on = True
            self.reading_timer_start = now
            logger.info("Light ON detected, reading timer (re)started (lux=%d)", lux)

        # --- Rule 2: reading timer ---
        if (
            self.reading_timer_start is not None
            and now - self.reading_timer_start
            >= timedelta(seconds=self.config.reading_timeout)
        ):
            self.reading_timer_start = None
            logger.info("Rule 2: reading timer expired (lux=%d)", lux)
            return JudgeResult.READING_TIMEOUT

        return JudgeResult.NONE

    def _reset(self) -> None:
        self.reading_timer_start = None
        self.below_threshold_since = None
        self.force_off_fired = False
