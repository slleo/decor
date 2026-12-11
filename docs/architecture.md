# DECOR Developer & Architecture Guide

## 1. Architectural Overview

DECOR enforces a strict four-layer separation between GUI presentation, deterministic workflow orchestration, asynchronous I/O isolation, and hardware-specific drivers:

1. **Presentation Layer (`app/ui/`):** Subscribes to `EventBus` signals (`status_changed`, `device_data`, `script_progress`) and `MissionRunner.status_changed` snapshots. GUI threads never perform blocking serial or COM calls.
2. **Orchestration Layer (`app/missions/`):**
   - `loader.py` & `models.py`: Parse and validate JSON/JSONC missions and suites into typed dataclasses (`MissionDoc`, `Stage`, `CompleteWhen`).
   - `MissionScheduler` (`scheduler.py`): Triggers scheduled runs at `HH:MM` slots and persists fired keys atomically to catch up missed runs within `catch_up_hours` after a power loss.
   - `TimelineSession` (`timeline_session.py`): Evaluates a `100 ms` monotonic clock (`time.monotonic()`) to dispatch parallel swimlanes while enforcing tri-level mutual exclusion (`_busy_lanes`, `_busy_devices`, and `_busy_adapters`).
3. **Hardware Abstraction & I/O Isolation Layer (`app/core/`):**
   - `DeviceHub` (`hub.py`): Owns driver instances and schedules non-overlapping periodic `health_check` probes (`_inflight` coalescing).
   - `DeviceIoService` (`device_io.py`): Routes tasks into two priority queues (`SerialIo` and `AnalyzerSta`). `AnalyzerSta` initializes a dedicated Windows COM Single-Threaded Apartment (`pythoncom.CoInitialize()`). If a native call exceeds `timeout_s`, `_watch_timeouts()` quarantines the hung `QThread` in `_abandoned` and spawns a new worker generation (`generation += 1`).
4. **Driver Layer (`app/drivers/`):** Implements `BaseDriver` subclasses for physical hardware; each driver also contains its own simulation branch (`simulate = True`) that replaces the serial/COM transport. Simulated values are time-driven synthetic signals, so they are not reproducible bit-for-bit between runs; for example `CtdDriver.sim_scan_tick()` advances the simulated sensor once per call and `sim_scan_finish()` returns the driver to idle.

---

## 1.1 Data Recording and Timeline Estimation

- **Device event recording:** `MissionRunner` re-emits the `device_event(device, event, snapshot)` signal of the script player and of each `TimelineSession`. The main window records motor and relay commands issued by a mission through `DataRecorder`, independently of whether the device was connected manually.
- **Timed CTD scan:** a `scan` step with `duration_s` starts a `1 s` GUI timer (`_mission_scan_timer`) that appends one row per tick through `DataRecorder.append_ctd_scan_row()` and closes the file (`status = complete`) when the duration elapses. The stage then completes through `exp_end`.
- **Sidecar refresh:** `CrashSafeCsvSession.append()` rewrites the `.meta.json` sidecar (atomic `os.replace`) at most every `SIDECAR_REFRESH_S = 2.0 s`, so `rows` and `updated_at` stay current for long sessions. `close()` writes the final `status`, `ended_at` and `rows`.
- **Timeline ruler:** `estimate_stage_duration_s()` (`app/missions/timeline.py`) sums the expected duration of the steps (`ocp` `time`, `move_deg` travel time from `deg` and the active `set_speed` rpm, `scan` `duration_s`, `delay_s` after a timed action overlapping it instead of adding to it). `max_duration_s` only caps the estimate and is used on its own when the steps give no estimate. The ruler span is `max(start_at_s + estimate)` over all stages.

---

## 2. Fault Classification & State Machine Invariants

When a stage raises an exception during execution, `looks_like_link_failure()` (`app/missions/link_watch.py`) inspects both the current `ConnState` and exception text:
- **Configuration / Authorship Errors** (e.g., unknown operation, missing parameter, invalid path) fail immediately without retry.
- **Transient Link Failures** (e.g., `serial not open`, CRC mismatch, `DeviceIsOpen=False`, heartbeat timeout) transition the task to `waiting_online` when `on_offline == OnOffline.WAIT_RECONNECT`.
- **Slot Retention & Stage Replay:** While in `waiting_online`, the task retains its lane, device, and RS485 adapter locks so subsequent stages in the same lane cannot overtake it. Once `DeviceHub` or `ensure_online` restores `ConnState.ONLINE`, `TimelineSession` resets the stage to `pending` and replays it deterministically from step `0`.

---

## 3. HAL Plugin Authoring Guide: Adding a New Instrument

To integrate a new hardware instrument (e.g., an optical spectrometer) into DECOR:

### Step 1: Register the Logical Device ID
Add the new device identifier to `DeviceId` in `app/core/models.py`:
```python
class DeviceId(str, Enum):
    ANALYZER = "analyzer"
    MOTOR = "motor"
    RELAY = "relay"
    CTD = "ctd"
    SPECTROMETER = "spectrometer"
```

### Step 2: Implement a `BaseDriver` Subclass
Create `app/drivers/spectrometer.py` inheriting from `BaseDriver` (`app/drivers/base.py`):
```python
from typing import Any
from app.core.models import ConnState, DeviceId, DeviceStatus, WorkState
from app.drivers.base import BaseDriver

class SpectrometerDriver(BaseDriver):
    device_id = DeviceId.SPECTROMETER

    def connect(self, **kwargs: Any) -> None:
        with self._lock:
            if self.simulate:
                self._mark(ConnState.ONLINE, "Sim spectrometer connected", work=WorkState.IDLE)
                return
            # Open physical transport (e.g., SerialSession) and verify handshake
            self._mark(ConnState.ONLINE, "Connected", work=WorkState.IDLE)

    def disconnect(self) -> None:
        with self._lock:
            # Close physical transport cleanly
            self._mark(ConnState.DISCONNECTED, "Disconnected", work=WorkState.IDLE)

    def health_check(self, timeout_s: float = 1.5) -> DeviceStatus:
        with self._lock:
            if self.simulate:
                return self._mark(ConnState.ONLINE, "Sim idle", latency_ms=self.sim_latency())
            # Perform lightweight device ping and report via apply_health_result()
            ok, latency_ms = True, 12.0
            return self.apply_health_result(ok, "OK" if ok else "No response", latency_ms)
```
Register the driver instance inside `DeviceHub.__init__()` (`app/core/hub.py`).

### Step 3: Bind DSL Operations & Schema Validation
1. Add operation validation rules in `ScriptEngine.validate()` (`app/scripts/engine.py`).
2. Add execution dispatch in `ScriptPlayer._submit_device_op()` (`app/missions/script_player.py`), routing blocking calls through `self._run_on_device(..., analyzer=False)`.
3. Update `schema/mission.schema.json` to include the new `device` and `op` enum values.
