"""Reserve fresh outputs in step 2 and remember them for steps 3 through 5."""

import hashlib
import csv
import json
import os
from pathlib import Path
import tempfile


def experiment_fingerprint(run, pairs, flow_size, start_time, seed):
    inputs = dict(run=run, pairs=pairs, flow_size=flow_size, start_time=start_time, seed=seed)
    return hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()


def versioned_name(base_name, version):
    if type(version) is not int or version < 0:
        raise ValueError("Version must be a non-negative integer")
    return base_name if version == 0 else f"{base_name}_{version}"


def reserve_run(base_name, version=None):
    """Never reuse any existing runs/data/pdf directory, including symlinks."""
    number = 0 if version is None else version
    while True:
        name = versioned_name(base_name, number)
        paths = [Path("temp") / kind / name for kind in ("runs", "data", "pdf")]
        if any(os.path.lexists(path) for path in paths):
            if version is not None:
                raise FileExistsError(f"Version {version} already has outputs: {name}. "
                                      'Choose run_mode="existing" or a different run_version.')
            number += 1
            continue
        paths[0].parent.mkdir(parents=True, exist_ok=True)
        try:
            paths[0].mkdir(exist_ok=False)
            return name
        except FileExistsError:
            if version is not None:
                raise FileExistsError(f"Run already exists: {name}")
            number += 1


def selected_run(base_name, fingerprint, version=None):
    if version is not None:
        name = versioned_name(base_name, version)
        run_dir = Path("temp/runs") / name
        if not all((run_dir / filename).is_file() for filename in ("config_ns3.properties", "schedule.csv")):
            raise FileNotFoundError(f"Version {version} is not prepared: {run_dir}; run step 2 in new mode")
        return name
    manifest = Path("temp/selected_runs.json")
    if not manifest.exists():
        return base_name
    entry = json.loads(manifest.read_text()).get(base_name)
    if not entry or entry["fingerprint"] != fingerprint:
        return base_name
    name = entry["name"]
    if Path(name).name != name or not (name == base_name or name.startswith(base_name + "_")):
        raise ValueError("Invalid selected run name")
    run_dir = Path("temp/runs") / name
    if not all((run_dir / filename).is_file() for filename in ("config_ns3.properties", "schedule.csv")):
        raise FileNotFoundError(f"Prepared run is missing inputs: {run_dir}; run step 2 again")
    return name


def validate_run_inputs(name, run, pairs, flow_size, start_time):
    """Do not analyze an existing version using different current settings."""
    directory = Path("temp/runs") / name
    config = dict(line.split("=", 1) for line in (directory / "config_ns3.properties").read_text().splitlines()
                  if "=" in line and not line.lstrip().startswith("#"))
    expected = {key: str(run[key]) for key in (
        "simulation_end_time_ns", "dynamic_state_update_interval_ns",
        "isl_data_rate_megabit_per_s", "gsl_data_rate_megabit_per_s", "tcp_socket_type")}
    expected.update(isl_max_queue_size_pkts=str(run["isl_queue_size_pkt"]),
                    gsl_max_queue_size_pkts=str(run["gsl_queue_size_pkt"]))
    for key in ("enable_harp_packet_marking", "harp_mark_duration_ns", "harp_echo_duration_ns",
                "enable_link_queue_sampling", "link_queue_sampling_interval_ns",
                "enable_link_queue_event_logging", "enable_link_drop_logging", "enable_gsl_random_loss",
                "enable_isl_utilization_tracking", "isl_utilization_tracking_interval_ns"):
        if key in run:
            value = run[key]
            expected[key] = (("true" if value else "false")
                             if isinstance(value, bool) else str(value))
    conflicts = [key for key, value in expected.items() if config.get(key) != value]
    if conflicts:
        raise ValueError(f"Selected version differs from run_list: {', '.join(conflicts)}")
    with (directory / "schedule.csv").open() as source:
        schedule = list(csv.reader(source))
    actual = [tuple(map(int, row[:5])) for row in schedule]
    expected_schedule = [(i, src, dst, flow_size, start_time) for i, (src, dst) in enumerate(pairs)]
    if actual != expected_schedule:
        raise ValueError("Selected version schedule differs from run_list traffic settings")


def select_prepared_runs(entries):
    """Publish only after all schedules have been written and checked."""
    manifest = Path("temp/selected_runs.json")
    saved = json.loads(manifest.read_text()) if manifest.exists() else {}
    saved.update(entries)
    with tempfile.NamedTemporaryFile(mode="w", dir=manifest.parent, delete=False) as output:
        json.dump(saved, output, indent=2)
        output.write("\n")
        temporary = output.name
    os.replace(temporary, manifest)
