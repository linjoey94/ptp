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

import exputil
import networkload
import csv
from run_selection import experiment_fingerprint, reserve_run, select_prepared_runs
from experiment_manifest import create_run_manifest

try:
    from .run_list import *
except (ImportError, SystemError):
    from run_list import *

local_shell = exputil.LocalShell()

if run_mode == "existing":
    raise SystemExit('run_mode="existing": step 2 does not create or overwrite inputs. '
                     'Use step 3 for an unstarted run, or step 4/5 for completed results.')

print("Number of flows =", len(traffic_pairs))
print("Traffic mode:", traffic_matrix_mode)
if traffic_pair_details:
    print("Available ground stations: Asia =", len(asia_ground_station_ids),
          "; Americas =", len(americas_ground_station_ids))
for flow_id, pair in enumerate(traffic_pairs[:10]):
    print(flow_id, pair)

# Keep results from other experiment configurations.

prepared_runs = {}

# TCP runs
for run in get_tcp_run_list(resolve_prepared=False):

    base_name = run["name"]
    fingerprint = experiment_fingerprint(run, traffic_pairs, flow_size_byte,
                                         flow_start_time_ns, traffic_matrix_seed)
    run["name"] = reserve_run(base_name, version=run_version)
    print("Preparing new run:", run["name"])

    # Prepare run directory
    run_dir = "temp/runs/" + run["name"]
    local_shell.make_full_dir(run_dir)

    # config_ns3.properties
    local_shell.copy_file("templates/template_tcp_a_b_config_ns3.properties", run_dir + "/config_ns3.properties")
    local_shell.sed_replace_in_file_plain(run_dir + "/config_ns3.properties",
                                          "[SATELLITE-NETWORK]", str(run["satellite_network"]))
    local_shell.sed_replace_in_file_plain(run_dir + "/config_ns3.properties",
                                          "[DYNAMIC-STATE]", str(run["dynamic_state"]))
    local_shell.sed_replace_in_file_plain(run_dir + "/config_ns3.properties",
                                          "[DYNAMIC-STATE-UPDATE-INTERVAL-NS]", str(run["dynamic_state_update_interval_ns"]))
    local_shell.sed_replace_in_file_plain(run_dir + "/config_ns3.properties",
                                          "[SIMULATION-END-TIME-NS]", str(run["simulation_end_time_ns"]))
    local_shell.sed_replace_in_file_plain(run_dir + "/config_ns3.properties",
                                          "[ISL-DATA-RATE-MEGABIT-PER-S]", str(run["isl_data_rate_megabit_per_s"]))
    local_shell.sed_replace_in_file_plain(run_dir + "/config_ns3.properties",
                                          "[GSL-DATA-RATE-MEGABIT-PER-S]", str(run["gsl_data_rate_megabit_per_s"]))
    local_shell.sed_replace_in_file_plain(run_dir + "/config_ns3.properties",
                                          "[ISL-MAX-QUEUE-SIZE-PKTS]", str(run["isl_queue_size_pkt"]))
    local_shell.sed_replace_in_file_plain(run_dir + "/config_ns3.properties",
                                          "[GSL-MAX-QUEUE-SIZE-PKTS]", str(run["gsl_queue_size_pkt"]))
    local_shell.sed_replace_in_file_plain(run_dir + "/config_ns3.properties",
                                          "[ENABLE-ISL-UTILIZATION-TRACKING]", "true" if run["enable_isl_utilization_tracking"] else "false")
    if run["enable_isl_utilization_tracking"]:
        local_shell.sed_replace_in_file_plain(
            run_dir + "/config_ns3.properties",
            "[ISL-UTILIZATION-TRACKING-INTERVAL-NS-COMPLETE]",
            "isl_utilization_tracking_interval_ns=" + str(run["isl_utilization_tracking_interval_ns"])
        )
    else:
        local_shell.sed_replace_in_file_plain(run_dir + "/config_ns3.properties",
                                              "[ISL-UTILIZATION-TRACKING-INTERVAL-NS-COMPLETE]", "")
    local_shell.sed_replace_in_file_plain(run_dir + "/config_ns3.properties",
                                          "[TCP-SOCKET-TYPE]", str(run["tcp_socket_type"]))

    local_shell.sed_replace_in_file_plain(
        run_dir + "/config_ns3.properties", "[TCP-FLOW-LOGGING-IDS]",
        "set(" + ",".join(map(str, range(len(traffic_pairs)))) + ")"
    )

    # Keep per-run marking/logging settings in the config and input fingerprint.
    for placeholder, key in {
        "[ENABLE-HARP-MARKING]": "enable_harp_packet_marking",
        "[HARP-MARK-DURATION-NS]": "harp_mark_duration_ns",
        "[HARP-ECHO-DURATION-NS]": "harp_echo_duration_ns",
        "[ENABLE-GSL-RANDOM-LOSS]": "enable_gsl_random_loss",
        "[ENABLE-LINK-DROP-LOGGING]": "enable_link_drop_logging",
        "[ENABLE-LINK-QUEUE-EVENT-LOGGING]": "enable_link_queue_event_logging",
        "[ENABLE-LINK-QUEUE-SAMPLING]": "enable_link_queue_sampling",
    }.items():
        value = run[key]
        rendered = ("true" if value else "false") if isinstance(value, bool) else str(value)
        local_shell.sed_replace_in_file_plain(run_dir + "/config_ns3.properties", placeholder, rendered)

    # Sample queues for all selected directed flows.
    local_shell.sed_replace_in_file_plain(
        run_dir + "/config_ns3.properties", "[LINK-QUEUE-SAMPLING-INTERVAL-NS]",
        str(link_queue_sampling_interval_ns)
    )
    networkload.write_schedule(
        run_dir + "/schedule.csv",
        len(traffic_pairs),
        traffic_pairs,
        [flow_size_byte] * len(traffic_pairs),
        [flow_start_time_ns] * len(traffic_pairs),
    )
    with open(run_dir + "/schedule.csv", newline="") as schedule_file:
        schedule_rows = list(csv.reader(schedule_file))
    written_pairs = [(int(row[1]), int(row[2])) for row in schedule_rows]
    if written_pairs != traffic_pairs:
        raise ValueError("Written traffic schedule does not match traffic_pairs")
    if [int(row[0]) for row in schedule_rows] != list(range(len(traffic_pairs))):
        raise ValueError("Schedule flow IDs must be consecutive starting from zero")
    print("Verified schedule:", len(schedule_rows), "flows in", run_dir)
    if traffic_pair_details:
        with open(run_dir + "/traffic_pairs.csv", "x", newline="") as target:
            writer = csv.DictWriter(target, fieldnames=list(traffic_pair_details[0]))
            writer.writeheader()
            writer.writerows(traffic_pair_details)
        print("Geographic flow list:", run_dir + "/traffic_pairs.csv")
    create_run_manifest(run_dir, {
        "run": run, "run_mode": run_mode, "run_version": run_version,
        "num_flows": num_flows, "traffic_matrix_seed": traffic_matrix_seed,
        "flow_size_byte": flow_size_byte, "flow_start_time_ns": flow_start_time_ns,
        "traffic_pairs": traffic_pairs, "num_satellites": num_satellites,
        "traffic_matrix_mode": traffic_matrix_mode,
        "traffic_pair_details": traffic_pair_details,
        "region_classification_source": REGION_SOURCE if traffic_pair_details else None,
        "asia_ground_station_ids": asia_ground_station_ids,
        "americas_ground_station_ids": americas_ground_station_ids,
        "num_ground_stations": num_ground_stations,
        "link_queue_sampling_interval_ns": link_queue_sampling_interval_ns,
    })
    prepared_runs[base_name] = {"name": run["name"], "fingerprint": fingerprint}


# Print finish
select_prepared_runs(prepared_runs)
print("Success: generated ns-3 runs")
