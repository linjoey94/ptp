# The MIT License (MIT)
#
# Copyright (c) 2020 ETH Zurich
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

import random
from network_environment import (constellation, num_satellites,
                                 full_satellite_network_isls as candidate_network, selection_report_for, fixed_station_catalog)
from traffic_pairing import (
    REGION_SOURCE, describe_traffic_pairs, generate_cross_region_pairing,
    load_station_catalog, compact_ground_stations, load_high_overlap_pairs,
)


# Core values
dynamic_state_update_interval_ms = 50                          # 50 millisecond update interval
simulation_end_time_s = 300                                    # 300-second experiment
enable_isl_utilization_tracking = True                          # Enable utilization tracking
isl_utilization_tracking_interval_ns = 1 * 1000 * 1000 * 1000   # 1 second utilization intervals
isl_data_rate_megabit_per_s =200.0                              # isl mbps
gsl_data_rate_megabit_per_s = 400.0                              # gsl mbps
isl_queue_size_pkt = 250                                      # isl queue packet
gsl_queue_size_pkt = 250                                # gsl queue packet
link_queue_sampling_interval_ns = 10_000_000                    # 10-ms queue snapshots
enable_link_queue_sampling = True
enable_link_queue_event_logging = True
enable_link_drop_logging = True
enable_gsl_random_loss = False
enable_harp_packet_marking = True
harp_mark_duration_ns = 250_000_000
harp_echo_duration_ns = 250_000_000
if type(link_queue_sampling_interval_ns) is not int or link_queue_sampling_interval_ns <= 0:
    raise ValueError("link_queue_sampling_interval_ns must be a positive integer")

# Derivatives
dynamic_state_update_interval_ns = dynamic_state_update_interval_ms * 1000 * 1000
simulation_end_time_ns = simulation_end_time_s * 1000 * 1000 * 1000
dynamic_state = "dynamic_state_" + str(dynamic_state_update_interval_ms) + "ms_for_" + str(simulation_end_time_s) + "s"

num_flows = 10  # Five APAC -> Americas and five Americas -> APAC, not reciprocal pairs
if num_flows not in (10, 20, 50, 100):
    raise ValueError("num_flows must be 10, 20, 50 or 100")

# Version 0 is the original directory; version 1/2/... uses _1/_2/... .
# new: step 2 creates fresh inputs. existing: skip step 2 and use steps 3–5.
# None: automatically allocate in step 2; otherwise follow its last selection.
run_mode = "new"  # "new" or "existing"
run_version = None  # None, 0, 1, 2, ...
if run_mode not in ("new", "existing"):
    raise ValueError('run_mode must be "new" or "existing"')
if run_version is not None and (type(run_version) is not int or run_version < 0):
    raise ValueError("run_version must be None or a non-negative integer")

# High-overlap mode uses the twenty fixed stations in fixed_ground_stations.csv.
# "apac_americas_high_overlap": five directed flows each way, distinct endpoints/country pairs.
# "asia_americas_reciprocal": each pair connects Asia to Americas, in both directions.
# "global_reciprocal": preserve the original city pairing with new topology IDs.
traffic_matrix_mode = "apac_americas_high_overlap"
num_ground_stations = len(fixed_station_catalog) if traffic_matrix_mode == "apac_americas_high_overlap" else 100
ground_station_node_ids = list(range(num_satellites, num_satellites + num_ground_stations))
traffic_matrix_seed = 123456789
flow_size_byte = 1_000_000_000_000
flow_start_time_ns = 0

def generate_reciprocal_random_pairing(servers, seed):
    """Generate deterministic reciprocal pairs, compatible with Python 3.12."""
    if len(servers) < 2 or len(servers) % 2 != 0:
        raise ValueError("Reciprocal pairing requires an even number of at least two servers")
    if len(set(servers)) != len(servers):
        raise ValueError("Ground-station node IDs must be unique")
    seed_rng = random.Random(seed)
    seed_rng.randint(0, 100000000)  # Legacy draw used by the paper experiment
    pairing_rng = random.Random(seed_rng.randint(0, 100000000))
    remaining = set(servers)
    pairs = []
    while remaining:
        # networkload 1.3 sampled a set directly; Python 3.12 requires a sequence.
        first, second = pairing_rng.sample(sorted(remaining), 2)
        pairs.extend([(first, second), (second, first)])
        remaining.remove(first)
        remaining.remove(second)
    return pairs

station_catalog = {}
asia_ground_station_ids = []
americas_ground_station_ids = []
traffic_pair_details = []
if traffic_matrix_mode == "global_reciprocal":
    traffic_pairs = generate_reciprocal_random_pairing(
        ground_station_node_ids, traffic_matrix_seed)[:num_flows]
    traffic_matrix_name = constellation + "_random_reciprocal_tm"
elif traffic_matrix_mode == "apac_americas_high_overlap":
    if num_flows != 10:
        raise ValueError("High-overlap mode requires ten directed flows")
    station_catalog = {node: dict(row) for node, row in fixed_station_catalog.items()}
    traffic_pairs = load_high_overlap_pairs(
        station_catalog, selection_report_for(simulation_end_time_s, dynamic_state_update_interval_ms),
        candidate_network, simulation_end_time_s, dynamic_state_update_interval_ms)
    traffic_matrix_name = constellation + "_apac_americas_high_overlap_tm"
elif traffic_matrix_mode == "asia_americas_reciprocal":
    station_catalog = load_station_catalog(num_satellites=num_satellites)
    if set(station_catalog) != set(ground_station_node_ids):
        raise ValueError("Geographic catalog differs from the configured ground-station IDs")
    asia_ground_station_ids = [node for node, row in station_catalog.items() if row["region"] == "Asia"]
    americas_ground_station_ids = [node for node, row in station_catalog.items() if row["region"] == "Americas"]
    traffic_pairs = generate_cross_region_pairing(
        asia_ground_station_ids, americas_ground_station_ids, traffic_matrix_seed, num_flows)
    traffic_pair_details = describe_traffic_pairs(traffic_pairs, station_catalog)
    traffic_matrix_name = constellation + "_asia_americas_reciprocal_tm"
else:
    raise ValueError("Unknown traffic_matrix_mode")

# Select on the original catalog first, preserving the baseline city pairing.
# Only then remove unused stations and renumber the simulator endpoints.
if not station_catalog:
    station_catalog = load_station_catalog(num_satellites=num_satellites)
traffic_pairs, station_catalog = compact_ground_stations(traffic_pairs, station_catalog, num_satellites)
num_ground_stations = len(station_catalog)
ground_station_node_ids = list(station_catalog)
asia_ground_station_ids = [node for node, row in station_catalog.items() if row["region"] in ("Asia", "Oceania")]
americas_ground_station_ids = [node for node, row in station_catalog.items() if row["region"] == "Americas"]
traffic_pair_details = describe_traffic_pairs(traffic_pairs, station_catalog)
# Separate reduced topology data from all historical top-100-city routing.
import hashlib
_city_key = ",".join(str(row["original_local_id"]) for row in station_catalog.values())
_city_hash = hashlib.sha256(_city_key.encode()).hexdigest()[:12]
full_satellite_network_isls = f"{constellation}_selected_{num_ground_stations}cities_{_city_hash}_algorithm_free_one_only_over_isls"
traffic_matrix_name += "_selected_" + _city_hash

full_satellite_network_isls_sat_many = "reduced_starlink_550_algorithm_free_gs_one_sat_many_only_over_isls"
chosen_pairs = [
    (# One run whose schedule contains all selected directed flows; plots cover every flow.
     traffic_matrix_name, traffic_pairs[0][0], traffic_pairs[0][1], "TcpHarpCubicV6", full_satellite_network_isls),
    #("kuiper_630_isls_sat_many", 1156, 1157, "TcpCubic", full_satellite_network_isls_sat_many),
]

def get_tcp_run_list(resolve_prepared=True):
    run_list = []
    for p in chosen_pairs:
        run_list += [
            {
                "name": (  # 加上 "name": 以及括號
                    p[0] + "_" + str(num_flows) + "flows_" + str(simulation_end_time_s) + "s_" + str(p[1]) + "_to_" + str(p[2])+ "_with_" + p[3]
                    + "_isl_" + str(isl_data_rate_megabit_per_s) + "Mbps"
                    + "_gsl_" + str(gsl_data_rate_megabit_per_s) + "Mbps"
                ),
                "isl_data_rate_megabit_per_s": isl_data_rate_megabit_per_s,
                "gsl_data_rate_megabit_per_s": gsl_data_rate_megabit_per_s,
                "isl_queue_size_pkt": isl_queue_size_pkt,
                "gsl_queue_size_pkt": gsl_queue_size_pkt,
                "satellite_network": p[4],
                "dynamic_state": dynamic_state,
                "dynamic_state_update_interval_ns": dynamic_state_update_interval_ns,
                "simulation_end_time_ns": simulation_end_time_ns,
                "enable_isl_utilization_tracking": enable_isl_utilization_tracking,
                "isl_utilization_tracking_interval_ns": isl_utilization_tracking_interval_ns,
                "from_id": p[1],
                "to_id": p[2],
                "tcp_socket_type": p[3],
                "enable_harp_packet_marking": enable_harp_packet_marking,
                "harp_mark_duration_ns": harp_mark_duration_ns,
                "harp_echo_duration_ns": harp_echo_duration_ns,
                "enable_link_queue_sampling": enable_link_queue_sampling,
                "link_queue_sampling_interval_ns": link_queue_sampling_interval_ns,
                "enable_link_queue_event_logging": enable_link_queue_event_logging,
                "enable_link_drop_logging": enable_link_drop_logging,
                "enable_gsl_random_loss": enable_gsl_random_loss,
            },
        ]

    if resolve_prepared:
        from run_selection import experiment_fingerprint, selected_run, validate_run_inputs
        for run in run_list:
            fingerprint = experiment_fingerprint(run, traffic_pairs, flow_size_byte,
                                                 flow_start_time_ns, traffic_matrix_seed)
            name = selected_run(run["name"], fingerprint, version=run_version)
            if run_mode == "existing" or run_version is not None:
                validate_run_inputs(name, run, traffic_pairs, flow_size_byte, flow_start_time_ns)
            run["name"] = name
    return run_list


if __name__ == "__main__":
    print("Traffic mode:", traffic_matrix_mode)
    print("Number of directed flows =", len(traffic_pairs))
    if traffic_pair_details:
        print("Asia stations:", len(asia_ground_station_ids),
              "; Americas stations:", len(americas_ground_station_ids))
        for row in traffic_pair_details:
            print(f"F{row['flow_id']}: {row['source_city']} ({row['source_id']}, "
                  f"{row['source_country_or_area']}, {row['source_region']}) -> "
                  f"{row['target_city']} ({row['target_id']}, "
                  f"{row['target_country_or_area']}, {row['target_region']})")
    else:
        for flow_id, (src, dst) in enumerate(traffic_pairs):
            print(f"F{flow_id}: {src} -> {dst}")
    print("Run base name:", get_tcp_run_list(resolve_prepared=False)[0]["name"])
    print("Preview only; no run is reserved and no simulation is started.")
