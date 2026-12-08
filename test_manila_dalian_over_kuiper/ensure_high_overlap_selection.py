"""Prepare candidate routing, validate cached selection, then select if needed."""
import ast
from pathlib import Path
import subprocess
import sys
from network_environment import (experiment_timing, selection_report_for,
                                 full_satellite_network_isls, fixed_station_catalog)
from network_state_status import is_complete, routing_digest
from traffic_pairing import load_high_overlap_pairs


def ensure_selection(root=None):
    root = Path(root) if root is not None else Path(__file__).resolve().parent
    mode = next(ast.literal_eval(node.value) for node in ast.parse((root / "run_list.py").read_text()).body
                if isinstance(node, ast.Assign)
                and any(isinstance(target, ast.Name) and target.id == "traffic_matrix_mode" for target in node.targets))
    if mode != "apac_americas_high_overlap":
        print("Traffic mode does not require high-overlap selection:", mode)
        return
    duration, update = experiment_timing()
    network = root / "temp/gen_data" / full_satellite_network_isls
    if not is_complete(network, duration, update):
        subprocess.run([sys.executable, str(root / "step_1_generate_satellite_networks_state.py"), "--candidates"], cwd=root, check=True)
    if not is_complete(network, duration, update):
        raise ValueError("Candidate routing remains incomplete; selection was not started")
    report = root / selection_report_for(duration, update)
    if report.exists():
        import json
        load_high_overlap_pairs(fixed_station_catalog,
                                report, full_satellite_network_isls, duration, update)
        validation = json.loads(report.read_text())["route_validation"]
        if validation["ordered_fstate_content_sha256"] != routing_digest(network, duration, update):
            raise ValueError("Cached selection does not match candidate routing; archive the report before reselecting: " + str(report))
        print("Reusing validated flow selection:", report.name)
    else:
        from select_high_overlap_flows import select
        select(root)


if __name__ == "__main__":
    ensure_selection()
