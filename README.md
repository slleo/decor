# DECOR: A Declarative Workflow Engine for Reproducible Laboratory Automation

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://python.org)


**DECOR** (Declarative Engine for Cyber-physical Lab Orchestration & Resilience) is an open-source workflow engine for reproducible orchestration of heterogeneous laboratory instrumentation. Instead of writing imperative control scripts, users author multi-device workflows as JSON Schema-validated mission specifications featuring concurrent swimlanes, defined fault-recovery semantics (`on_offline: wait_reconnect`), crash-safe `fsync` audit trails, and a built-in hardware-free simulation mode (`--simulate`) in which the physical drivers are replaced by simulators while the mission scheduler (`TimelineSession`) and the CSV/sidecar persistence layer (`CrashSafeCsvSession`) are the same code as in live operation.

---

## Key Features

- **Declarative Swimlane DSL:** Express multi-instrument workflows (`timeline` parallel swimlanes or `serial` sequences) and multi-mission `suite` packs in concise, version-controllable JSON/JSONC files.
- **Layered Hardware Abstraction Layer (HAL):** Unifies diverse protocols—Windows COM (`CS100M` potentiostat), Modbus RTU (stepper motors), custom RS485 frames (32-channel relay controllers), and ASCII serial CLI (`AML` CTD sensors)—under a standardized `BaseDriver` interface.
- **Fault Isolation & Recovery:**
  - Monotonic timeout watchdog quarantining stalled I/O worker threads and regenerating COM STA apartments (`DeviceIoService`).
  - Tri-level mutual exclusion (intra-lane ordering, logical device locks, and half-duplex shared RS485 bus arbitration).
  - Automatic transient link-drop classification (`looks_like_link_failure`) with slot retention and stage replay from the first step (`on_offline: wait_reconnect`).
  - Sliding-window `data_stall` detection guarding against unresponsive instrument firmware.
- **Crash-Safe Provenance & Hardware-Free Simulation:** Per-sample `os.fsync` CSV logging paired with atomically replaced `.meta.json` sidecars (`os.replace`), backed by built-in device simulators (`--simulate`). Simulated values are synthetic, are not instrument measurements, and are time-driven, so numerical values and the row count of timed streams differ slightly between runs.

---

## Repository Structure

```text
DECOR/
├── app/
│   ├── core/               # Priority I/O queues, thread isolation, fsync recorder, DeviceHub
│   ├── drivers/            # BaseDriver HAL and concrete drivers (analyzer, motor, relay, ctd)
│   ├── missions/           # DSL loader, TimelineSession, MissionRunner, CompletionWatcher
│   ├── scripts/            # Step-level validation and JSONC parser
│   └── ui/                 # PySide6 GUI, swimlane monitor, and data browser
├── docs/
│   ├── manual.md           # User manual (launch options, configuration, mission authoring, outputs)
│   └── architecture.md     # Developer guide (architecture, FSM, HAL plugin authoring)
├── script/
│   └── missions/                    # Mission Library read by the application
│       ├── manuscript_mission.json  # Reference four-device workflow from Section 3 of the paper
│       └── simulate_example.json    # Longer full-device showcase (not used in the paper)
├── examples/                        # Copies of both missions and how to run them (see examples/README.md)
├── benchmarks/                      # check_manuscript_run.py: checks a simulated run against Section 3.2
├── tests/                           # Unit tests: validator and link-fault recovery
├── data/                            # Runtime output, created on first run (see "Output Layout")
├── schema/
│   └── mission.schema.json          # Draft-07 JSON Schema for static mission validation
├── main.py                 # Application entry point
├── requirements.txt        # Python dependencies
└── LICENSE                 # MIT License
```

---

## Installation

### 1. Prerequisites
- **Operating System:** Windows 10 or Windows 11 (64-bit) (required for native Windows COM integration with the CS100M electrochemical workstation SDK).
- **Python:** Python 3.10 or higher (64-bit).
- **Other platforms:** `pip install -r requirements.txt` installs `pywin32` on Windows only. DECOR itself, its unit tests and its device drivers need Windows: several driver modules import Windows-only libraries (`msvcrt`, `ctypes.windll`) when they are loaded. On Linux or macOS only `benchmarks/check_manuscript_run.py` runs (it reads CSV and JSON files and needs nothing from DECOR), for example on a run recorded on a Windows machine.

### 2. Install from Source
```bash
git clone https://github.com/<your-org>/decor.git
cd decor
pip install -r requirements.txt
```

## Quick Start & Reproducing Paper Benchmarks

To reproduce the concurrent four-device benchmark (`manuscript_mission`: CTD, stepper motor, relay, and electrochemical analyzer; Section 3 of the accompanying paper) without physical hardware:

**Time needed.** Once the dependencies are installed (`pip install` depends on your network), the run takes about one minute: the mission itself lasts about 53 s, and the output check takes under 1 s. The unit tests take about 12 s.

1. **Run the benchmark mission without a window:**
   ```bash
   python main.py --simulate --run manuscript_mission
   ```
   The command runs the mission to its end, prints `manuscript_mission finished: ok`, and exits with status 0 (1 if the mission failed, 2 if it was not found or did not pass validation). It uses the same scheduler, drivers and recorder as the desktop application. Add `--data-dir <dir>` to write the files somewhere other than `data/`.
2. **Check the recorded files** with `python benchmarks/check_manuscript_run.py` (add `--root <dir>` if you used `--data-dir`; see [`benchmarks/README.md`](benchmarks/README.md)), or inspect them by hand (see "Output Layout" below). For `manuscript_mission` the mission ends with result `ok` after about `53 s`, and the runtime ruler spans about `52.5 s`.

To watch the run in the application instead, start it with `python main.py --simulate`, open the **Mission** tab, select **`manuscript_mission`** from the **Mission Library** (loaded from `script/missions/manuscript_mission.json`) and click **Run**. Without `--simulate` the application tries to connect to the ports in `setting.ini` at startup; with no hardware attached these attempts fail and are logged as warnings.

### Output Layout

All runtime output is written below `data/` (created on first run). Each CSV is paired with a `<name>.csv.meta.json` sidecar.

| Location | Content |
| :--- | :--- |
| `data/<mission name>/{analyzer,ctd,motor,relay}/` | Files recorded while the mission `<mission name>` runs (for example `data/manuscript_mission/` or `data/simulate_example/`). All four device folders are created for each run; a folder stays empty if its device recorded nothing (for example after an aborted run). |
| `data/default/{analyzer,ctd,motor,relay}/` | Data recorded outside any mission (manual operation, background CTD monitoring). This folder accumulates over time and is not part of the reference outputs. |
| `data/logs/YYYYMMDD_runlog.csv` | Daily device-status log. |

Application and fault logs are written to `logs/` (`decor.log`, `decor-fault.log`, `device-api.log`).

### Expected Result of `manuscript_mission`

A simulated run of `manuscript_mission` produces: `51` CTD rows (`1 Hz`, `50 s`), `29` or `30` analyzer OCP rows (`1 Hz`, `30 s`), `6` motor rows and `2` relay rows. Values are synthetic and time-driven, and the analyzer row count can differ by one between runs, so your output will match the structure and properties described in Section 3.2 of the paper but not its exact numbers. No recorded output is distributed with the repository: `data/` is generated by running the mission and is excluded from version control. Other missions such as `simulate_example` produce their own files under their own folder.

### Running the Tests

The unit tests need no hardware and no display:

```bash
python -m unittest discover -s tests -v
```

| Test file | What it checks |
| :--- | :--- |
| `tests/test_validator.py` | The static mission validator: both shipped missions are accepted, 17 kinds of invalid document are rejected with a JSON-path location, and the validator stays consistent with the script engine and `schema/mission.schema.json`. |
| `tests/test_link_recovery.py` | Link-fault recovery of `TimelineSession` against a fake relay whose link is cut and restored: `wait_reconnect` replay from the first step, slot ownership while waiting, reconnect timeout, `continue`, `abort`, and non-link errors. |

The link-recovery tests replace only the hardware edge with a fake driver and a simulated link cut; they do not exercise a physical instrument. The suite takes about 12 seconds.

---

## Documentation

- **User Manual:** See [`docs/manual.md`](docs/manual.md) for GUI usage, `setting.ini` hardware configuration, and complete JSON DSL syntax.
- **Examples and benchmark:** See [`examples/README.md`](examples/README.md) and [`benchmarks/README.md`](benchmarks/README.md).
- **Developer & Architecture Guide:** See [`docs/architecture.md`](docs/architecture.md) for internal concurrency invariants, state machine transitions, and step-by-step instructions on adding new hardware drivers.

---

## Citation & License

If you use DECOR in your research, please cite the accompanying *Science of Computer Programming* software publication. Released under the [MIT License](LICENSE).
