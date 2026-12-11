# Examples

Two ready-to-run mission documents. They are copies of the files under `script/missions/`, which is the only
folder DECOR reads missions from (the **Mission Library** of the Mission tab). Keep the two in sync: the copies here
exist so that a reader can find the examples without browsing the application tree.

| File | Devices | Stages | Duration | Purpose |
| :--- | :--- | :--- | :--- | :--- |
| [`manuscript_mission.json`](manuscript_mission.json) | CTD, stepper motor, relay, electrochemical analyzer | 5, on four concurrent swimlanes | about 53 s | The reference mission of Section 3 of the paper (Listing 4). |
| [`simulate_example.json`](simulate_example.json) | all four devices, a timer and a post-processing script stage | 11, on six lanes | about 405 s (7 min) | A longer showcase with EIS, CTD monitoring and a script stage. It is not used in the paper. |

Both documents pass the static validator (`app/missions/validator.py`) with no issues.

## Run an example

1. Install the dependencies:

   ```bash
   pip install -r requirements.txt
   ```

2. Run the mission in simulation mode, without a window and without hardware. The name is the file name in
   `script/missions/`; a path to any mission file also works:

   ```bash
   python main.py --simulate --run manuscript_mission
   python main.py --simulate --run examples/simulate_example.json
   ```

   The command exits with status 0 when the mission ends with result `ok`, 1 when it fails, and 2 when the mission
   is not found or does not pass validation. Files go to `data/<mission name>/`, or to the folder given by `--data-dir`.

3. To run it in the application instead, start `python main.py --simulate`, open the **Mission** tab, select the mission in
   the **Mission Library**, and click **Run**. `manuscript_mission` is already listed there because the application reads
   `script/missions/manuscript_mission.json`.

4. To add your own copy, put the JSON file into `script/missions/` and use the library's refresh action.

## Validate a mission without running it

This needs the DECOR dependencies on Windows: importing the validator also loads the device drivers, which import Windows-only libraries.

```bash
python -c "import json,sys; from app.missions.validator import validate_document; d=json.load(open(sys.argv[1], encoding='utf-8')); [print(i) for i in validate_document(d)] or print('no issues')" examples/manuscript_mission.json
```

The validator reports every problem in one pass, each with a JSON path (for example `stages[1].steps[0].rpm: must be within [0.1, 30] RPM, got 99`).
The formal specification of the format is `schema/mission.schema.json`.

## Where the output goes

Recorded files are written to `data/<mission name>/{analyzer,ctd,motor,relay}/` with one `.meta.json` sidecar per CSV file.
`data/` is created on first run and is not part of the repository. To check a run against the properties described in
Section 3.2 of the paper, use [`benchmarks/check_manuscript_run.py`](../benchmarks/README.md).
