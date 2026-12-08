"""Generate or reuse routing intervals while preserving existing network inputs."""
import argparse
import os
from pathlib import Path
import shutil
import tempfile
from network_environment import topology, experiment_timing, fixed_station_catalog
from network_state_status import mark_complete, is_complete
from experiment_manifest import sha256
from traffic_pairing import write_selected_ground_stations
import satgen

STATIC_INPUTS = (
    "ground_stations.basic.txt", "ground_station_mapping.csv", "ground_stations.txt",
    "tles.txt", "isls.txt", "description.txt", "gsl_interfaces_info.txt",
)


def render_static_inputs(network_dir, station_catalog):
    """Render expected inputs in a fresh directory before reusing shared topology."""
    network_dir = str(network_dir)
    print("Generating selected ground stations...")
    basic_file = network_dir + "/ground_stations.basic.txt"
    write_selected_ground_stations(station_catalog, basic_file,
                                   network_dir + "/ground_station_mapping.csv")
    satgen.extend_ground_stations(basic_file, network_dir + "/ground_stations.txt")
    
    print("Generating TLEs...")
    satgen.generate_tles_from_scratch_manual(
        network_dir + "/tles.txt",
        topology.NICE_NAME,
        topology.NUM_ORBS,
        topology.NUM_SATS_PER_ORB,
        topology.PHASE_DIFF,
        topology.INCLINATION_DEGREE,
        topology.ECCENTRICITY,
        topology.ARG_OF_PERIGEE_DEGREE,
        topology.MEAN_MOTION_REV_PER_DAY,
    )
    
    print("Generating ISLs...")
    satgen.generate_plus_grid_isls(
        network_dir + "/isls.txt",
        topology.NUM_ORBS,
        topology.NUM_SATS_PER_ORB,
        isl_shift=0,
        idx_offset=0,
    )
    
    print("Generating description...")
    satgen.generate_description(
        network_dir + "/description.txt",
        topology.MAX_GSL_LENGTH_M,
        topology.MAX_ISL_LENGTH_M,
    )
    
    ground_stations = satgen.read_ground_stations_extended(
        network_dir + "/ground_stations.txt"
    )
    num_satellites = topology.NUM_ORBS * topology.NUM_SATS_PER_ORB
    
    print("Generating GSL interfaces info...")
    satgen.generate_simple_gsl_interfaces_info(
        network_dir + "/gsl_interfaces_info.txt",
        num_satellites,
        len(ground_stations),
        1,
        1,
        1,
        1,
    )
    


def generate_network(candidates=False):
    if candidates:
        from network_environment import full_satellite_network_isls
        simulation_end_time_s, dynamic_state_update_interval_ms = experiment_timing()
        station_catalog = {node: dict(row) for node, row in fixed_station_catalog.items()}
    else:
        from run_list import (full_satellite_network_isls, dynamic_state_update_interval_ms,
                              simulation_end_time_s, station_catalog)
    if (type(simulation_end_time_s) is not int or simulation_end_time_s <= 0
            or type(dynamic_state_update_interval_ms) is not int or dynamic_state_update_interval_ms <= 0):
        raise ValueError("Duration and route interval must be positive integers")
    output_generated_data_dir = Path("temp/gen_data")
    network_dir = output_generated_data_dir / full_satellite_network_isls
    routes_dir = network_dir / f"dynamic_state_{dynamic_state_update_interval_ms}ms_for_{simulation_end_time_s}s"
    # The requested interval owns its own completion state. Other intervals can coexist.
    if os.path.lexists(routes_dir) and not is_complete(network_dir, simulation_end_time_s,
                                                      dynamic_state_update_interval_ms):
        raise FileExistsError("Requested routing exists but is incomplete; preserve it and inspect before retrying: " + str(routes_dir))
    with tempfile.TemporaryDirectory(prefix="ptp_expected_topology_") as temporary:
        expected = Path(temporary)
        render_static_inputs(expected, station_catalog)
        if network_dir.exists():
            mismatches = [name for name in STATIC_INPUTS
                          if not (network_dir / name).is_file()
                          or sha256(network_dir / name) != sha256(expected / name)]
            if mismatches:
                raise ValueError("Existing topology differs from configured inputs; no routing was written: "
                                 + ", ".join(mismatches))
        else:
            network_dir.mkdir(parents=True)
            for name in STATIC_INPUTS:
                shutil.copyfile(expected / name, network_dir / name)
    if is_complete(network_dir, simulation_end_time_s, dynamic_state_update_interval_ms):
        print("Reusing complete routing:", routes_dir)
        return network_dir
    # Reserve this interval before the helper runs. Interrupted attempts remain visible.
    routes_dir.mkdir()
    print("Generating forwarding state:", routes_dir, flush=True)
    satgen.help_dynamic_state(
        str(output_generated_data_dir),
        14,
        full_satellite_network_isls,
        dynamic_state_update_interval_ms,
        simulation_end_time_s,
        topology.MAX_GSL_LENGTH_M,
        topology.MAX_ISL_LENGTH_M,
        "algorithm_free_one_only_over_isls",
        True,
    )
    mark_complete(network_dir, simulation_end_time_s, dynamic_state_update_interval_ms)
    print("Success: generated", routes_dir)
    return network_dir


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidates", action="store_true", help="Generate fixed-20-city routes without loading a selected-flow report")
    args = parser.parse_args()
    os.chdir(Path(__file__).resolve().parent)
    generate_network(candidates=args.candidates)


if __name__ == "__main__":
    main()
