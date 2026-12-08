# TCP events, drops and version provenance

Use `run_list.py` to choose the experiment. To analyze completed version 5:

```python
run_mode = "existing"
run_version = 5
```

From this directory, run only:

```bash
../../env/bin/python step_4_generate_plots.py
../../env/bin/python step_5_verify.py
```

Step 4 preserves old data and plots. Repeated analyses get matching data/PDF
directories suffixed `_analysis_1`, `_analysis_2`, etc. It publishes the selected
analysis only after all outputs succeed; step 5 checks that selection.

New outputs include:

* `tcp_event_summary.csv`: actual data RTO expirations, retransmission events,
  repeated retransmitted payload bytes and recorded pre-backoff RTO values.
* `tcp_events.csv`: combined per-flow raw event records.
* `flow_drop_events.csv`: original drop observations plus flow/direction and
  interface attribution. Five-tuples distinguish reciprocal data from ACKs.
* `flow_drop_summary.csv`, `link_drop_summary.csv`, `tcp_drop_analysis.json`:
  attributed counts and explicit unknown/ambiguous observations.
* `plot_tcp_event_counts.pdf`, `plot_flow_drop_counts.pdf`: summary figures.
* Three-panel plots retain forward-path Queue only; RTO and retransmission
  event markers appear on the goodput panel. Handover comparison CSVs also
  include event counts in the before/after five-second windows.

Counts are observations, not unique lost packets or a loss rate. Repeated
retransmissions count separately. Missing logs are unknown, not zero. Old
traffic-control drops without an output device stay unknown. New executions
record the actual selected device through the observational `TcDeviceDrop`
trace; this does not change packet forwarding, capacities or drop decisions.

Step 2 creates `run_manifest.json` and preserves config, full schedule and
source copies. Step 3 builds once and executes synchronously, checking the
return code, `finished.txt` and schedule/result identities. Ctrl-C terminates
the launched process group. `execution_manifest.json` records success/failure,
executed source and binary/library hashes. Network state content hashes detect
changed shared topology/routing files. A failed run requires a new version.

Step 4 creates `analysis_manifest.json` with analysis source and log inventory.
Legacy runs are explicitly marked as lacking original execution provenance;
the current analysis cannot reconstruct their original executable/source.
Raw logs are inventoried by file size/mtime, not fully content-hashed; network
inputs and configuration/schedule are content-hashed. Keep the referenced
network data with the experiment; source snapshots do not copy all route data.

For a new simulation with improved interface/connection logging, use
`run_mode = "new"`, `run_version = None` and run steps 2–5 yourself.
Existing event analysis does not require a new simulation.
