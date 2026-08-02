# Light Auto-Control System - Raspberry Pi BLE Hub - Requirements

## Introduction

This system receives illuminance data from a XIAO nRF52840 device via BLE on a Raspberry Pi, detects forgotten lights based on time and illuminance levels, automatically turns off lights, and sends LINE notifications.

### Project Scope

- **In Scope**: BLE reception, illuminance judgment, turn-off command transmission, LINE notification
- **Out of Scope**: XIAO firmware (implemented separately), enclosure design

### System Architecture

```text
[Light] <── IR signal <── [XIAO nRF52840] <── BLE <── [Raspberry Pi]
                               │                           │
                          Lux sensor                  LINE notification
```

---

## Requirements

### Requirement 1: BLE Connection and Data Reception

**User Story:** As a resident, I want to continuously receive illuminance data from the XIAO device so that I can monitor the lighting status.

#### Acceptance Criteria (Requirement 1)

1. WHEN the system starts THEN it SHALL scan for and connect to the XIAO device, matching on the Nordic UART Service UUID plus name prefix (the firmware's advertising packet is full, so the advertised name is truncated, e.g., "XIAO-Lux" → "XIAO-"; exact name match does not work)
2. WHEN a BLE connection is established THEN it SHALL receive illuminance data from the BLE UART service
3. WHEN the connection is lost THEN it SHALL automatically attempt to reconnect
4. WHEN illuminance data is received THEN it SHALL parse it as a numeric value (range 0-1023)
5. WHEN a received line is not numeric (e.g., command responses "OK:on", "OK:off", "ERR:unknown" share the same UART stream) THEN it SHALL be handled as a command response, not as illuminance data

---

### Requirement 2: Sleep Detection and Turn-Off Rules

**User Story:** As a resident, I want the light to be turned off automatically when I have fallen asleep while reading (or stayed up too late) so that I can sleep in a dark room without manual operation.

The system infers "fell asleep" using only the illuminance sensor (hardware is fixed; no motion/IMU sensor available), based on the following two rules. **Rule 1 always takes priority over Rule 2.**

#### Rule 1: Hard Cutoff at 03:00

No matter how late the resident is working, they should be in bed by 03:00.

1. WHEN the clock reaches FORCE_OFF_TIME (default 03:00) AND illuminance exceeds the threshold THEN it SHALL immediately trigger turn-off, regardless of any Rule 2 timer state
2. Rule 1 SHALL take priority over Rule 2 (a running Rule 2 timer does not defer the 03:00 cutoff)
3. The Rule 1 check is a one-shot event at FORCE_OFF_TIME; after it fires, Rule 2 governs any subsequent light-ON activity until the judgment period ends

#### Rule 2: Reading Timer (1 hour)

Light turned on after 23:00 is assumed to be pre-sleep activity such as reading in the bedroom.

1. WHEN within the judgment period (JUDGE_START_TIME 23:00 - JUDGE_END_TIME 06:00) THEN judgment mode SHALL be enabled
2. WHEN judgment mode is enabled AND illuminance exceeds LUX_THRESHOLD THEN it SHALL determine the light is ON
3. WHEN a light-ON transition (below threshold → above threshold) is detected during the judgment period, OR the light is already ON when the judgment period starts, THEN a reading timer of READING_TIMEOUT (default 1 hour) SHALL start
4. WHEN the reading timer expires AND the light still appears ON THEN it SHALL trigger turn-off
5. WHEN a new light-ON transition is detected (evidence the resident turned the light on again) THEN the reading timer SHALL restart from that moment
6. WHEN illuminance drops below the threshold for less than OFF_DEBOUNCE (default 60 seconds) THEN it SHALL NOT be treated as a light-OFF transition (guards against brief sensor occlusion or flicker)

#### Common

1. WHEN thresholds, time values, or debounce need adjustment THEN they SHALL be configurable via a configuration file

---

### Requirement 3: Turn-Off Command Transmission

**User Story:** As a resident, I want the light to be automatically turned off when forgotten so that I don't have to handle it manually.

#### Acceptance Criteria (Requirement 3)

1. WHEN a forgotten light is detected THEN it SHALL send an "off" command via BLE UART
2. WHEN a command is sent THEN it SHALL verify that illuminance has decreased
3. WHEN illuminance does not decrease THEN it SHALL retry (up to 3 times)
4. WHEN the retry limit is reached THEN it SHALL log an error

---

### Requirement 4: LINE Notification

**User Story:** As a resident, I want to receive LINE notifications when lights are automatically turned off so that I can confirm the system's operation and receive warm, user-friendly messages like "Good night."

> **Note:** LINE Notify was discontinued on 2025-03-31. This system SHALL use the **LINE Messaging API** (push message) instead.

#### Acceptance Criteria (Requirement 4)

1. WHEN auto turn-off is executed THEN it SHALL send a push message via the LINE Messaging API
2. WHEN sending a notification THEN it SHALL include the turn-off time, the triggering rule (03:00 cutoff or reading timer), and the illuminance value
3. WHEN a LINE API call fails THEN it SHALL log the error
4. WHEN notification frequency is too high THEN it SHALL enforce a cooldown period (e.g., minimum 10-minute interval)

---

### Requirement 5: Logging and Monitoring

**User Story:** As a resident, I want to review the system's operation history so that I can debug when issues occur.

#### Acceptance Criteria (Requirement 5)

1. WHEN illuminance data is received THEN it SHALL log with a timestamp
2. WHEN judgment or turn-off events occur THEN it SHALL log them as events
3. WHEN log files exceed a certain size THEN it SHALL perform rotation
4. WHEN the system starts THEN it SHALL log configuration values

---

## Configuration Parameters

| Parameter | Default Value | Description |
| ----------- | --------------- | ------------- |
| DEVICE_NAME | "XIAO-Lux" | BLE device name to connect to |
| LUX_THRESHOLD | 60 | Threshold for light ON detection (0-1023). Calibrated 2026-08-02: light ON reads ~122-143, OFF reads 0 at the current sensor position |
| JUDGE_START_TIME | "23:00" | Judgment start time |
| JUDGE_END_TIME | "06:00" | Judgment end time |
| FORCE_OFF_TIME | "03:00" | Rule 1: hard cutoff time (force off if light is ON) |
| READING_TIMEOUT | 3600 | Rule 2: seconds from light-ON until turn-off |
| OFF_DEBOUNCE | 60 | Seconds below threshold required to count as light-OFF |
| LINE_CHANNEL_ACCESS_TOKEN | (optional) | LINE Messaging API channel access token (long-lived). Alternative to ID+secret |
| LINE_CHANNEL_ID / LINE_CHANNEL_SECRET | (optional) | If set (and no access token), a stateless token is auto-issued per notification |
| LINE_USER_ID | (required) | Destination user ID for push messages |
| NOTIFICATION_COOLDOWN | 600 | Minimum seconds between notifications |

---

## Non-Functional Requirements

### Performance

- BLE data reception latency: within 1 second
- Judgment processing: real-time

### Reliability

- 24/7/365 continuous operation
- Automatic recovery from BLE disconnection

### Maintainability

- Parameter changes via configuration file
- Service management via systemd (production only)

---

## Development and Runtime Environment

The system runs in two environments. Development happens on macOS first; the Raspberry Pi is the production target.

### Development Environment (macOS)

- Package/environment management: **uv** (`pyproject.toml` + `uv.lock`); do not use bare `pip` / `requirements.txt`
- Run during development: `uv run python -m light_controller` (no systemd on Mac)
- BLE: bleak uses CoreBluetooth on macOS
  - Devices are identified by macOS-local UUIDs, not MAC addresses — always discover by device name ("XIAO-Lux"), never hardcode addresses
  - The terminal app running the program needs Bluetooth permission (System Settings → Privacy & Security → Bluetooth) on first run
- Environment-dependent values (log file path, etc.) SHALL be configurable so that Mac development does not require `/var/log/...` or root privileges

### Production Environment (Raspberry Pi)

- Raspberry Pi OS, BlueZ backend for bleak
- Deployed with uv as well (`uv sync` on the Pi)
- Service management via systemd (auto-start, auto-restart)

---

## Future Extensions (Out of Scope)

### BOCCO emo Sensor Integration

Although out of scope for this project, the following future development is anticipated.

**Overview:** By making the BLE communication specification of the XIAO nRF52840 device compatible with the BOCCO emo sensor communication protocol, productization as a new sensor device for BOCCO emo is expected.

**Expected Benefits:**

- Integration into the BOCCO emo ecosystem
- Product deployment as a "forgotten light detection sensor"
- More natural "good night" experiences through collaboration with BOCCO emo's dialogue features

**Technical Considerations:**

- BOCCO emo-compatible BLE communication protocol design
- Standardization of sensor data format
- Authentication and pairing methods with BOCCO emo hub

### Plush Toy Embedded Enclosure

By embedding this device in a plush toy, it can be developed as a "watchful companion device" with character appeal.

**Overview:** Using the same circuit design, sensors are extended with wires, housed in a 3D-printed enclosure, and installed inside a plush toy.

**Hardware Configuration:**

- XIAO main unit + PCB: housed in enclosure
- Phototransistor: extended externally (light-detectable position, e.g., plush toy's eyes)
- IR LED: extended externally (position facing the light)
- Power: USB-C or battery holder

**Enclosure Design Requirements:**

- Main body to house XIAO + universal PCB
- Holes for sensor extension cables
- Battery holder compartment or USB-C opening
- Structure resistant to vibration and compression inside plush toy

**Durability Considerations:**

- Direct soldering more robust than connector connections
- Cable stress relief (strain relief)
- Dust protection (prevention of cotton lint intrusion)
