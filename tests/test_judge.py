from datetime import datetime, time, timedelta

from light_controller.config import JudgeConfig
from light_controller.judge import JudgeEngine, JudgeResult

ON = 800
OFF = 100


def make_engine(**kwargs) -> JudgeEngine:
    return JudgeEngine(JudgeConfig(**kwargs))


def dt(hour: int, minute: int = 0, second: int = 0, day: int = 1) -> datetime:
    return datetime(2026, 8, day, hour, minute, second)


def feed(engine, lux, start, seconds, step=10):
    """Feed a constant lux for a duration; return last non-NONE result."""
    result = JudgeResult.NONE
    t = start
    end = start + timedelta(seconds=seconds)
    while t <= end:
        r = engine.update(lux, t)
        if r is not JudgeResult.NONE:
            result = r
        t += timedelta(seconds=step)
    return result


class TestJudgePeriod:
    def test_midnight_span(self):
        engine = make_engine()
        assert engine.is_in_judge_period(dt(23, 30))
        assert engine.is_in_judge_period(dt(2, 0))
        assert not engine.is_in_judge_period(dt(12, 0))
        assert not engine.is_in_judge_period(dt(6, 0))
        assert engine.is_in_judge_period(dt(23, 0))

    def test_no_detection_outside_period(self):
        engine = make_engine()
        assert feed(engine, ON, dt(12, 0), 7200) is JudgeResult.NONE


class TestRule2ReadingTimer:
    def test_turn_off_after_timeout(self):
        engine = make_engine()
        # Light turned on at 23:30, kept on
        assert engine.update(OFF, dt(23, 20)) is JudgeResult.NONE
        result = feed(engine, ON, dt(23, 30), 3600)
        assert result is JudgeResult.READING_TIMEOUT

    def test_no_turn_off_before_timeout(self):
        engine = make_engine()
        engine.update(OFF, dt(23, 20))
        result = feed(engine, ON, dt(23, 30), 3500)
        assert result is JudgeResult.NONE

    def test_already_on_at_period_start_counts_from_period_start(self):
        engine = make_engine()
        # Light already ON before 23:00
        feed(engine, ON, dt(22, 50), 500)
        result = feed(engine, ON, dt(23, 0), 3600)
        assert result is JudgeResult.READING_TIMEOUT

    def test_re_on_restarts_timer(self):
        engine = make_engine()
        engine.update(OFF, dt(23, 0))
        # On for 30 min, then off (confirmed), then on again
        assert feed(engine, ON, dt(23, 10), 1800) is JudgeResult.NONE
        assert feed(engine, OFF, dt(23, 40, 10), 120) is JudgeResult.NONE
        # Re-ON at 23:45 -> should fire 1 hour later, not at 24:10
        assert feed(engine, ON, dt(23, 45), 3000) is JudgeResult.NONE
        result = feed(engine, ON, dt(0, 35, 10, day=2), 600)
        assert result is JudgeResult.READING_TIMEOUT

    def test_brief_dip_does_not_reset_timer(self):
        engine = make_engine()
        engine.update(OFF, dt(23, 0))
        feed(engine, ON, dt(23, 10), 1800)
        # 30-second dip (< off_debounce 60s)
        feed(engine, OFF, dt(23, 40, 10), 30)
        # Timer should still be counted from 23:10 -> expires at 24:10
        result = feed(engine, ON, dt(23, 41), 1800)
        assert result is JudgeResult.READING_TIMEOUT


class TestRule1ForceOff:
    def test_force_off_at_3am(self):
        engine = make_engine()
        engine.update(OFF, dt(2, 50))
        # Light turns on at 02:55; Rule 2 timer would expire at 03:55,
        # but Rule 1 fires at 03:00
        feed(engine, ON, dt(2, 55), 290)
        result = engine.update(ON, dt(3, 0))
        assert result is JudgeResult.FORCE_OFF

    def test_force_off_fires_once_then_rule2_governs(self):
        engine = make_engine()
        engine.update(ON, dt(2, 59))
        assert engine.update(ON, dt(3, 0)) is JudgeResult.FORCE_OFF
        # Light off confirmed, then re-ON at 03:10
        feed(engine, OFF, dt(3, 1), 120)
        assert feed(engine, ON, dt(3, 10), 3000) is JudgeResult.NONE
        # Rule 2 fires 1 hour after re-ON, not another force-off
        result = feed(engine, ON, dt(4, 0, 10), 900)
        assert result is JudgeResult.READING_TIMEOUT

    def test_force_off_priority_over_rule2(self):
        engine = make_engine()
        engine.update(OFF, dt(1, 55))
        # ON from 02:00; Rule 2 would fire at 03:00 too — Rule 1 wins
        feed(engine, ON, dt(2, 0), 3540)
        result = engine.update(ON, dt(3, 0))
        assert result is JudgeResult.FORCE_OFF

    def test_no_force_off_when_light_already_off(self):
        engine = make_engine()
        engine.update(OFF, dt(2, 55))
        assert feed(engine, OFF, dt(3, 0), 600) is JudgeResult.NONE

    def test_force_off_resets_next_night(self):
        engine = make_engine()
        engine.update(ON, dt(3, 0))
        assert engine.force_off_fired
        # Daytime resets state
        engine.update(OFF, dt(12, 0))
        assert not engine.force_off_fired
