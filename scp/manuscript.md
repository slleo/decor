# DECOR: A Declarative Workflow Engine for Reproducible Laboratory Automation

**Authors & Affiliations:**
Yingfei Gong $^{a, *}$ (`gongyf@nimte.ac.cn`), Di Xu $^{a}$ (`xudi@nimte.ac.cn`)

$^{a}$ *Ningbo Institute of Materials Technology and Engineering, Chinese Academy of Sciences, Ningbo 315201, China*

$^{*}$ **Corresponding Author:** Yingfei Gong (`gongyf@nimte.ac.cn`)

---

## Highlights

Please submit as separate file: `Highlights.txt` or `Highlights.docx`

(3–5 items, each ≤85 characters including spaces)

1. Declarative JSON DSL with concurrent swimlanes for multi-instrument orchestration.

2. Hardware abstraction layer with thread isolation and shared-bus arbitration.

3. BNF-specified DSL and state machine with defined fault-recovery semantics.

4. Crash-safe fsync audit trails; hardware-free simulation sharing the scheduler.

5. Open-source (MIT); exercised in simulation, on a bench, and at sea.

---

## Abstract

Unattended laboratory and remote experiments require control of heterogeneous instruments over links that can drop. We present DECOR, an open-source declarative workflow engine for reproducible laboratory automation. Protocols are written as JSON mission files and checked by a static validator before any hardware is actuated. A scheduler executes concurrent swimlanes through a stage state machine with link-failure recovery, on top of a hardware abstraction layer that provides I/O worker isolation and shared-bus arbitration. Data are written to crash-safe CSV logs with atomic provenance records, and a hardware-free simulation backend shares the scheduling and persistence code. DECOR has been exercised in simulation, on a laboratory bench, and in an at-sea deployment; the field data are not released.

**Keywords:** declarative domain-specific language, workflow orchestration, concurrent scheduling, state machines, laboratory automation, reproducible cyber-physical systems

---

## 1. Motivation and Significance

Orchestrating heterogeneous physical instruments in remote or unattended settings, such as high-pressure chambers and in-situ electrochemical and environmental monitoring stations [1], poses distinct software engineering challenges compared to attended benchtop automation. In unattended deployments, communication links suffer transient dropouts, native vendor drivers can block indefinitely on unresponsive buses, and runtime failures cannot be debugged interactively until physical recovery. Reliable execution under these constraints requires well-defined operational semantics, predictable link-fault recovery, and crash-safe provenance logging.

Existing automation paradigms only partially satisfy these requirements:

- **Imperative scripts (Python/MATLAB):** Custom procedural scripts (typically 200–300 lines per multi-device workflow) tightly couple experimental logic with low-level serial handshakes, manual thread management, and ad-hoc `try/except` blocks, impeding static validation, version control, and post-hoc auditing [2].
- **Proprietary graphical environments (LabVIEW):** Vendor-specific dataflow tools introduce licensing lock-in, opaque binary diffs, and limited support for hardware-free execution.
- **Computational workflow engines (CWL [3], Nextflow [4]):** Declarative pipeline engines standardize reproducible bioinformatics and batch data analysis, but they target stateless computational tasks rather than stateful, resource-locked physical instruments.
- **Laboratory automation frameworks (ChemOS [5], synthetic chemistry platforms [6, 7], PyLabRobot [8], Bluesky [9]):** Recent frameworks decouple experimental protocols from vendor SDKs; however, they predominantly target benchtop synthesis or beamline acquisition with reliable local networking, lacking built-in temporal swimlane arbitration over shared half-duplex buses and autonomous transient link-drop replay.
- **Empirical software experiment runners (Experiment Runner [15]):** This Python framework automates measurement-based experiments over software systems, supporting factor–treatment designs, pause/resume without data loss, and third-party profiler integration. It orchestrates software measurement rather than physical instrument control, and does not address concurrent hardware swimlanes or transient link-drop recovery.

**DECOR** (Declarative Engine for Cyber-physical Lab Orchestration & Resilience) addresses these limitations through a declarative domain-specific language (DSL) [10] specified by a BNF grammar and a JSON Schema, coupled with a fault-tolerant execution engine. Specifically, DECOR expresses a multi-instrument workflow as a concise mission file (e.g., the 54-line reference mission in Listing 4) supporting concurrent swimlane execution (`timeline` mode) and sequential mission composition (`suite` mode). This specification enables static pre-flight validation, concurrent multi-instrument scheduling, and hardware-free offline execution.

---

## 2. Software Description

### 2.1 Software Architecture

DECOR separates user interaction, workflow scheduling, I/O isolation, and hardware drivers across four architectural layers (Figure 1). Software and executable metadata are summarized in Table 1 and Table 2.

1. **Presentation Layer (PySide6 GUI):** Provides a declarative mission editor, a device connection hub with USB VID/PID fingerprinting and protocol probing, a real-time swimlane execution monitor, and an integrated CSV/metadata browser.
2. **Core Orchestration Layer:** Parses JSON/JSONC mission specifications (`loader.py`), triggers scheduled runs with crash catch-up (`MissionScheduler`), coordinates concurrent swimlanes (`TimelineSession`) or sequential stages (`MissionRunner`), and dispatches asynchronous state events (`EventBus`).
3. **Hardware Abstraction & I/O Isolation Layer:** `DeviceIoService` maintains periodic health polling and readiness gates across logical device identifiers (`analyzer`, `motor`, `relay`, `ctd`). To prevent vendor SDK stalls from blocking the UI or scheduler, it dispatches blocking calls onto dedicated background workers (`SerialIo` and a Windows COM Single-Threaded Apartment worker `AnalyzerSta`) using strict priority scheduling (`ESTOP` > `CONTROL` > `CONNECT` > `NORMAL` > `HEALTH` > `POLL`) and request coalescing.
4. **Driver & Simulation Layer:** Four `BaseDriver` subclasses wrap the CS100M potentiostat (Windows COM/`pywin32`), Modbus RTU stepper motor, RS485 relay controller, and AML CTD scanner, each paired with a hardware-free simulator (Figure 1, L4).

```mermaid
%%{init: {'theme': 'base', 'themeVariables': { 'fontSize': '14px', 'fontFamily': 'Arial'}}}%%
flowchart TB
    subgraph L1["1. Presentation Layer (PySide6 GUI)"]
        direction LR
        UI1["Connection Hub &<br/>Port Fingerprinting"]
        UI2["Declarative JSON<br/>Mission Editor"]
        UI3["Real-Time<br/>Swimlane Monitor"]
        UI4["Audit Log &<br/>Data Browser"]
    end

    subgraph L2["2. Core Orchestration & Safety Layer"]
        direction TB
        subgraph L2_Top[" "]
            direction LR
            MS["Timeline & Serial Runner<br/>(Swimlanes, Shared-Bus Locks)"]
            EB["FSM & Fault Classifier<br/>(wait_reconnect, data_stall)"]
        end
        subgraph L2_Bot[" "]
            direction LR
            DH["Device Hub & Priority I/O<br/>(Coalescing & Worker Isolation)"]
            DR["CrashSafeCsvSession<br/>(Per-Row fsync + .meta.json)"]
        end
    end

    subgraph L3["3. Hardware Abstraction Layer (HAL)"]
        HAL_IF["BaseDriver Interface:  connect()  |  disconnect()  |  health_check()  |  _mark()"]
    end

    subgraph L4["4. Driver & Simulation Layer"]
        direction TB
        subgraph REAL["Physical Hardware Drivers"]
            direction TB
            subgraph R_Row1[" "]
                direction LR
                D1["Analyzer (CS100M)<br/>Windows COM STA (OCP, EIS, CV)"]
                D2["Motor (Stepper)<br/>Modbus RTU (32,000 steps/rev)"]
            end
            subgraph R_Row2[" "]
                direction LR
                D3["Relay (32-Channel)<br/>RS485 Frame Protocol"]
                D4["CTD (AML)<br/>ASCII CLI (11-Channel Scan)"]
            end
        end
        SIM["Built-in Hardware-Free Simulator (Validation Mode)<br/>Analyzer-SIM  |  Motor-SIM  |  Relay-SIM  |  CTD-SIM"]
    end

    L1 <-->|JSON Mission & Signals| L2
    L2 <-->|Logical DeviceId| L3
    HAL_IF -->|Production Mode| REAL
    HAL_IF -.->|Simulation Mode| SIM

    style L1 fill:#f0f4f8,stroke:#2b6cb0,stroke-width:1.5px
    style L2 fill:#ebf8ff,stroke:#2c5282,stroke-width:1.5px
    style L3 fill:#e6fffa,stroke:#285e61,stroke-width:1.5px
    style L4 fill:#fffaf0,stroke:#9c4221,stroke-width:1.5px
    style SIM fill:#fefcbf,stroke:#b7791f,stroke-width:1.5px,stroke-dasharray: 5 5
    style L2_Top fill:none,stroke:none
    style L2_Bot fill:none,stroke:none
    style R_Row1 fill:none,stroke:none
    style R_Row2 fill:none,stroke:none
```

**[Figure 1: Four-layer software architecture of DECOR, integrating modular laboratory abstraction [11] with priority I/O isolation and a hardware-free simulation backend.]**

### 2.2 Software Functionalities

DECOR defines a JSON-based declarative DSL structured around temporal swimlanes. A `mission` specifies global fault policies and device operation `stages`, whereas a `suite` composes multiple missions sequentially.

**Formal BNF Grammar:**

```bnf
Document      ::= Mission | Suite
Mission       ::= '{' "kind": "mission", "name": String, Properties*, "stages": '[' Stage (',' Stage)* ']' '}'
Suite         ::= '{' "kind": "suite", "name": String, Properties*, "sequence": '[' String (',' String)* ']' '}'

Properties    ::= "execution": ("timeline" | "serial")
                | "on_fail": ("abort" | "continue")
                | "on_offline": ("wait_reconnect" | "continue" | "abort")
                | "reconnect_interval_s": Number
                | "reconnect_max_wait_s": Number

Stage         ::= '{'
                    "id": StageID,
                    "label"?: String,
                    "lane"?: LaneName,
                    "start_at_s"?: Number,
                    "device": DeviceName,
                    "steps": '[' Step (',' Step)* ']',
                    "complete_when"?: CompletionRule,
                    "max_duration_s"?: Number,
                    "on_timeout"?: ("stop_then_continue" | "stop_then_abort" | "abort")
                  '}'

CompletionRule::= '{' "mode": ("any" | "all"), "conditions": '[' Condition (',' Condition)* ']' '}'
Condition     ::= '{' "type": ("exp_end" | "data_stall" | "script_done"), "window_s"?: Number, "min_stable"?: Integer '}'
Step          ::= '{' "op": OperationType, Param* '}'
OperationType ::= "ocp" | "eis" | "cv" | "pot" | "gal" | "lsv" | "dpv" | "impe"
                | "open" | "close" | "all_open" | "all_close"
                | "set_speed" | "move_deg" | "move_counts" | "stop"
                | "scan" | "monitor_start" | "monitor_stop" | "command"
                | "wait_end" | "delay_s" | "log"
```

This grammar covers the constructs used in this paper and is a subset of the full format. It omits the optional descriptive and scheduling fields of missions and suites (`version`, `enabled`, `description`, `category`, `experiment`, `tags`, `schedule`, `concurrency`), the stage fields `delay_after_s`, `skip`, `tags`, a per-stage `on_offline` policy with its reconnect settings, and stages that refer to an external `script` file instead of inlining `device` and `steps`. The per-operation parameters (`Param*`) are not enumerated either. The complete definition is `schema/mission.schema.json`, and the static validator described here accepts the same format.

**Core Runtime Capabilities:**

1. **Timeline Scheduling and Resource Locking:** Under `execution: "timeline"`, a monotonic scheduler (`100 ms` tick) dispatches each stage $S$ once elapsed mission time $t \ge \text{start\_at\_s}$ and three resource invariants hold: (i) *intra-lane ordering* (all prior stages sharing `lane` have reached a terminal state), (ii) *logical device exclusion* (`device` is idle), and (iii) *physical adapter exclusion* (when Modbus motors and RS485 relays share a half-duplex serial adapter `rs485:<port>`, concurrent frames are serialized automatically).
2. **Stage Lifecycle State Machine and Link-Fault Recovery:** Each stage is a task in the state machine of Figure 2 (`pending`, `running`, `waiting_complete`, `waiting_online`, `done`, `failed`, `skipped`). Device connectivity is tracked separately by `DeviceHub` through the connection states `DISCONNECTED`, `CONNECTING`, `ONLINE`, `DEGRADED`, `OFFLINE`, `ERROR`, and `BUSY`; consecutive failed health checks degrade a device and eventually mark it `OFFLINE`. When a step raises an error, `looks_like_link_failure()` classifies it as a transient link drop (e.g., CRC errors, closed serial ports, heartbeat timeouts) or as a configuration or logic error. With `on_offline: "wait_reconnect"`, a link drop moves the stage to `waiting_online` while it keeps its lane and bus-slot ownership; the scheduler polls the device every `reconnect_interval_s` seconds (`3.0 s` in Listing 4), and once the device is `ONLINE` again the stage returns to `pending` and is replayed from its first step. With `continue` the stage is `skipped`, and with `abort` it is `failed`. Because a replayed stage re-issues all of its steps, stages containing non-idempotent operations (e.g., valve switching) should be designed to tolerate repetition.
3. **Completion & Data-Stall Guards:** Beyond static `max_duration_s` watchdogs, stages support boolean `complete_when` predicates (`any`/`all`) combining hardware completion flags (`exp_end`) with a non-destructive telemetry progress check (`data_stall`), preventing indefinite hangs if instrument firmware fails to assert completion.
4. **Static Pre-flight Validation & Plugin Extensibility:** Before any hardware is actuated, every mission or suite document passes a static validator (`app/missions/validator.py`) that uses only the Python standard library. It reports all problems in one pass with JSON-path locations (e.g. `stages[1].steps[0].rpm: must be within [0.1, 30] RPM, got 99`), covering device names, operation sets, numeric ranges, and policy enumerations. The normative specification is the published JSON Schema [12] (`schema/mission.schema.json`); `tests/test_validator.py` guards against drift between the validator and the schema. Adding a new instrument class requires registering a logical identifier in `DeviceId` (`app/core/models.py`), implementing a `BaseDriver` subclass, and registering it in `DeviceHub`—no changes to the scheduler or UI.

```mermaid
%%{init: {'theme': 'base', 'themeVariables': { 'fontSize': '13px', 'fontFamily': 'Arial'}}}%%
stateDiagram-v2
    [*] --> pending
    pending --> running : t >= start_at_s, lane/device/bus slots free
    pending --> skipped : device offline, on_offline = continue
    pending --> waiting_online : device offline, on_offline = wait_reconnect

    running --> waiting_complete : steps issued, complete_when pending
    running --> done : steps finished
    waiting_complete --> done : complete_when satisfied
    done --> [*]

    running --> waiting_online : link failure, on_offline = wait_reconnect
    waiting_complete --> waiting_online : link failure, on_offline = wait_reconnect
    waiting_online --> pending : device ONLINE again, replay from first step
    waiting_online --> failed : reconnect_max_wait_s exceeded

    running --> skipped : link failure, on_offline = continue
    running --> failed : error (on_offline = abort or non-link error)

    running --> done : max_duration_s, on_timeout = stop_then_continue
    waiting_complete --> done : max_duration_s, on_timeout = stop_then_continue
    waiting_online --> done : max_duration_s, on_timeout = stop_then_continue
    running --> failed : max_duration_s, on_timeout = stop_then_abort / abort
    waiting_complete --> failed : max_duration_s, on_timeout = stop_then_abort / abort
    waiting_online --> failed : max_duration_s, on_timeout = stop_then_abort / abort

    failed --> [*]
    skipped --> [*]
```

**[Figure 2: Stage lifecycle state machine of `TimelineSession`. A link failure under `on_offline: wait_reconnect` moves a stage to `waiting_online` while it keeps its lane and device slots; once the device is back online the stage returns to `pending` and is replayed from its first step. Timeouts apply in `running`, `waiting_complete`, and `waiting_online`. A cut link is detected at the next device operation. `delay_after_s` handling is omitted for clarity. The transitions shown for `wait_reconnect`, `continue`, `abort`, and reconnect timeout are covered by `tests/test_link_recovery.py`.]**

### 2.3 Key Implementation Mechanisms

Listings 1–3 illustrate how DECOR enforces scheduling determinism, worker quarantine, and crash-safe persistence at runtime.

**Listing 1: Concurrent swimlane and shared-bus arbitration (`app/missions/timeline_session.py`).**
`TimelineSession` evaluates monotonic wall time alongside lane, logical device, and half-duplex RS485 adapter locks before dispatching any pending stage:

```python
class TimelineSession(QObject):
    def _on_clock(self) -> None:
        elapsed = self.elapsed_s  # time.monotonic() - self._t0
        for t in self._tasks:
            if t.status != "pending" or elapsed + 1e-6 < t.start_at:
                continue
            if self._lane_ready(t) and self._device_ready(t):
                self._try_start(t)

    def _device_ready(self, t: _Task) -> bool:
        if not self._device_lock:
            return True
        dev_key = lane_device_key(t.stage)
        if dev_key and self._busy_devices.get(dev_key) not in (None, t.token):
            return False
        # Serialize half-duplex frames when motor & relay share an RS485 port
        adapter_key = self._adapter_key(t.stage)  # e.g., "rs485:COM3"
        if adapter_key and self._busy_adapters.get(adapter_key) not in (None, t.token):
            return False
        return True
```

**Listing 2: Hung-worker thread quarantine and COM STA regeneration (`app/core/device_io.py`).**
Because native vendor SDKs (such as Windows COM libraries) can deadlock inside uninterruptible C calls, `DeviceIoService` monitors active job durations using a monotonic watchdog. Upon timeout, the stalled worker thread is quarantined in `_abandoned` and replaced by a new worker generation with a freshly initialized COM apartment:

```python
class DeviceIoService(QObject):
    def _watch_timeouts(self) -> None:
        now = time.monotonic()
        for channel, worker in (("serial", self._serial), ("analyzer", self._analyzer)):
            snap = worker.active_snapshot() if worker else None
            if snap and (now - snap[2]) >= snap[3]:  # snap: (job_id, name, t0, timeout_s)
                self._isolate_channel(channel, snap[0], f"I/O timeout after {snap[3]:g}s")

    def _isolate_channel(self, channel: str, job_id: str, reason: str) -> None:
        old = self._analyzer if channel == "analyzer" else self._serial
        self._fail_job(job_id, reason)
        old.request_stop()
        self._abandoned.append(old)  # Quarantine hung thread without blocking UI/scheduler
        if channel == "analyzer":
            self._analyzer_gen += 1
            self._analyzer_ready.clear()
            self._spawn("analyzer")  # Re-initialize fresh worker & COM STA apartment
        else:
            self._serial_gen += 1
            self._spawn("serial")
        self.worker_isolated.emit(channel, reason)
```

**Listing 3: Configurable `fsync` persistence (default: every row) and atomic sidecar provenance (`app/core/data_recorder.py`).**
In the default configuration (`fsync_every = 1`), which every analyzer, CTD, motor, and relay data file uses, each record is flushed to physical storage via `os.fsync` before the next one is accepted. The daily device-status log under `data/logs/` is the exception and is synchronized every 5 rows. Each data file is paired with an atomically replaced `.meta.json` sidecar (`os.replace`) capturing device serial numbers, method parameters, and run status in accordance with FAIR scientific data principles [13]. `os.fsync` asks the operating system to commit the data to the storage device:

```python
class CrashSafeCsvSession:
    def append(self, row: dict[str, Any]) -> None:
        with self._lock:
            if self._closed or self._writer is None:
                return
            out = {k: row.get(k, self.defaults.get(k, "")) for k in self.fieldnames}
            out.setdefault("wall_time", datetime.now().isoformat(timespec="milliseconds"))
            self._writer.writerow(out)
            self._rows += 1
            if self._rows % self.fsync_every == 0:
                self._fp.flush()
                os.fsync(self._fp.fileno())  # Commit to storage every `fsync_every` rows (default 1)

    def _write_sidecar(self) -> None:
        payload = {**self.meta, "rows": self._rows, "updated_at": datetime.now().isoformat(timespec="seconds")}
        tmp = self._sidecar_path().with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self._sidecar_path())  # Atomic metadata swap prevents torn JSON
```

---

## 3. Illustrative Examples

### 3.1 Concurrent Multi-Instrument Mission (`manuscript_mission`)

Listing 4 presents the reference mission specification (`script/missions/manuscript_mission.json`) coordinating an AML CTD environmental scanner, a Modbus stepper motor, a 32-channel RS485 relay controller, and a CS100M electrochemical workstation across four concurrent swimlanes (`ctd`, `motor`, `relay`, and `analyzer`).

**Listing 4: Declarative JSON mission specification (`script/missions/manuscript_mission.json`).**

```json
{
  "kind": "mission",
  "name": "manuscript_mission",
  "execution": "timeline",
  "on_fail": "continue",
  "on_offline": "wait_reconnect",
  "reconnect_interval_s": 3.0,
  "reconnect_max_wait_s": 0.0,  # 0.0 means no timeout (reconnect forever)
  "stages": [
    {
      "id": "ctd_scan", "lane": "ctd", "device": "ctd", "start_at_s": 0.0,
      "steps": [ { "op": "scan", "duration_s": 50.0 } ],
      "max_duration_s": 70.0
    },
    {
      "id": "motor_initial", "lane": "motor", "device": "motor", "start_at_s": 10.0,
      "steps": [
        { "op": "set_speed", "rpm": 2.0 },
        { "op": "move_deg", "deg": 90.0, "forward": true },
        { "op": "delay_s", "value": 7.5 },
        { "op": "stop" }
      ],
      "max_duration_s": 20.0
    },
    {
      "id": "relay_open", "lane": "relay", "device": "relay", "start_at_s": 15.0,
      "steps": [
        { "op": "open", "channel": 1 },
        { "op": "delay_s", "value": 30.0 },
        { "op": "close", "channel": 1 }
      ],
      "max_duration_s": 45.0
    },
    {
      "id": "analyzer_ocp", "lane": "analyzer", "device": "analyzer", "start_at_s": 15.0,
      "steps": [
        { "op": "ocp", "time": 30, "freq": 1 },
        { "op": "wait_end", "timeout_s": 60.0 },
        { "op": "stop" }
      ],
      "max_duration_s": 60.0
    },
    {
      "id": "motor_final", "lane": "motor", "device": "motor", "start_at_s": 45.0,
      "steps": [
        { "op": "set_speed", "rpm": 2.0 },
        { "op": "move_deg", "deg": 90.0, "forward": false },
        { "op": "delay_s", "value": 7.5 },
        { "op": "stop" }
      ],
      "max_duration_s": 20.0
    }
  ]
}
```

Figure 3 shows the nominal timeline. The CTD scan and two motor rotations occupy dedicated lanes throughout; at $t = 15\text{ s}$ the relay and analyzer lanes start together, overlapping with the running CTD scan. All five stages complete by $t \approx 52.5\text{ s}$, well below the $125\text{ s}$ serial sum, demonstrating the concurrency benefit of the swimlane model.

```mermaid
%%{init: {'theme': 'base', 'themeVariables': { 'fontSize': '13px', 'fontFamily': 'Arial'}}}%%
gantt
    title Concurrent Swimlane Execution (manuscript_mission, 0-52.5 s)
    dateFormat X
    axisFormat %Ss

    section Lane 1: CTD
    timed scan 50 s @ 1 Hz          :active, ctd1, 0, 50

    section Lane 2: Motor
    motor_initial (+90 deg, 7.5 s)  :active, mot1, 10, 17.5
    motor_final (-90 deg, 7.5 s)    :active, mot2, 45, 52.5

    section Lane 3: Relay
    valve ch1 open (30 s)           :active, rel1, 15, 45

    section Lane 4: Analyzer
    OCP measurement (30 s)          :active, ana1, 15, 45
```

**[Figure 3: Nominal execution timeline of `manuscript_mission` across four concurrent swimlanes (`ctd`, `motor`, `relay`, `analyzer`). Bars show the expected work of each stage; the `max_duration_s` watchdogs (70 s, 20 s, 45 s, 60 s, 20 s) are safety upper bounds and are not drawn. A 90° move at 2 RPM takes 7.5 s.]**

### 3.2 Simulation Output and Verification

Executing DECOR in simulation mode runs `manuscript_mission` through the same `TimelineSession` and `CrashSafeCsvSession` code as a physical run; only the device drivers are replaced. The run writes one CSV file and one `.meta.json` sidecar per device and method into device-isolated folders `data/manuscript_mission/{analyzer,ctd,motor,relay}/`. A reader can reproduce the run with `python main.py --simulate --run manuscript_mission` followed by `python benchmarks/check_manuscript_run.py` (see `README.md`); because the simulated values are synthetic and time-driven, the exact numbers differ between runs; this section therefore describes the structure of the output and the properties it must satisfy.

**Output files.** Table 3 lists what each device records. The analyzer and CTD files are sampled on a timer, whereas the motor and relay files record one row per executed mission command.

**Table 3: Output of `manuscript_mission` in simulation mode (per device)**

| Device | File (under `data/manuscript_mission/`) | Rows | Recorded columns |
| :--- | :--- | :--- | :--- |
| Analyzer (OCP) | `analyzer/<timestamp>_OCP_Analyzer-SIM.csv` | 29 or 30: one per second for the 30 s measurement | `experiment_name`, `wall_time`, `t_s`, `E_V`, `I_A`, `method`, `sn` |
| CTD (timed scan) | `ctd/<timestamp>_scan.csv` | 51: one per second for the 50 s scan | `experiment_name`, `wall_time`, `date`, `time`, then the 11 AML channels `Vbat`, `Cond`, `TempCT`, `DO`, `TempDO`, `Pressure`, `AMT_V`, `AMP_PH`, `Salinity`, `Density`, `Depth` |
| Motor | `motor/<timestamp>_status.csv` | 6: `set_speed`, `move_deg`, `stop` for each of the two rotations | `experiment_name`, `wall_time`, `event`, `rpm`, `direction`, `deg`, `counts`, `speed_param`, `work`, `message`, `slave`, `port` |
| Relay | `relay/<timestamp>_channels.csv` | 2: `open` and `close` of channel 1, 30 s apart | `experiment_name`, `wall_time`, `event`, `status`, `on_count`, `open_channels`, `slave`, `port`, `message` |

Each CSV file has a sidecar named `<csv name>.meta.json` that records the device, the method and its parameters, the device serial number (`Analyzer-SIM` in simulation), the experiment name, start and end times, the CSV file name, the row count, and a run status. The status is `complete` after a normal finish. The sidecar is replaced atomically, as in Listing 3, so a crash leaves either the previous or the new valid JSON document.

The analyzer row count varies by one between runs (29 or 30 for a 30 s window at 1 Hz) because the sampling timer is not phase-locked to the instrument's experiment start. The properties below therefore concern the sampling interval and monotonicity.

**Properties a run must satisfy.** The following properties can be checked by inspecting the CSV files and sidecars of any run. Each is guaranteed by a mechanism in the code, not by the output of one particular run.

1. **Temporal monotonicity.** The analyzer `t_s` is produced by a sampling timer and strictly increases (no backward step) at a nominal 1 Hz interval.
2. **Timed sampling.** The CTD `scan` with `duration_s = 50` runs on a fixed 1 Hz timer, which gives about one row per second; the stage ends on its own duration and its sidecar status is `complete`.
3. **Output schema.** Table 3 specifies the row count and column set for each device; in particular, the motor records kinematics (counts, `speed_param`, direction) derived from `COUNTS_PER_REV = 32000`, and the CTD records all 11 AML channels in every row.
4. **Scheduling fidelity.** The scheduler dispatches a stage only when the elapsed time is at least its `start_at_s`, so stages start at or after the planned 0, 10, 15, 15, and 45 s, with a small dispatch delay from the 100 ms scheduler tick; the mission ends with result `ok` after about 53 s. The checker `benchmarks/check_manuscript_run.py` verifies that each stage started within 0.5 s of its planned time, reading the planned times from the mission document.
5. **Concurrency isolation.** One folder and one file are written per device and method, so no rows of different lanes interleave in one file. The scheduler rules behind this are covered by `tests/test_concurrency.py`, which runs the real scheduler against a fake relay: stages of one lane never overlap and run in `start_at_s` order, two stages on one device never overlap while `device_lock` is on (and may when it is off), stages on different devices do overlap, no stage starts before its `start_at_s`, and every lane and device slot is released at the end. These tests assert ordering and overlap only, not speed, so they do not depend on the machine.

The simulated signals are synthetic. The analyzer follows a first-order relaxation of the potential toward a plateau with a decaying double-layer current, and the CTD channels follow slowly drifting sinusoids. They exercise the scheduling and persistence pipeline.

Link-fault recovery is covered by `tests/test_link_recovery.py`, which runs the real `TimelineSession` and `ScriptPlayer` against a fake relay whose link is cut and restored (Figure 2 transitions). The tests verify stage replay from the first step, slot retention during `waiting_online`, the three `on_offline` policies, and the reconnect timeout; a non-link error is never retried.

---

## 4. Impact

Table 4 contrasts DECOR with computational workflow engines, open-source laboratory automation toolkits, and commercial instrumentation software across six architectural dimensions.

**Table 4: Architectural Comparison of Laboratory and Scientific Workflow Orchestration Tools**

| Software / Tool | Primary Domain | Workflow Specification | Concurrent Hardware Swimlanes | Built-in Link Reconnect FSM | Hardware-Free Simulation | Crash-Safe Provenance (`fsync`) |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **DECOR (This work)** | Cyber-physical & marine labs | Declarative JSON DSL + Schema | Yes (Timeline + shared-bus lock) | Yes (`wait_reconnect` + stage replay) | Yes (Built-in HAL simulators) | Yes (Per-row `fsync` + `.meta.json`) |
| **CWL [3] / Nextflow [4]** | Computational pipelines | Declarative YAML / Groovy DSL | Process DAGs (non-hardware) | Job retries (container-level) | Containerized data replay | Checkpoints (no hardware I/O) |
| **ChemOS [5]** | Autonomous chemical discovery | Python API / JSON configs | Async experimental loops | Basic error handling | Requires external simulator | Database / file logging |
| **PyLabRobot [8]** | Liquid-handling robotics | Imperative Python OOP API | Manual `asyncio` | Manual exception handling | Visualizer / mock backend | User-implemented |
| **Bluesky / Ophyd [9]** | Synchrotron & lab acquisition | Python generator RunEngine | Async event plans | Manual plan suspension/resume | Simulated Ophyd devices | Document stream callbacks |
| **LabVIEW** | Industrial & benchtop test | Proprietary graphical dataflow | Manual parallel While-loops | Custom error-cluster wiring | Requires custom mock VIs | Custom file I/O VIs |

DECOR has been deployed in two field settings: a laboratory bench test in which all four instrument drivers were exercised against their physical counterparts, and an at-sea underwater experiment in which the CTD, relay, stepper motor, and analyzer were orchestrated on board a research vessel. Operational-safety and data-governance policies restrict the release of the raw telemetry, the vessel track, and the mission timestamps of that campaign; the simulated benchmark of Section 3 provides a fully reproducible proxy that exercises the same scheduling and persistence code paths.

The methodological contribution has two parts:

- **Declarative protocol authoring:** The multi-instrument workflow of Section 3.1 is encoded as a 54-line declarative JSON document (Listing 4) that is statically validated before any hardware is actuated, in place of imperative code that must manually coordinate serial ports, Windows COM apartments, worker threads, timeout watchdogs, and CSV flushing. Pre-execution validation catches syntax errors, unknown operations, and out-of-range parameters at authoring time.
- **Hardware-free execution and crash-safe provenance:** The simulation backend replaces only the device drivers, so the `TimelineSession`, `CompletionWatcher`, and `CrashSafeCsvSession` code paths are identical to those of a physical run. Researchers and reviewers can therefore exercise the scheduler, state machine, and persistence layer on a standard workstation. The desktop application and the headless command-line entry point record data through the same `MissionRecorder` class and produce identical file sets. Per-row `fsync` logging and `wait_reconnect` stage replay are designed to preserve committed data across transient link interruptions; both paths are covered by automated tests.

---

## 5. Conclusions

We have presented DECOR, an open-source declarative workflow engine for reproducible orchestration of heterogeneous laboratory instrumentation. By combining a BNF- and JSON Schema-specified swimlane DSL, a static pre-flight validator, an explicit fault-classifying stage state machine, priority I/O worker isolation, and crash-safe `fsync` audit logging, DECOR enables auditable multi-instrument experiments without imperative control scripts. Its scheduling and persistence behavior is demonstrated here through a simulated four-instrument benchmark. The drivers for the CS100M potentiostat, Modbus stepper motor, RS485 relay controller, and AML CTD sensor were run on a laboratory test bench, and the software was used on board in an at-sea underwater deployment; the field data are not released.

**Limitations and Future Work:** The evidence reported here consists of simulated output (Section 3.2) and automated tests on a simulated link cut; the bench runs and the at-sea test are not accompanied by published data, and long-term unattended operation remains to be evaluated. The implementation runs on Windows 10/11 only: the CS100M driver's Windows COM dependency and USB serial-port fingerprinting cannot be satisfied in a Linux container, so reproducibility relies on simulation mode and the unit tests rather than a container image. Future work will focus on publishing instrument runs as citable records, extending the DSL with sensor-triggered branching for adaptive execution, and integrating open-source multi-platform potentiostat drivers [14] to remove the Windows constraint.

---

## Declarations

**Data and Code Availability:**
DECOR source code, JSON Schema (`schema/mission.schema.json`), the static validator and its unit tests (`app/missions/validator.py`, `tests/test_validator.py`), the link-fault recovery tests (`tests/test_link_recovery.py`), the tests of the data recorder and of the command-line run (`tests/test_mission_recording.py`, `tests/test_headless.py`), the scheduler concurrency tests (`tests/test_concurrency.py`), the `manuscript_mission` benchmark configuration (`script/missions/manuscript_mission.json`), and a script that checks the output of a simulated run (`benchmarks/check_manuscript_run.py`) are openly available under the MIT License at [GitHub repository URL / Zenodo DOI].

**Declaration of Competing Interest:**
The authors declare that they have no known competing financial interests or personal relationships that could have appeared to influence the work reported in this paper.

**CRediT Authorship Contribution Statement:**
**Yingfei Gong:** Conceptualization, Methodology, Software, Writing – original draft, Supervision, Project administration.
**Di Xu:** Validation, Data curation, Resources, Writing – review & editing.


**Declaration of Generative AI and AI-Assisted Technologies in the Manuscript Preparation and Software Development:**
During the preparation of this work and the development of the software, the authors used generative AI tools for language polishing and readability improvement of the manuscript, and utilized Cursor (an AI-assisted code editor) to assist with code implementation and refactoring. No generative AI tools were used to create or alter figures, nor to generate or fabricate experimental data. After using these tools/services, the authors thoroughly reviewed, tested, and edited all code and text as needed, and take full responsibility for the functionality of the software and the content of the published article.

---

## References

[1] Cuartero M. Electrochemical sensors for in-situ measurement of ions in seawater. Sensors and Actuators B: Chemical 2021;334:129635. doi: 10.1016/j.snb.2021.129635

[2] Christensen M, Yunker LPE, Shiri P, Zepel T, Prieto PL, Grunert S, Bork F, Hein JE. Automation isn't automatic. Chemical Science 2021;12(47):15473–15490. doi: 10.1039/D1SC04588A

[3] Crusoe MR, Abeln S, Iosup A, Amstutz P, Chilton J, Tijanić N, et al. Methods included: Standardizing computational reuse and portability with the Common Workflow Language. Communications of the ACM 2022;65(6):54–63. doi: 10.1145/3486897

[4] Di Tommaso P, Chatzou M, Floden EW, Barja PP, Palumbo E, Notredame C. Nextflow enables reproducible computational workflows. Nature Biotechnology 2017;35(4):316–319. doi: 10.1038/nbt.3820

[5] Roch LM, Häse F, Kreisbeck C, Tamayo-Mendoza T, Yunker LPE, Hein JE, Aspuru-Guzik A. ChemOS: An orchestration software to democratize autonomous discovery. PLOS ONE 2020;15(4):e0229862. doi: 10.1371/journal.pone.0229862

[6] Abolhasani M, Kumacheva E. The rise of self-driving labs in chemical and materials sciences. Nature Synthesis 2023;2(6):483–492. doi: 10.1038/s44160-023-00331-5

[7] Mehr SHM, Craven M, Leonov AI, Keenan G, Cronin L. A universal system for digitization and automatic execution of the chemical synthesis literature. Science 2020;370(6512):101–108. doi: 10.1126/science.abc2986

[8] Wierenga RP, Golas SM, Ho W, Coley CW, Esvelt KM. PyLabRobot: An open-source, hardware-agnostic interface for liquid-handling robots and accessories. Device 2023;1(4):100111. doi: 10.1016/j.device.2023.100111

[9] Allan D, Caswell T, Campbell S, Rakitin M. Bluesky's ahead: A multi-facility collaboration for an a la carte software project for data acquisition and management. Synchrotron Radiation News 2019;32(3):19–22. doi: 10.1080/08940886.2019.1608121

[10] Mernik M, Heering J, Sloane AM. When and how to develop domain-specific languages. ACM Computing Surveys 2005;37(4):316–344. doi: 10.1145/1118890.1118892

[11] Lunt AM, Fakhruldeen H, Pizzuto G, Longley L, White A, Rankin N, Clowes R, Alston B, Gigli L, Day GM, Cooper AI, Chong SY. Modular, multi-robot integration of laboratories: an autonomous workflow for solid-state chemistry. Chemical Science 2024;15(7):2456–2463. doi: 10.1039/D3SC06206F

[12] Pezoa F, Reutter JL, Suarez F, Ugarte M, Vrgoč D. Foundations of JSON Schema. In: Proceedings of the 25th International Conference on World Wide Web (WWW '16); 2016. p. 263–273. doi: 10.1145/2872427.2883029

[13] Wilkinson MD, Dumontier M, Aalbersberg IJ, Appleton G, Axton M, Baak A, et al. The FAIR Guiding Principles for scientific data management and stewardship. Scientific Data 2016;3:160018. doi: 10.1038/sdata.2016.18

[14] Irving P, Cecil R, Yates MZ. MYSTAT: A compact potentiostat/galvanostat for general electrochemistry measurements. HardwareX 2021;9:e00163. doi: 10.1016/j.ohx.2020.e00163

[15] Karsten M, Dragomir AC, Apsan R, Stoico V, Malavolta I. Experiment runner: A tool for the automatic orchestration of experiments targeting software systems. Science of Computer Programming 2026;252:103415. doi: 10.1016/j.scico.2025.103415

---

## Table 1: Code Metadata

| Nr. | Code metadata description | Value |
| :--- | :--- | :--- |
| C1 | Current code version | v1.0.0 |
| C2 | Permanent link to code/repository used for this code version | [To be provided upon GitHub/Zenodo publication: DOI or URL] |
| C3 | Permanent link to Reproducible Capsule | Not applicable. No container image is provided because the analyzer driver requires Windows COM (see Section 5); the simulated benchmark runs from source with `python main.py --simulate --run manuscript_mission`. |
| C4 | Legal Code License | MIT License |
| C5 | Code versioning system used | git |
| C6 | Software code languages, tools, and services used | Python 3.10+; PySide6; pyserial; pyqtgraph; qtawesome; pywin32 (Windows COM for Analyzer driver); PyInstaller (packaging only). Mission validation uses the Python standard library only. |
| C7 | Compilation requirements, operating environments & dependencies | OS: Windows 10/11 (64-bit); Python >= 3.10; dependencies listed in requirements.txt (PySide6>=6.6.0, pyserial>=3.5, pyqtgraph>=0.13.3, qtawesome>=1.3.1, and pywin32>=306 on Windows only). Simulation mode does not require instrument hardware; the application and its drivers require Windows. On other platforms only the output checker (`benchmarks/check_manuscript_run.py`) runs. |
| C8 | If available, link to developer documentation/manual | README.md (installation), docs/manual.md (user guide), docs/architecture.md (developer guide, HAL extension), schema/mission.schema.json (formal DSL specification) |
| C9 | Support email for questions | gongyf@nimte.ac.cn |

---

## Table 2: Executable Software Metadata

| Nr. | Executable metadata description | Value |
| :--- | :--- | :--- |
| E1 | Executable software name | DECOR.exe |
| E2 | Availability of executable | Available as optional standalone release; Python source is primary distribution |
| E3 | Permanent link to executables of this version | [To be provided at GitHub Release page upon publication] |
| E4 | Operating systems for which the executable was tested | Windows 10 (64-bit), Windows 11 (64-bit) |
| E5 | Processor architecture | x64 (Intel/AMD 64-bit) |
| E6 | Installation instructions | Standalone: download `DECOR.exe` and double-click to launch. From source: `pip install -r requirements.txt && python main.py --simulate --run manuscript_mission`, then check the output with `python benchmarks/check_manuscript_run.py`. To watch the run in the window instead, start `python main.py --simulate` and run `manuscript_mission` from the Mission tab. |
| E7 | Availability of test datasets for the executable | Test input: examples/manuscript_mission.json (a copy of script/missions/manuscript_mission.json). Its output is generated by running it in simulation mode and checked with benchmarks/check_manuscript_run.py (README.md, "Output Layout"); no recorded output is distributed. |
| E8 | Source code for generating executable | Available in repository: `app/ui/`, `app/core/`, `app/missions/`, `app/drivers/` (packaged via PyInstaller) |
| E9 | Programming language used in creating executable | Python 3.10+ |
| E10 | Year executable was created | 2024–2026 |

