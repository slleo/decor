# DECOR User Manual

## 1. Launching the Application

DECOR supports both interactive desktop operation and headless/unattended watchdog startup via command-line flags (`main.py`):

| Flag | Description |
| :--- | :--- |
| `--simulate` (alias `--demo`) | Starts in hardware-free simulation mode: the drivers are replaced by device simulators that return synthetic, time-driven values. Scheduling and recording use the same code as in live operation. |
| `--health-interval <sec>` | Sets background device health polling interval in seconds (default: `2.0`). |
| `--theme <dark\|light>` | Selects UI color theme at startup. |
| `--autostart` | Minimizes to system tray on launch for unattended field/watchdog deployments. |
| `--allow-multiple` | Permits multiple concurrent GUI instances (disabled by default via `SingleInstanceGate`). |

**Example (Interactive Simulation):**
```bash
python main.py --simulate --theme dark
```

---

## 2. Hardware Connection Configuration (`setting.ini`)

Connection parameters are persisted in `setting.ini` at the application root so unattended restarts automatically reconnect active instruments:

```ini
[general]
simulate = false
retry_interval_s = 3.0
language = en_US

[relay]
enabled = true
port = COM4
baud = 9600
slave = 2

[motor]
enabled = true
port = COM4
baud = 9600
slave = 1

[ctd]
enabled = true
port = COM5
baud = 115200
run_mode = manual

[analyzer]
enabled = true
name = COM3
prefer_com = true
```

- **Shared RS485 Ports:** `motor` and `relay` may share the same COM port (e.g., `COM4`) with distinct Modbus slave IDs; DECOR's `TimelineSession` automatically arbitrates half-duplex bus access.
- **Auto-Discovery (`PortMatcher`):** In the Connection Hub UI, clicking auto-detect ranks USB serial adapters by hardware fingerprint (`VID:PID:SER`) and performs non-destructive protocol probes while excluding motherboard `PNP0501` ports.

---

## 3. Authoring Declarative Missions (JSON DSL)

Missions are validated against `schema/mission.schema.json` prior to execution.

### 3.1 Top-Level Mission Properties
- `kind`: `"mission"` (single workflow) or `"suite"` (ordered sequence of missions).
- `name`: Unique string identifier.
- `execution`: `"timeline"` (concurrent swimlanes scheduled by `start_at_s`) or `"serial"` (sequential stage execution).
- `on_fail`: `"abort"` (halt mission on unrecoverable stage failure) or `"continue"` (skip failed stage and proceed).
- `on_offline`: `"wait_reconnect"` (hold slot, poll reconnection every `reconnect_interval_s`, and replay stage from step 1), `"continue"`, or `"abort"`.
- `reconnect_interval_s`: Reconnection polling period in seconds (default: `3.0`).
- `reconnect_max_wait_s`: Maximum wait duration in seconds (`0` = unlimited until `max_duration_s`).

### 3.2 Stage & Completion Guard Properties
Each object in `stages` defines:
- `id`: Unique stage identifier (`^[a-z0-9_]+\$`).
- `lane`: Swimlane name. Stages on different lanes run in parallel; stages sharing a lane execute sequentially.
- `start_at_s`: Earliest start offset (seconds) from mission $T_0$ in `timeline` mode.
- `device`: Target logical device (`"analyzer"`, `"motor"`, `"relay"`, `"ctd"`, or `"timer"`).
- `steps`: Ordered list of device operations (`op`).
- `max_duration_s`: Hard stage timeout guard in seconds.
- `on_timeout`: `"stop_then_continue"` (default), `"stop_then_abort"`, or `"abort"`.
- `complete_when` *(optional)*: Boolean completion rule (`"mode": "any" | "all"`) with conditions:
  - `{"type": "exp_end"}`: Hardware reports experiment completion.
  - `{"type": "data_stall", "window_s": 20, "min_stable": 6}`: Progress fingerprint remains unchanged across the sliding window.
  - `{"type": "script_done"}`: All step commands have been dispatched.

### 3.3 Supported Device Operations (`op`)

| Device | Operation (`op`) | Parameters | Description |
| :--- | :--- | :--- | :--- |
| **`analyzer`** | `ocp` | `time`, `freq` | Open Circuit Potential measurement (`s`, `Hz`). |
| **`analyzer`** | `eis` | `init_f`, `final_f`, `bias`, `amp`, `points`, `rel_ocp` | Electrochemical Impedance Spectroscopy vs. frequency. |
| **`analyzer`** | `cv` | `wait`, `e1`..`e4`, `rate`, `freq`, `cycles`, `rel_ocp` | Cyclic Voltammetry (`V`, `V/s`, `Hz`). |
| **`analyzer`** | `pot` / `gal` / `lsv` / `dpv` / `impe` | Method-specific potentials/currents | Additional potentiostatic, galvanostatic, and pulse methods. |
| **`analyzer`** | `wait_end` / `stop` | `timeout_s` | Wait for experiment completion or send `DeviceStop`. |
| **`motor`** | `set_speed` | `rpm` | Set rotational speed (`0.1`–`30.0` RPM). |
| **`motor`** | `move_deg` / `move_counts` | `deg` or `counts`, `forward` | Relative motion (`32,000` microsteps = `360°`). Travel time is `deg / 360 / rpm * 60` s (`90°` at `2 RPM` = `7.5 s`); follow the move with `delay_s` of at least that duration before `stop`. |
| **`motor`** | `stop` | — | Halt motor motion. |
| **`relay`** | `open` / `close` | `channel` (`1`–`32`) | Switch individual relay channel ON or OFF. |
| **`relay`** | `all_open` / `all_close` | — | Switch all 32 channels simultaneously. |
| **`ctd`** | `scan` / `command` | `duration_s` or `cmd` | `scan` with `duration_s` records one row per second (`1 Hz`) for that duration and then ends the stage; without it a single scan is taken. `command` sends a raw ASCII CLI command. |
| **`ctd`** | `monitor_start` / `monitor_stop` | — | Start or stop continuous CTD streaming. |
| **`all / timer`** | `delay_s` / `log` | `value` (seconds) or `message` | Non-blocking timer delay or structured audit log entry. |

---

## 4. Audit Logs and Data Provenance

During execution, `DataRecorder` writes crash-safe CSV files under `data/<run_id>/<device>/` where every sample is committed to disk via `os.fsync()`. Each CSV is paired with a `<filename>.csv.meta.json` sidecar containing:
- `experiment_name`, `started_at`, `ended_at`, and terminal `status` (`recording` | `complete` | `interrupted`).
- `device`, `method`, `params`, `sn` (hardware or simulator serial number), and exact `rows` count.
- `rows` and `updated_at` in a sidecar are refreshed about every `2 s` while a session is open, so a long-running file (such as the daily run log) shows its progress; `status` and `ended_at` are final only once the session closes. On a normal exit the daily run log is closed as `complete`, while a mission data file that was still open is closed as `interrupted`; after a crash or forced termination every open file, including the run log, is marked `interrupted`.
- Daily system health and latency logs are recorded under `data/logs/YYYYMMDD_runlog.csv`, while `logs/decor-fault.log` captures native thread tracebacks via `faulthandler` and `logs/decor.log` records application events (mission start, per-lane start and completion, recording open/close).

### 4.1 Per-Device Output Files

| Device | Folder / file | One row per | Columns (after `experiment_name`, `wall_time`) |
| :--- | :--- | :--- | :--- |
| `analyzer` | `analyzer/<stamp>_<METHOD>_<SN>.csv` | Sample (about `1 Hz` for OCP) | `t_s`, `E_V`, `I_A`, `method`, `sn` |
| `ctd` | `ctd/<stamp>_scan.csv` | Second of a timed scan | `date`, `time`, `Vbat`, `Cond`, `TempCT`, `DO`, `TempDO`, `Pressure`, `AMT_V`, `AMP_PH`, `Salinity`, `Density`, `Depth` |
| `motor` | `motor/<stamp>_status.csv` | Executed command | `event` (`set_speed`, `move_deg`, `stop`), `rpm`, `direction`, `deg`, `counts`, `speed_param`, `work`, `message`, `slave`, `port` |
| `relay` | `relay/<stamp>_channels.csv` | Executed command | `event` (`open`, `close`), `status`, `on_count`, `open_channels`, `slave`, `port`, `message` |

Files are written under `data/<experiment_name>/`; samples taken outside a mission go to `data/default/`.

### 4.2 Simulation Mode

In simulation mode (`--simulate`/`--demo`, or the **Simulate** toggle in the top-right of the connection strip) every device returns time-varying synthetic values (for example a decaying OCP current and slowly drifting CTD channels). These exercise scheduling and persistence and are not instrument measurements. Row counts of timed streams can differ by one between runs (a `30 s` OCP at `1 Hz` yields `29` or `30` rows). The mission ruler of the Mission tab spans the expected work time of the stages (`max_duration_s` is only a safety timeout), for example about `52.5 s` for `manuscript_mission`.

In simulation mode the status lines `Relay no-response`, `Address set, no echo` and `CTD no-response` in `logs/decor.log` come from the automatic connection attempt at startup against the real ports in `setting.ini`; they are expected when no hardware is attached and do not affect the simulated run.
