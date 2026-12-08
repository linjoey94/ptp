"""Shared constellation and route configuration."""
from pathlib import Path
import sys

constellation = "starlink_550"  # kuiper_630 or starlink_550
_root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_root / "satgenpy"))
sys.path.insert(0, str(_root / "paper/satellite_networks_state"))
if constellation == "kuiper_630":
    import main_kuiper_630 as topology
elif constellation == "starlink_550":
    import main_starlink_550 as topology
else:
    raise ValueError("Unknown constellation")
num_satellites = topology.NUM_ORBS * topology.NUM_SATS_PER_ORB
# Fixed station identity is independent of flow selection and experiment timing.
from traffic_pairing import load_fixed_station_catalog
import hashlib
fixed_station_catalog = load_fixed_station_catalog(num_satellites)
_city_key = ",".join(str(row["original_local_id"]) for row in fixed_station_catalog.values())
fixed_station_hash = hashlib.sha256(_city_key.encode()).hexdigest()[:12]
full_satellite_network_isls = f"{constellation}_selected_20cities_{fixed_station_hash}_algorithm_free_one_only_over_isls"
high_overlap_report = f"high_overlap_10flows_{constellation}_fixed20_{fixed_station_hash}.json"


def experiment_timing():
    """Read timing without importing route-dependent traffic selection."""
    import ast
    values = {}
    for node in ast.parse(Path(__file__).with_name("run_list.py").read_text()).body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            key = node.targets[0].id
            if key in ("simulation_end_time_s", "dynamic_state_update_interval_ms"):
                values[key] = ast.literal_eval(node.value)
    duration, update = values["simulation_end_time_s"], values["dynamic_state_update_interval_ms"]
    if type(duration) is not int or type(update) is not int or duration <= 0 or update <= 0:
        raise ValueError("Duration and route interval must be positive integers")
    return duration, update


def selection_report_for(duration, update):
    if (duration, update) == (300, 100):
        return high_overlap_report
    path = Path(high_overlap_report)
    return f"{path.stem}_{update}ms_{duration}s{path.suffix}"
