# Benchmarks

`manuscript_mission` is the benchmark of the paper: four devices on four concurrent swimlanes, about 53 s long.
This folder contains the script that checks the output of a simulated run.

## Reproduce and check (about 1 minute)

1. Run the mission in simulation mode, without a window (see [`examples/README.md`](../examples/README.md)):

   ```bash
   python main.py --simulate --run manuscript_mission
   ```

   It prints `manuscript_mission finished: ok` after about 53 s. Add `--data-dir <dir>` to record somewhere else, and pass
   the same folder to the checker with `--root`. The same mission can also be started from the **Mission** tab of the
   application.

2. Check the recorded files:

   ```bash
   python benchmarks/check_manuscript_run.py
   ```

The script reads the CSV files and `.meta.json` sidecars under `data/manuscript_mission/` and the mission document
(`script/missions/manuscript_mission.json`). It needs no Qt, no display and no hardware, it does not start a mission,
and it runs on any platform. Use `--root <dir>` for another data directory and `--mission-file <path>` for another copy
of the mission document.
Exit status: `0` all checks passed, `1` at least one check failed, `2` no run folder or no mission document found.

The expected numbers (scan length, rotation angle and speed, relay hold time, stage start times) are read from the mission
document, so a change to the mission is checked against itself. Only two driver constants stay in the script: 32000
counts per revolution and the speed register of 938 at 2 RPM.

## What is checked

| Area | Check |
| :--- | :--- |
| Files | One CSV file and one sidecar per device; columns equal Table 3 of the paper. |
| Sidecars | Documented fields present, status `complete`, row count equal to the CSV row count. |
| Analyzer | Row count within one of the OCP window, `t_s` strictly increasing, mean interval about 1 s. |
| CTD | Row count within one of the scan length plus one, all 11 AML channels present in every row. |
| Motor | `set_speed`, `move_deg`, `stop` twice; the move is the planned angle in counts; first rotation forward and second reverse; position 0, 90, 0 degrees. |
| Relay | One `open` and one `close`, the planned hold time apart. |
| Scheduling | Each stage starts within 0.5 s of its planned `start_at_s` and in the planned order. |
| Concurrency | The valve brackets the OCP window, the stages overlap in time, the run ends near the planned 52.5 s and far below the serial sum of the stage durations, and each file holds one experiment name. |

The simulated values are synthetic and differ between runs, so the checks concern structure, sampling interval and
monotonicity. The analyzer row count can differ by one between runs.

## Scheduler tests

Two properties of the scheduler are tested separately from the benchmark run, with a fake relay in place of the hardware.
Neither needs an instrument, a serial port or a display:

- `tests/test_link_recovery.py`: link-fault recovery (a link that is cut and restored, `wait_reconnect`, `continue`, `abort`).
- `tests/test_concurrency.py`: lanes and devices (stages of one lane never overlap, `device_lock` keeps two stages off one
  device, different devices run together, no stage starts before its `start_at_s`, all slots are released).
  They assert ordering and overlap only, not speed, so they do not depend on the machine.

```bash
python -m unittest discover -s tests -v
```

## Evidence used by the checker

- The mission result `ok` is taken from the sidecars: every device file ends with status `complete`.
- Stage start times are the wall-clock times of each stage's first row, compared with the planned `start_at_s` within a tolerance of 0.5 s.
