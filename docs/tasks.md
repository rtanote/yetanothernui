# Light Auto-Control System - Raspberry Pi BLE Hub - Tasks

## Task 1: Project Setup

### Description (Task 1)

Create the initial Python project with uv (development on macOS).

### Requirements Mapping (Task 1)

- Development and Runtime Environment (uv, macOS-first)
- Requirement 5: Logging and Monitoring (logging configuration foundation)

### Acceptance Criteria (Task 1)

- [ ] Project is initialized with uv (pyproject.toml + uv.lock)
- [ ] Dependencies (bleak, pyyaml, requests) and dev dependencies (pytest) are declared in pyproject.toml
- [ ] `uv run python -m light_controller` starts the entry point on macOS

### Subtasks (Task 1)

- [ ] 1.1: `uv init` and create src/light_controller/ package layout (__init__.py, __main__.py)
- [ ] 1.2: `uv add bleak pyyaml requests` / `uv add --dev pytest`
- [ ] 1.3: Create config.yaml template (dev-friendly defaults, e.g., ./logs/app.log)

---

## Task 2: Configuration Management Module Implementation

### Description (Task 2)

Implement config.py to read and manage YAML configuration files.

### Requirements Mapping (Task 2)

- Requirement 2: Forgotten Light Detection Logic (threshold and time range settings)
- Requirement 4: LINE Notification (token settings)

### Acceptance Criteria (Task 2)

- [ ] Can read settings from config.yaml
- [ ] Default values are configured
- [ ] Uses default values when config file is missing

### Subtasks (Task 2)

- [ ] 2.1: Define Config dataclass
- [ ] 2.2: Implement YAML reading function
- [ ] 2.3: Define default values
- [ ] 2.4: Create unit tests

---

## Task 3: BLE Client Implementation

### Description (Task 3)

Implement ble_client.py for BLE UART communication with XIAO nRF52840.
Development is done on macOS (CoreBluetooth): discover by device name, never by address.

### Requirements Mapping (Task 3)

- Requirement 1: BLE Connection and Data Reception
- Requirement 3: Turn-Off Command Transmission

### Acceptance Criteria (Task 3)

- [ ] Can scan and connect by device name
- [ ] Can receive illuminance data via BLE UART
- [ ] Can send commands via BLE UART
- [ ] Auto-reconnects on disconnection

### Subtasks (Task 3)

- [ ] 3.1: Create BLEClient class skeleton
- [ ] 3.2: Implement scan_and_connect()
- [ ] 3.3: Implement illuminance data reception callback (route non-numeric lines like "OK:off" / "ERR:unknown" to response handling)
- [ ] 3.4: Implement send_command()
- [ ] 3.5: Implement auto-reconnection logic
- [ ] 3.6: Connection test with actual XIAO device from macOS (grant Bluetooth permission to the terminal on first run)

---

## Task 4: Judge Engine Implementation

### Description (Task 4)

Implement sleep detection logic in judge.py: Rule 1 (03:00 hard cutoff) and Rule 2 (1-hour reading timer with restart on re-ON). Rule 1 takes priority.

### Requirements Mapping (Task 4)

- Requirement 2: Sleep Detection and Turn-Off Rules

### Acceptance Criteria (Task 4)

- [ ] Rule 1: light ON at FORCE_OFF_TIME triggers immediate turn-off, at most once per night
- [ ] Rule 2: ON transition (or ON at period start) starts a READING_TIMEOUT timer; expiry with light still ON triggers turn-off
- [ ] Rule 2: a new ON transition restarts the timer
- [ ] OFF debounce: dips below threshold shorter than OFF_DEBOUNCE do not reset the timer
- [ ] Time period checking works correctly (handles midnight span)
- [ ] Rule 1 priority over Rule 2 is verified

### Subtasks (Task 4)

- [ ] 4.1: Create JudgeEngine class skeleton
- [ ] 4.2: Implement is_in_judge_period() (handle time periods spanning midnight)
- [ ] 4.3: Implement state management (IDLE/TIMING/DETECTED) with OFF debounce
- [ ] 4.4: Implement update() (evaluation order: Rule 1 → debounce → ON transition → Rule 2)
- [ ] 4.5: Create unit tests (time boundaries, threshold boundaries, 03:00 cutoff, timer restart on re-ON, debounce)

---

## Task 5: LINE Notification Module Implementation

### Description (Task 5)

Implement notification functionality using the LINE Messaging API (push message) in notifier.py.
(LINE Notify was discontinued on 2025-03-31.)

### Requirements Mapping (Task 5)

- Requirement 4: LINE Notification

### Acceptance Criteria (Task 5)

- [ ] Can send push messages via LINE Messaging API
- [ ] Message includes turn-off time, triggering rule (03:00 cutoff / reading timer), and illuminance
- [ ] Cooldown period functions correctly
- [ ] Logs errors on API failure

### Subtasks (Task 5)

- [ ] 5.1: Create LineNotifier class skeleton
- [ ] 5.2: Implement notify() (POST /v2/bot/message/push)
- [ ] 5.3: Implement cooldown logic
- [ ] 5.4: Implement error handling
- [ ] 5.5: Document Messaging API setup (channel creation, channel access token, obtaining user ID)

---

## Task 6: Main Loop Implementation

### Description (Task 6)

Integrate all modules and implement the main loop in main.py.

### Requirements Mapping (Task 6)

- All Requirements

### Acceptance Criteria (Task 6)

- [ ] Loads configuration on startup
- [ ] Establishes BLE connection
- [ ] Continuously receives and judges illuminance data
- [ ] Executes turn-off command and notification on forgotten light detection
- [ ] Terminates gracefully on Ctrl+C

### Subtasks (Task 6)

- [ ] 6.1: Create main() function skeleton
- [ ] 6.2: Implement async main loop
- [ ] 6.3: Implement inter-module coordination
- [ ] 6.4: Signal handling (SIGTERM/SIGINT)
- [ ] 6.5: Integration testing

---

## Task 7: Logging Feature Implementation

### Description (Task 7)

Implement log output with file rotation.

### Requirements Mapping (Task 7)

- Requirement 5: Logging and Monitoring

### Acceptance Criteria (Task 7)

- [ ] Logs output with timestamps
- [ ] Log level is configurable
- [ ] File rotation works correctly

### Subtasks (Task 7)

- [ ] 7.1: Create logging configuration function
- [ ] 7.2: Configure RotatingFileHandler
- [ ] 7.3: Add log output to each module

---

## Task 8: systemd Service Setup

### Description (Task 8)

Configure systemd service for automatic execution on Raspberry Pi startup (production only; development on macOS runs via `uv run`).

### Requirements Mapping (Task 8)

- Non-Functional Requirements: Reliability

### Acceptance Criteria (Task 8)

- [ ] systemctl start/stop/restart works
- [ ] Auto-starts on Raspberry Pi boot
- [ ] Auto-restarts on crash

### Subtasks (Task 8)

- [ ] 8.1: Create light-controller.service file (ExecStart via uv-managed environment)
- [ ] 8.2: Create install.sh installation script (installs uv, runs `uv sync`)
- [ ] 8.3: Create installation procedure documentation

---

## Task 9: Documentation

### Description (Task 9)

Create README and setup instructions.

### Requirements Mapping (Task 9)

- Overall

### Acceptance Criteria (Task 9)

- [ ] README contains project overview
- [ ] Setup instructions are documented
- [ ] LINE Notify token acquisition procedure is documented

### Subtasks (Task 9)

- [ ] 9.1: Create README.md
- [ ] 9.2: Create LINE Notify setup guide
- [ ] 9.3: Create troubleshooting guide

---

## Dependencies

```text
Task 1 (Setup)
    │
    ├──▶ Task 2 (Config)
    │        │
    │        ├──▶ Task 3 (BLE)
    │        │        │
    │        ├──▶ Task 4 (Judge) ──┐
    │        │                     │
    │        └──▶ Task 5 (Notify)──┼──▶ Task 6 (Main)
    │                              │        │
    └──▶ Task 7 (Logging) ─────────┘        │
                                            ▼
                                     Task 8 (systemd)
                                            │
                                            ▼
                                     Task 9 (Docs)
```

---

## Priority Order

1. __High__: Task 1, 2, 3, 4, 6 (Core functionality)
2. __Medium__: Task 5, 7 (Notification, Logging)
3. __Low__: Task 8, 9 (Operations, Documentation)
