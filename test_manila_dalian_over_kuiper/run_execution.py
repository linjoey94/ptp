"""Checked process execution without a shell pipeline or detached screen jobs."""

import csv
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys

from experiment_manifest import execution_manifest, verify_inputs
from output_safety import require_unused_outputs


# Enable decisions and signal reception without logging every TCP socket event.
V6_NS_LOG = "TcpHarpCubicV6=level_info|prefix_time"


def validate_completed_run(run_dir):
    run_dir = Path(run_dir)
    verify_inputs(run_dir)
    logs = run_dir / "logs_ns3"
    if not (logs / "finished.txt").exists() or (logs / "finished.txt").read_text().strip() != "Yes":
        raise RuntimeError(f"Simulation did not finish successfully: {logs / 'finished.txt'}")
    with (run_dir / "schedule.csv").open() as source:
        schedule = {int(r[0]): (int(r[1]), int(r[2])) for r in csv.reader(source)}
    with (logs / "tcp_flows.csv").open() as source:
        rows = list(csv.reader(source))
    if len(rows) != len(schedule) or {int(r[0]) for r in rows} != set(schedule):
        raise RuntimeError("Simulation flow results do not cover the traffic schedule")
    if any((int(r[1]), int(r[2])) != schedule[int(r[0])] for r in rows):
        raise RuntimeError("Simulation endpoints differ from the schedule")
    return rows


def run_experiment(run_dir, simulator, command=None):
    run_dir, simulator = Path(run_dir).resolve(), Path(simulator).resolve()
    verify_inputs(run_dir)
    logs = run_dir / "logs_ns3"
    require_unused_outputs([logs], allow_empty_directories=True)
    if (run_dir / "execution_manifest.json").exists():
        raise FileExistsError("This run already has an execution attempt; create a new version")
    logs.mkdir(parents=True, exist_ok=True)
    command = command or [sys.executable, str(simulator / "ns3"), "run", "--no-build",
                          shlex.join(["main_satnet", "--run_dir=" + str(run_dir)])]
    environment = os.environ.copy()
    environment["NS_LOG"] = V6_NS_LOG
    document = execution_manifest(run_dir, command, simulator,
                                  environment={"NS_LOG": V6_NS_LOG})
    process = None
    try:
        with (logs / "console.txt").open("x") as console:
            process = subprocess.Popen(command, cwd=simulator, stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT, text=True, start_new_session=True,
                                       env=environment)
            for line in process.stdout:
                console.write(line)
                console.flush()
                print(f"[{run_dir.name}] {line}", end="", flush=True)
            code = process.wait()
        document["returncode"] = code
        if code != 0:
            raise RuntimeError(f"ns-3 exited with status {code}; see {logs / 'console.txt'}")
        validate_completed_run(run_dir)
        document["status"] = "success"
    except BaseException as error:
        if process is not None and process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
        document["status"] = "failed"
        document["error"] = str(error)
        if process is not None:
            document["returncode"] = process.returncode
        raise
    finally:
        if process is not None and process.stdout is not None:
            process.stdout.close()
        document["finished_utc"] = datetime.now(timezone.utc).isoformat()
        temporary = run_dir / "execution_manifest.json.tmp"
        temporary.write_text(json.dumps(document, indent=2) + "\n")
        temporary.replace(run_dir / "execution_manifest.json")
    return document
