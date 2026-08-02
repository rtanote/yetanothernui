from datetime import time

from light_controller.config import load_config


def test_defaults_when_file_missing(tmp_path):
    config = load_config(tmp_path / "nope.yaml")
    assert config.ble.device_name == "XIAO-Lux"
    assert config.judge.lux_threshold == 500
    assert config.judge.force_off_time == time(3, 0)
    assert config.judge.reading_timeout == 3600
    assert config.judge.off_debounce == 60
    assert config.notification.cooldown == 600


def test_load_from_yaml(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        """
ble:
  device_name: "Other-Device"
judge:
  lux_threshold: 300
  force_off_time: "02:30"
  reading_timeout: 1800
notification:
  channel_access_token: "tok"
  user_id: "U123"
logging:
  level: "DEBUG"
""",
        encoding="utf-8",
    )
    config = load_config(path)
    assert config.ble.device_name == "Other-Device"
    assert config.judge.lux_threshold == 300
    assert config.judge.force_off_time == time(2, 30)
    assert config.judge.reading_timeout == 1800
    # Unspecified values fall back to defaults
    assert config.judge.off_debounce == 60
    assert config.notification.channel_access_token == "tok"
    assert config.notification.user_id == "U123"
    assert config.logging.level == "DEBUG"


def test_repo_template_is_loadable():
    config = load_config("config.example.yaml")
    assert config.judge.start_time == time(23, 0)
    assert config.judge.end_time == time(6, 0)
    assert config.judge.force_off_time == time(3, 0)
