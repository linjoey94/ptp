"""Preserve per-version input hashes, settings and source snapshots.

Old runs without a manifest are identified as legacy; provenance is never
retroactively represented as having been captured when they were executed.
"""

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import platform
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def config_values(run_dir):
    return dict(line.split("=", 1) for line in (Path(run_dir) / "config_ns3.properties").read_text().splitlines()
                if "=" in line and not line.lstrip().startswith("#"))


def input_hashes(run_dir):
    run_dir = Path(run_dir)
    schedule = config_values(run_dir)["tcp_flow_schedule_filename"].strip('"')
    if Path(schedule).is_absolute() or ".." in Path(schedule).parts:
        raise ValueError("Schedule must be within the run directory")
    return {name: sha256(run_dir / name) for name in ("config_ns3.properties", schedule)}


def verify_inputs(run_dir):
    run_dir = Path(run_dir)
    current = input_hashes(run_dir)
    network = None
    for filename in ("run_manifest.json", "execution_manifest.json"):
        path = run_dir / filename
        if path.exists():
            recorded = json.loads(path.read_text())
            if recorded["input_sha256"] != current:
                raise ValueError(f"Inputs changed since {filename}: {run_dir}; create a new version")
            if recorded.get("network_inputs", {}).get("complete"):
                network = network or network_inputs(run_dir)
                if recorded["network_inputs"] != network:
                    raise ValueError(f"Satellite/network routing data changed since {filename}: {run_dir}")
    return current


def network_inputs(run_dir):
    run_dir = Path(run_dir).resolve()
    config = config_values(run_dir)
    if "satellite_network_dir" not in config or "satellite_network_routes_dir" not in config:
        return {"complete": False, "reason": "No network paths in config"}
    network = (run_dir / config["satellite_network_dir"].strip('"')).resolve()
    routes = (run_dir / config["satellite_network_routes_dir"].strip('"')).resolve()
    static = {}
    missing = []
    for name in ("description.txt", "ground_stations.txt", "gsl_interfaces_info.txt", "isls.txt", "tles.txt"):
        path = network / name
        if path.is_file():
            static[name] = sha256(path)
        else:
            missing.append(name)
    digest, count = hashlib.sha256(), 0
    for time in range(0, int(config["simulation_end_time_ns"]), int(config["dynamic_state_update_interval_ns"])):
        for prefix in ("fstate", "gsl_if_bandwidth"):
            name = f"{prefix}_{time}.txt"
            path = routes / name
            if path.is_file():
                digest.update((name + ":" + sha256(path) + "\n").encode())
                count += 1
            elif len(missing) < 10:
                missing.append(name)
    return dict(network_dir=str(network), routes_dir=str(routes), static_files_sha256=static,
                dynamic_file_count=count, dynamic_sha256=digest.hexdigest(),
                complete=not missing, missing_examples=missing)


def _git(directory):
    def call(*args):
        result = subprocess.run(["git", "-C", str(directory), *args], capture_output=True, text=True)
        return result.stdout.strip() if result.returncode == 0 else None
    return dict(commit=call("rev-parse", "HEAD"), tracked_changes=call("status", "--short", "--untracked-files=no"))


def source_snapshot(destination):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=False)
    paths = set(HERE.glob("*.py")) | set((HERE / "templates").glob("*"))
    paths.add(HERE / "ground_station_regions.csv")
    paths.add(HERE / "fixed_ground_stations.csv")
    paths.update(HERE.glob("high_overlap_10flows*.json"))
    paths.add(ROOT / "paper/satellite_networks_state/input_data/"
              "ground_stations_cities_sorted_by_estimated_2025_pop_top_100.basic.txt")
    paths.add(HERE.parent / "run_integration_cubic.sh")
    paths.update((ROOT / "ns3-sat-sim/patches").glob("*.patch"))
    paths.update(ROOT / "ns3-sat-sim" / name for name in ("build.sh", "rebuild.sh", "apply-network-logging-patch.sh"))
    simulator = ROOT / "ns3-sat-sim/simulator"
    for directory, extensions in ((simulator / "scratch/main_satnet", ("*.cc", "*.h")),
                                   (simulator / "contrib/satellite-network", ("*.cc", "*.h")),
                                   (simulator / "contrib/basic-sim/model/apps", ("tcp-flow*.cc", "tcp-flow*.h")),
                                   (simulator / "contrib/basic-sim/helper/apps", ("tcp-flow*.cc", "tcp-flow*.h")),
                                   (simulator / "contrib/basic-sim/helper/core", ("tcp-optimizer.*",))):
        for extension in extensions:
            paths.update(directory.rglob(extension))
    for filename in ("tcp-cubic.cc", "tcp-cubic.h", "tcp-socket-base.cc", "tcp-socket-base.h"):
        paths.add(simulator / "src/internet/model" / filename)
    for directory in (simulator / "contrib/basic-sim/tools/plotting/plot_tcp_flow",
                      simulator / "contrib/basic-sim/tools/plotting/plot_link_queue"):
        paths.update(directory.glob("*.py"))
        paths.update(path for path in directory.glob("*.plt") if path.name != "temp.plt")
    paths.update((simulator / "src/traffic-control/model").glob("traffic-control-layer.*"))
    for directory in (ROOT / "satgenpy/satgen", ROOT / "paper/satellite_networks_state"):
        paths.update(directory.rglob("*.py"))
    hashes = {}
    for path in sorted(paths):
        if not path.is_file():
            continue
        relative = path.relative_to(ROOT)
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
        hashes[str(relative)] = sha256(target)
    return dict(files_sha256=hashes, git=_git(ROOT), basic_sim_git=_git(simulator / "contrib/basic-sim"),
                note="Source copies are authoritative for uncommitted/untracked files; Git commit alone is insufficient.")


def runtime_info():
    return dict(captured_utc=datetime.now(timezone.utc).isoformat(), python=sys.version,
                python_executable=sys.executable, platform=platform.platform())


def create_run_manifest(run_dir, settings):
    run_dir = Path(run_dir)
    document = dict(schema_version=1, stage="prepared", **runtime_info(), settings=settings,
                    config=config_values(run_dir), input_sha256=input_hashes(run_dir),
                    network_inputs=network_inputs(run_dir),
                    source=source_snapshot(run_dir / "source_snapshot/prepared"))
    # Preserve the actual schedule, not only its seed or first pair.
    shutil.copyfile(run_dir / "schedule.csv", run_dir / "source_snapshot/prepared_schedule.csv")
    shutil.copyfile(run_dir / "config_ns3.properties", run_dir / "source_snapshot/prepared_config.properties")
    if (run_dir / "traffic_pairs.csv").is_file():
        shutil.copyfile(run_dir / "traffic_pairs.csv", run_dir / "source_snapshot/prepared_traffic_pairs.csv")
    with (run_dir / "run_manifest.json").open("x") as target:
        json.dump(document, target, indent=2)
        target.write("\n")
    return document


def execution_manifest(run_dir, command, simulator, environment=None):
    run_dir, simulator = Path(run_dir), Path(simulator)
    document = dict(schema_version=1, stage="execution", status="running", command=command,
                    environment=environment or {},
                    **runtime_info(), input_sha256=verify_inputs(run_dir), config=config_values(run_dir),
                    prepared_manifest_available=(run_dir / "run_manifest.json").exists(),
                    network_inputs=network_inputs(run_dir),
                    source=source_snapshot(run_dir / "source_snapshot/executed"))
    binaries = list((simulator / "build/scratch/main_satnet").glob("ns*-main_satnet-*"))
    document["compiled_binaries_sha256"] = {str(p): sha256(p) for p in binaries if p.is_file()}
    libraries = []
    for component in ("basic-sim", "internet", "network", "core", "satellite-network", "satellite", "traffic-control"):
        libraries.extend((simulator / "build/lib").glob(f"libns*-{component}-*.so"))
    document["compiled_libraries_sha256"] = {str(p): sha256(p) for p in libraries if p.is_file()}
    with (run_dir / "execution_manifest.json").open("x") as target:
        json.dump(document, target, indent=2)
        target.write("\n")
    return document


def record_analysis(run_dir, data_dir):
    run_dir, data_dir = Path(run_dir), Path(data_dir)
    document = dict(schema_version=1, stage="analysis", **runtime_info(),
                    input_sha256=verify_inputs(run_dir), config=config_values(run_dir),
                    execution_manifest_available=(run_dir / "execution_manifest.json").exists(),
                    network_inputs=network_inputs(run_dir),
                    source=source_snapshot(data_dir / "source_snapshot/analyzed"))
    document["log_inventory"] = {p.name: dict(bytes=p.stat().st_size, modified_ns=p.stat().st_mtime_ns)
                                  for p in (run_dir / "logs_ns3").iterdir() if p.is_file()}
    document["note"] = "Legacy execution source cannot be reconstructed; raw log inventory records sizes/mtime, not content hashes."
    with (data_dir / "analysis_manifest.json").open("x") as target:
        json.dump(document, target, indent=2)
        target.write("\n")
