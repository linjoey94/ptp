"""Clone an existing run into a new numbered directory; never reuse outputs."""
import argparse
import hashlib
import json
from pathlib import Path
import shlex
import subprocess
import sys

from run_list import get_tcp_run_list

HERE = Path(__file__).resolve().parent
SIMULATOR = HERE.parents[1] / "ns3-sat-sim" / "simulator"


def prepare(source, duration_s=None, queue_events=False):
    source = source.resolve(strict=True)
    config_path = source / "config_ns3.properties"
    text = config_path.read_text()
    config = dict(line.split("=", 1) for line in text.splitlines()
                  if "=" in line and not line.lstrip().startswith("#"))
    original_duration = int(config["simulation_end_time_ns"])
    duration = original_duration if duration_s is None else round(duration_s * 10**9)
    if not 0 < duration <= original_duration:
        raise ValueError("Duration must be positive and no longer than the source run")
    schedule_name = config["tcp_flow_schedule_filename"].strip().strip('"')
    if Path(schedule_name).is_absolute() or ".." in Path(schedule_name).parts:
        raise ValueError("Expected a schedule file within the source run")
    schedule = source / schedule_name
    schedule_bytes = schedule.read_bytes()
    updates = {"simulation_end_time_ns": str(duration),
               "enable_link_drop_logging": "true",
               "enable_link_queue_event_logging": str(queue_events).lower(),
               "enable_link_queue_sampling": "true",
               "link_queue_sampling_interval_ns": config.get("link_queue_sampling_interval_ns", "10000000")}
    lines = []
    for line in text.splitlines():
        key = line.split("=", 1)[0]
        lines.append(key + "=" + updates.pop(key) if key in updates else line)
    lines.extend(key + "=" + value for key, value in updates.items())
    number = 1
    while True:
        target = source.with_name(source.name + "_" + str(number))
        # Exclusive creation also handles concurrent runs without overwriting.
        try:
            target.mkdir(exist_ok=False)
            break
        except FileExistsError:
            number += 1
    (target / "logs_ns3").mkdir()
    (target / schedule_name).parent.mkdir(parents=True, exist_ok=True)
    (target / schedule_name).write_bytes(schedule_bytes)
    (target / "config_ns3.properties").write_text("\n".join(lines) + "\n")
    manifest = {"source_run": str(source), "new_run": str(target),
                "duration_ns": duration, "queue_events": queue_events,
                "source_config_sha256": hashlib.sha256(text.encode()).hexdigest(),
                "source_schedule_sha256": hashlib.sha256(schedule_bytes).hexdigest()}
    (target / "rerun_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-run", type=Path,
                        default=HERE / "temp/runs" / get_tcp_run_list()[0]["name"])
    parser.add_argument("--duration-s", type=float, help="Default: same duration as source")
    parser.add_argument("--queue-events", action="store_true",
                        help="Also record every device queue occupancy change (large files)")
    parser.add_argument("--prepare-only", action="store_true", help="Create new inputs without running")
    args = parser.parse_args()
    target = prepare(args.source_run, args.duration_s, args.queue_events)
    print("New run:", target, flush=True)
    print("Original results retained:", args.source_run.resolve(), flush=True)
    command = [sys.executable, str(SIMULATOR / "ns3"), "run",
               shlex.join(["main_satnet", "--run_dir=" + str(target)])]
    if args.prepare_only:
        print("Run this prepared experiment with:\ncd " + shlex.quote(str(SIMULATOR))
              + " && " + shlex.join(command))
        return
    with (target / "logs_ns3/console.txt").open("x") as console:
        result = subprocess.run(command, cwd=SIMULATOR, stdout=console, stderr=subprocess.STDOUT)
    print("Console:", target / "logs_ns3/console.txt", flush=True)
    raise SystemExit(result.returncode)


if __name__ == "__main__":
    main()
