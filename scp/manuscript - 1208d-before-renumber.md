# DECOR: A Declarative Workflow Engine for Reproducible Cyber-Physical Laboratory Automation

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

5. Open-source (MIT); validated on four instrument classes and in simulation.

---

## Abstract

Unattended laboratory and remote experiments—ranging from high-pressure reaction chambers to in-situ environmental monitoring stations—require coordinated control of heterogeneous instruments under intermittent connectivity and prolonged operator absence. Conventional automation approaches, including proprietary graphical environments and ad-hoc imperative scripts, assume continuous human supervision and lack formal fault-recovery semantics. We present DECOR, an open-source declarative workflow engine for reproducible cyber-physical laboratory automation. Experimental protocols spanning electrochemical workstations, stepper motors, relay controllers, and environmental sensors are authored as schema-validated JSON specifications rather than procedural control scripts. The architecture integrates: (1) a layered hardware abstraction layer (HAL) with priority-scheduled I/O worker isolation and shared-bus arbitration, (2) deterministic concurrent swimlane scheduling governed by an explicit stage lifecycle state machine and link-failure classification (`on_offline: wait_reconnect`), (3) crash-safe `fsync`-protected CSV audit logs paired with atomic `.meta.json` provenance records conforming to FAIR data principles, and (4) a deterministic, hardware-free simulation backend that executes the same scheduling and persistence pipeline as the physical drivers. Specified via a Backus–Naur Form (BNF) grammar and JSON Schema constraints, DECOR has been verified through simulation benchmarks and hardware-in-the-loop tests on four physical instrument classes.

**Keywords:** declarative domain-specific language, workflow orchestration, deterministic scheduling, formal state machines, laboratory automation, reproducible cyber-physical systems

---

## 1. Motivation and Significance

Orchestrating heterogeneous physical instruments in remote or extreme environments—such as high-pressure chambers and deep-sea in-situ electrochemical and environmental monitoring stations [1]—poses distinct software engineering challenges compared to benchtop automation. In unattended deployments, communication links suffer transient dropouts, native vendor drivers can block indefinitely on unresponsive buses, and runtime failures cannot be debugged interactively until physical recovery. Reliable execution under these constraints requires well-defined operational semantics, predictable link-fault recovery, and crash-safe provenance logging.

Existing automation paradigms only partially satisfy these requirements:

- **Imperative scripts (Python/MATLAB):** Custom procedural scripts (typically 200–300 lines per multi-device workflow) tightly couple experimental logic with low-level serial handshakes, manual thread management, and ad-hoc `try/except` blocks, impeding static validation, version control, and post-hoc auditing [2].
- **Proprietary graphical environments (LabVIEW):** Vendor-specific dataflow tools introduce licensing lock-in, opaque binary diffs, and limited support for deterministic hardware-free replay.
- **Computational workflow engines (CWL [3], Nextflow [4]):** Declarative pipeline engines standardize reproducible bioinformatics and batch data analysis, but they target stateless computational tasks rather than stateful, resource-locked physical instruments.
- **Laboratory automation frameworks (ChemOS [5], synthetic chemistry platforms [6, 7], PyLabRobot [8], Bluesky [9]):** Recent frameworks decouple experimental protocols from vendor SDKs; however, they predominantly target benchtop synthesis or beamline acquisition with reliable local networking, lacking built-in temporal swimlane arbitration over shared half-duplex buses and autonomous transient link-drop replay.

**DECOR** (Declarative Engine for Cyber-physical Lab Orchestration & Resilience) addresses these limitations through a formally specified declarative domain-specific language (DSL) [10] coupled with a fault-tolerant execution engine. Specifically, DECOR replaces ~200–300 lines of imperative control code with concise, JSON Schema-validated and BNF-specified mission files (e.g., 64 lines in our reference benchmark) supporting concurrent swimlane execution (`timeline` mode) and sequential mission composition (`suite` mode). This specification enables static pre-flight validation, deterministic multi-instrument scheduling, and hardware-free offline execution.

---

## 2. Software Description

### 2.1 Software Architecture

DECOR separates user interaction, workflow scheduling, I/O isolation, and hardware drivers across four architectural layers (Figure 1). Software and executable metadata are summarized in Table 1 and Table 2.

1. **Presentation Layer (PySide6 GUI):** Provides a declarative mission editor, a device connection hub with USB VID/PID fingerprinting and protocol probing, a real-time swimlane execution monitor, and an integrated CSV/metadata browser.
2. **Core Orchestration Layer:** Parses JSON/JSONC mission specifications (`loader.py`), triggers scheduled runs with crash catch-up (`MissionScheduler`), coordinates concurrent swimlanes (`TimelineSession`) or sequential stages (`MissionRunner`), and dispatches asynchronous state events (`EventBus`).
3. **Hardware Abstraction & I/O Isolation Layer:** `DeviceHub` maintains periodic health polling and readiness gates across logical device identifiers (`analyzer`, `motor`, `relay`, `ctd`). To prevent vendor SDK stalls from blocking the UI or scheduler, `DeviceIoService` dispatches blocking calls onto dedicated background workers (`SerialIo` and a Windows COM Single-Threaded Apartment worker `AnalyzerSta`) using strict priority scheduling (`ESTOP` > `CONTROL` > `CONNECT` > `NORMAL` > `HEALTH` > `POLL`) and request coalescing.
4. **Driver & Deterministic Simulation Layer:** Implements concrete instrument drivers inheriting from `BaseDriver`:
   - **Analyzer (`AnalyzerDriver`):** Wraps the CS100M electrochemical workstation SDK via Windows COM (`pywin32`), supporting OCP, EIS, CV, Potentiostatic, Galvanostatic, LSV, DPV, and IMPE methods. While the vendor library (`CSStudio6Lib.dll`) restricts physical control to Windows, the simulation backend (`Analyzer-SIM`) is platform-independent.
   - **Motor (`MotorDriver`):** Pure-Python Modbus RTU controller supporting RPM speed parameterization, directional degree/step positioning, and shared RS485 bus locking.
   - **Relay (`RelayDriver`):** Pure-Python 32-channel RS485 valve/switch controller.
   - **CTD (`CtdDriver`):** Pure-Python ASCII CLI driver for AML oceanographic environmental scanners.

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

    subgraph L4["4. Driver & Deterministic Simulation Layer"]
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

**[Figure 1: Four-layer software architecture of DECOR, integrating modular laboratory abstraction [12] with priority I/O isolation and deterministic simulation.]**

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

**Core Runtime Capabilities:**

1. **Timeline Scheduling & Tri-Level Mutual Exclusion:** Under `execution: "timeline"`, a monotonic scheduler (`100 ms` tick) dispatches each stage $S$ once elapsed mission time $t \ge \text{start\_at\_s}$ and three resource invariants hold: (i) *intra-lane ordering* (all prior stages sharing `lane` have reached a terminal state), (ii) *logical device exclusion* (`device` is idle), and (iii) *physical adapter exclusion* (when Modbus motors and RS485 relays share a half-duplex serial adapter `rs485:<port>`, concurrent frames are serialized automatically).
2. **Stage Lifecycle State Machine and Link-Fault Recovery:** Each stage is a task in the state machine of Figure 2 (`pending`, `running`, `waiting_complete`, `waiting_online`, `done`, `failed`, `skipped`). Device connectivity is tracked separately by `DeviceHub` through the connection states `DISCONNECTED`, `CONNECTING`, `ONLINE`, `DEGRADED`, `OFFLINE`, `ERROR`, and `BUSY`; consecutive failed health checks degrade a device and eventually mark it `OFFLINE`. When a step raises an error, `looks_like_link_failure()` classifies it as a transient link drop (e.g., CRC errors, closed serial ports, heartbeat timeouts) or as a configuration or logic error. With `on_offline: "wait_reconnect"`, a link drop moves the stage to `waiting_online` while it keeps its lane and bus-slot ownership; the scheduler polls the device every `reconnect_interval_s` seconds (`3.0 s` in Listing 4), and once the device is `ONLINE` again the stage returns to `pending` and is replayed from its first step. With `continue` the stage is `skipped`, and with `abort` it is `failed`. Because a replayed stage re-issues all of its steps, stages containing non-idempotent operations (e.g., valve switching) should be designed to tolerate repetition.
3. **Completion & Data-Stall Guards:** Beyond static `max_duration_s` watchdogs, stages support boolean `complete_when` predicates (`any`/`all`) combining hardware completion flags (`exp_end`) with a non-destructive telemetry progress check (`data_stall`), preventing indefinite hangs if instrument firmware fails to assert completion.
4. **Static Schema Validation & Plugin Extensibility:** Before hardware actuation, mission documents are validated against formal JSON Schema constraints [16] (`schema/mission.schema.json`) and step-level parameter rules (`ScriptEngine.validate`). Integrating a new instrument class requires only registering a logical identifier in `DeviceId` (`app/core/models.py`), implementing a `BaseDriver` subclass (`connect`, `disconnect`, `health_check`), and binding operation handlers in `ScriptPlayer` and `ScriptEngine` without modifying the scheduler or UI.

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

**[Figure 2: Stage lifecycle state machine of `TimelineSession`. A link failure under `on_offline: wait_reconnect` moves a stage to `waiting_online` while it keeps its lane and device slots; once the device is back online the stage returns to `pending` and is replayed from its first step. Timeouts apply in `running`, `waiting_complete`, and `waiting_online`. `delay_after_s` handling is omitted for clarity.]**

### 2.3 Sample Code Snippets Analysis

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

**Listing 3: Per-sample `fsync` persistence and atomic sidecar provenance (`app/core/data_recorder.py`).**
Every telemetry record is flushed to physical storage via `os.fsync` and paired with an atomically replaced `.meta.json` sidecar (`os.replace`) capturing device serial numbers, method parameters, and run status in accordance with FAIR scientific data principles [17]:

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
                os.fsync(self._fp.fileno())  # Physical disk commit per sample

    def _write_sidecar(self) -> None:
        payload = {**self.meta, "rows": self._rows, "updated_at": datetime.now().isoformat(timespec="seconds")}
        tmp = self._sidecar_path().with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self._sidecar_path())  # Atomic metadata swap prevents torn JSON
```

---

## 3. Illustrative Examples

### 3.1 Concurrent Multi-Instrument Mission (`manuscript_mission`)

Listing 4 presents the reference mission specification (`script/missions/manuscript_mission.json`) coordinating an AML CTD environmental scanner, a Modbus stepper motor, and a CS100M electrochemical workstation across three concurrent swimlanes (`ctd`, `motor`, and `analyzer`).

**Listing 4: Declarative JSON mission specification (`script/missions/manuscript_mission.json`).**

```json
{
  "kind": "mission",
  "name": "manuscript_mission",
  "description": "Practical multi-device workflow: CTD continuous monitoring, Motor + Analyzer sequential stages",
  "execution": "timeline",
  "on_fail": "continue",
  "on_offline": "wait_reconnect",
  "reconnect_interval_s": 3.0,
  "reconnect_max_wait_s": 0.0,
  "stages": [
    {
      "id": "ctd_continuous",
      "label": "CTD Continuous Monitoring",
      "lane": "ctd",
      "start_at_s": 0.0,
      "device": "ctd",
      "steps": [
        { "op": "scan", "duration_s": 50.0 }
      ],
      "max_duration_s": 60.0
    },
    {
      "id": "motor_initial",
      "label": "Motor - Initial Rotation (5s)",
      "lane": "motor",
      "start_at_s": 10.0,
      "device": "motor",
      "steps": [
        { "op": "set_speed", "rpm": 2.0 },
        { "op": "move_deg", "deg": 90.0, "forward": true },
        { "op": "stop" }
      ],
      "max_duration_s": 15.0
    },
    {
      "id": "analyzer_ocp",
      "label": "Analyzer - OCP Measurement (30s)",
      "lane": "analyzer",
      "start_at_s": 15.0,
      "device": "analyzer",
      "steps": [
        { "op": "ocp", "time": 30, "freq": 1 },
        { "op": "wait_end", "timeout_s": 60.0 },
        { "op": "stop" }
      ],
      "max_duration_s": 60.0
    },
    {
      "id": "motor_final",
      "label": "Motor - Final Rotation (5s)",
      "lane": "motor",
      "start_at_s": 45.0,
      "device": "motor",
      "steps": [
        { "op": "set_speed", "rpm": 2.0 },
        { "op": "move_deg", "deg": 90.0, "forward": false },
        { "op": "stop" }
      ],
      "max_duration_s": 10.0
    }
  ]
}
```

As shown in Figure 3, at $t = 0.0\text{ s}$ the CTD initiates a $50.0\text{ s}$ continuous environmental scan (`max_duration_s: 60.0`). At $t = 10.0\text{ s}$, the stepper motor executes `motor_initial`, rotating $90^\circ$ forward at $2.0\text{ RPM}$ (`speed_param = 938`, $8,000$ microsteps at `COUNTS_PER_REV = 32000`). At $t = 15.0\text{ s}$, the electrochemical analyzer begins a $30\text{ s}$ Open Circuit Potential (OCP) measurement (`1 Hz` nominal polling) concurrently with the ongoing CTD scan. Finally, at $t = 45.0\text{ s}$, the motor lane executes `motor_final`, rotating $90^\circ$ in reverse to return to its home position.

```mermaid
%%{init: {'theme': 'base', 'themeVariables': { 'fontSize': '13px', 'fontFamily': 'Arial'}}}%%
gantt
    title Concurrent Swimlane Execution (manuscript_mission, Active Window: 0–60s)
    dateFormat X
    axisFormat %Ss

    section Lane 1: CTD
    scan 50s (max 60s guard)        :active, ctd1, 0, 50
    idle / timeout guard            :crit, ctd2, 50, 60

    section Lane 2: Motor
    motor_initial (+90 deg, 2 RPM)  :active, mot1, 10, 18
    motor_final (-90 deg, 2 RPM)    :active, mot2, 45, 53

    section Lane 3: Analyzer
    OCP measurement (30s active)    :active, ana1, 15, 45
    idle / timeout guard (60s bound):crit, ana2, 45, 60
```

**[Figure 3: Execution timeline across three concurrent swimlanes (`ctd`, `motor`, `analyzer`) for `manuscript_mission`.]**

### 3.2 Deterministic Simulation Traces and Verification

Executing `DECOR` in simulation mode runs `manuscript_mission` through the identical `TimelineSession` and `CrashSafeCsvSession` pipeline without physical hardware, generating device-isolated CSV logs and `.meta.json` sidecars under `data/manuscript_mission/{analyzer,ctd,motor}/`:

**Analyzer OCP Trace (247 rows across 30 s observation):**
```csv
experiment_name,wall_time,t_s,E_V,I_A,method,sn
manuscript_mission,2026-12-03T11:22:16.439,0.14,0.12166768,1.5791485e-06,OCP,Analyzer-SIM
```

**Motor Trajectory Trace (4 state snapshots):**
```csv
experiment_name,wall_time,event,rpm,direction,deg,counts,speed_param,work,message,slave,port
manuscript_mission,2026-12-03T11:22:03.733,connect,0,,0,0,0,idle,Sim connected,1,COM1
```

**CTD Environmental Trace (514 rows across 50 s scan):**
```csv
experiment_name,wall_time,date,time,Vbat,Cond,TempCT,DO,TempDO,Pressure,Salinity,Density,Depth
manuscript_mission,2026-12-03T11:22:04.549,2026-12-03,11:22:04,12.580,5.876857,26.36948,259.22105,26.08,1.232,35.16,1024.5,2.18
```

**Sidecar Provenance Record (one per device per method):**
```json
{
  "device": "analyzer",
  "method": "OCP",
  "params": { "op": "ocp", "time": 30, "freq": 1 },
  "sn": "Analyzer-SIM",
  "experiment_name": "manuscript_mission",
  "started_at": "2026-12-03T11:22:16",
  "csv": "20261203_112216_OCP_Analyzer-SIM.csv",
  "status": "complete",
  "ended_at": "2026-12-03T11:22:46",
  "rows": 247,
  "updated_at": "2026-12-03T11:22:46"
}
```

Table 3 summarizes verification metrics obtained from the `manuscript_mission` simulation benchmark alongside hardware-in-the-loop tests across the physical instrument suite. Under simulated and physical serial disconnection tests, `TimelineSession` transitions the affected stage to `waiting_online`, retains lane and RS485 bus ownership, polls reconnection at `reconnect_interval_s = 3.0 s`, and replays the interrupted stage from its first step upon link restoration without corrupting previously `fsync`-committed CSV rows.

**Table 3: Verification Summary of Data Integrity, Concurrency, and Fault Recovery**

| Verification Dimension | Metric / Mechanism | Requirement | Observed Outcome | Status |
| :--- | :--- | :--- | :--- | :--- |
| **Temporal Monotonicity** | Analyzer `t_s` progression | Strictly non-decreasing (`backward_count == 0`) | `0` backward jumps across `247` rows (`0.1400–30.1457 s`) | ✓ |
| **Motion Kinematics** | Motor step scaling (`32,000` steps/rev) | Exact step & speed register parameterization (`2.0 RPM`) | `8,000` steps per `90°` stage; `speed_param = 938` | ✓ |
| **Multi-Sensor Schema** | CTD environmental vector | All 11 canonical AML oceanographic parameters logged | `Vbat, Cond, TempCT, DO, TempDO, Pressure, AMT_V, AMP_PH, Salinity, Density, Depth` (`514` rows) | ✓ |
| **Concurrency Isolation** | Swimlane data & bus separation | Zero cross-lane CSV interleaving; per-device buckets | Isolated outputs under `data/manuscript_mission/{analyzer,ctd,motor}/` + `.meta.json` | ✓ |
| **Link Fault Recovery** | `on_offline: wait_reconnect` FSM | Slot retention, 3.0 s polling, deterministic stage replay | Zero lost pre-fault samples; automatic stage replay on reconnect | ✓ |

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

DECOR impacts experimental cyber-physical research in two primary ways:

- **Reduction in Protocol Authoring and Maintenance Overhead:** Encoding the multi-instrument workflow in Section 3.1 requires **64 lines of declarative JSON** compared to **~200–300 lines of imperative Python** needed to manually coordinate serial ports, Windows COM apartments, worker threads, timeout watchdogs, and CSV flushing. Pre-execution JSON Schema validation eliminates syntax and parameter-range errors prior to hardware deployment.
- **Hardware-Free Execution and Crash-Safe Provenance:** Because the built-in simulation backend exercises the identical `TimelineSession`, `CompletionWatcher`, and `CrashSafeCsvSession` code paths as physical drivers, researchers and peer reviewers can exercise the scheduler, state machine, and persistence layer on standard workstations without specialized potentiostats or oceanographic sensors. Simulated values are produced by the simulator and are not instrument measurements; run-to-run numerical identity is not claimed. Per-sample `fsync` logging and `wait_reconnect` recovery are designed to preserve committed rows across transient communication interruptions.

---

## 5. Conclusions

We have presented DECOR, an open-source declarative workflow engine for reproducible orchestration of heterogeneous laboratory instrumentation. By combining a BNF- and JSON Schema-specified swimlane DSL, an explicit fault-classifying stage state machine, priority I/O worker isolation, and crash-safe `fsync` audit logging, DECOR enables unattended, auditable multi-instrument experiments without imperative control scripts. Verified through simulation benchmarks and hardware-in-the-loop tests on physical laboratory hardware (CS100M potentiostat, Modbus stepper motors, 32-channel RS485 relays, and AML CTD sensors), the software provides a foundation for reproducible, auditable cyber-physical experimentation.

**Limitations and Future Work:** The current implementation has been validated on Windows 10/11 environments. While the orchestration core and pure-Python drivers (Motor, Relay, CTD) are platform-agnostic, the CS100M electrochemical driver depends on proprietary Windows COM libraries and is constrained to Windows. Future work will focus on: (1) extending the DSL with closed-loop sensor-triggered branching predicates for adaptive mission execution, (2) integrating open-source multi-platform potentiostat drivers [18] to eliminate vendor OS dependencies, (3) adding a seeded simulation clock so that simulated runs can be compared bit-for-bit, and (4) conducting extended unattended trials in representative remote environments.

---

## Declarations

**Data and Code Availability:**
DECOR source code, formal JSON Schema (`schema/mission.schema.json`), and the `manuscript_mission` benchmark configuration (`script/missions/manuscript_mission.json`) and reference traces (`data/manuscript_mission/`) are openly available under the MIT License at [GitHub repository URL / Zenodo DOI].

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

[11] Sha L, Rajkumar R, Lehoczky JP. Priority inheritance protocols: An approach to real-time synchronization. IEEE Transactions on Computers 1990;39(9):1175–1185. doi: 10.1109/12.57058

[12] Lunt AM, Fakhruldeen H, Pizzuto G, Longley L, White A, Rankin N, Clowes R, Alston B, Gigli L, Day GM, Cooper AI, Chong SY. Modular, multi-robot integration of laboratories: an autonomous workflow for solid-state chemistry. Chemical Science 2024;15(7):2456–2463. doi: 10.1039/D3SC06206F

[13] Hoare CA. Communicating sequential processes. Communications of the ACM 1978;21(8):666–677. doi: 10.1145/359576.359585


[14] Alur R, Dill DL. A theory of timed automata. Theoretical Computer Science 1994;126(2):183–235. doi: 10.1016/0304-3975(94)90010-8

[15] Colaço JL, Pagano B, Pouzet M. A conservative extension of synchronous data-flow with state machines. In: Proceedings of the 5th ACM International Conference on Embedded Software (EMSOFT '05); 2005. p. 173–182. doi: 10.1145/1086228.1086255

[16] Pezoa F, Reutter JL, Suarez F, Ugarte M, Vrgoč D. Foundations of JSON Schema. In: Proceedings of the 25th International Conference on World Wide Web (WWW '16); 2016. p. 263–273. doi: 10.1145/2872427.2883029

[17] Wilkinson MD, Dumontier M, Aalbersberg IJ, Appleton G, Axton M, Baak A, et al. The FAIR Guiding Principles for scientific data management and stewardship. Scientific Data 2016;3:160018. doi: 10.1038/sdata.2016.18

[18] Irving P, Cecil R, Yates MZ. MYSTAT: A compact, low-cost, open-source potentiostat for electrochemical measurements. HardwareX 2021;9:e00163. doi: 10.1016/j.ohx.2020.e00163

---

## Table 1: Code Metadata

| Nr. | Code metadata description | Value |
| :--- | :--- | :--- |
| C1 | Current code version | v1.0.0 |
| C2 | Permanent link to code/repository used for this code version | [To be provided upon GitHub/Zenodo publication: DOI or URL] |
| C3 | Permanent link to Reproducible Capsule | [Optional: Zenodo/OSF link, if applicable; leave blank if N/A] |
| C4 | Legal Code License | MIT License |
| C5 | Code versioning system used | git |
| C6 | Software code languages, tools, and services used | Python 3.10+; PySide6; pyserial; pyqtgraph; numpy; pyyaml; pywin32 (Windows COM for Analyzer driver); jsonschema for mission validation |
| C7 | Compilation requirements, operating environments & dependencies | OS: Windows 10/11 (64-bit); Python >= 3.10; Core dependencies locked in requirements.txt: PySide6>=6.6.0, pyserial>=3.5, pyqtgraph>=0.13.3, qtawesome>=1.3.1, numpy>=1.24.0, pyyaml>=6.0, pillow>=10.0.0, pywin32>=306. Deterministic simulation mode runs on all platforms; physical hardware control validated on Windows only. |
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
| E6 | Installation instructions | Standalone: download `DECOR.exe` and double-click to launch. From source: `pip install -r requirements.txt && python main.py --simulate` |
| E7 | Availability of test datasets for the executable | Included in script/missions/manuscript_mission.json and data/manuscript_mission/ (reference simulation CSV/JSON traces) |
| E8 | Source code for generating executable | Available in repository: `app/ui/`, `app/core/`, `app/missions/`, `app/drivers/` (packaged via PyInstaller) |
| E9 | Programming language used in creating executable | Python 3.10+ |
| E10 | Year executable was created | 2024–2026 |

