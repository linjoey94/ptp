import csv
import json
from pathlib import Path
import exputil
from analysis_summary import PDF_NAMES, CSV_NAMES
from analysis_outputs import selected_analysis
from run_execution import validate_completed_run
from tcp_event_analysis import validate_event_outputs

try:
    from .run_list import *
except (ImportError, SystemError):
    from run_list import *

local_shell = exputil.LocalShell()

def assert_true(val):
    if not val:
        raise ValueError("Failed verification")

network_folders = list(set([p[4] for p in chosen_pairs]))

# 1. 驗證生成的衛星網路狀態 (靜態檔案與動態路由)
for network_name in network_folders:
    gen_data_subdir = "temp/gen_data/" + network_name
    
    assert_true(local_shell.file_exists(gen_data_subdir + "/description.txt"))
    assert_true(local_shell.file_exists(gen_data_subdir + "/ground_stations.txt"))
    assert_true(local_shell.file_exists(gen_data_subdir + "/gsl_interfaces_info.txt"))
    assert_true(local_shell.file_exists(gen_data_subdir + "/isls.txt"))
    assert_true(local_shell.file_exists(gen_data_subdir + "/tles.txt"))
    with open(gen_data_subdir + "/ground_stations.txt", "r") as f_in:
        assert_true(sum(1 for line in f_in if line.strip()) == num_ground_stations)

    dynamic_state_dir = gen_data_subdir + "/" + dynamic_state
    for i in range(0, simulation_end_time_ns, dynamic_state_update_interval_ns):
        assert_true(local_shell.file_exists(dynamic_state_dir + "/fstate_" + str(i) + ".txt"))
        assert_true(local_shell.file_exists(dynamic_state_dir + "/gsl_if_bandwidth_" + str(i) + ".txt"))

# 2. 驗證模擬結果 
for run in get_tcp_run_list():
    run_name = run["name"]
    data_dir, pdf_dir = selected_analysis(run_name)
    validate_completed_run(Path("temp/runs") / run_name)

    with open("temp/runs/" + run_name + "/schedule.csv", "r") as f_in:
        assert_true(sum(1 for line in f_in if line.strip()) == len(traffic_pairs))

    assert_true(local_shell.read_file(
        "temp/runs/" + run_name + "/logs_ns3/finished.txt"
    ).strip() == "Yes")

    logs = Path("temp/runs") / run_name / "logs_ns3"
    with (logs.parent / "schedule.csv").open() as source:
        schedule = list(csv.reader(source))
    assert_true([(int(row[1]), int(row[2])) for row in schedule] == traffic_pairs)
    assert_true([int(row[0]) for row in schedule] == list(range(len(traffic_pairs))))
    with (logs / "tcp_flows.csv").open() as source:
        results = list(csv.reader(source))
    assert_true(len(results) == len(traffic_pairs))
    assert_true({int(row[0]) for row in results} == set(range(len(traffic_pairs))))
    for row in results:
        flow_id = int(row[0])
        assert_true((int(row[1]), int(row[2])) == traffic_pairs[flow_id])
        assert_true(int(row[7]) > 0)
        for metric in ("cwnd", "rtt", "progress"):
            with (logs / f"tcp_flow_{flow_id}_{metric}.csv").open() as source:
                samples = list(csv.reader(source))
            assert_true(len(samples) > 1)
            if metric == "rtt":
                assert_true(any(int(sample[2]) > 0 for sample in samples))
        for metric in ("cwnd", "rtt", "progress", "rate_in_intervals"):
            assert_true(local_shell.file_exists(
                f"{data_dir}/tcp_flow_{flow_id}_{metric}.csv"))
        for metric in ("cwnd", "rtt", "progress", "rate"):
            assert_true(local_shell.file_exists(
                f"{pdf_dir}/plot_tcp_flow_time_vs_{metric}_{flow_id}.pdf"))
    for flow_id in range(len(traffic_pairs)):
        assert_true(local_shell.file_exists(
            f"{pdf_dir}/plot_three_in_one_{flow_id}.pdf"))
        assert_true(local_shell.file_exists(
            f"{data_dir}/tcp_flow_{flow_id}_handovers.csv"))
    config = dict(line.split("=", 1) for line in (logs.parent / "config_ns3.properties").read_text().splitlines()
                  if "=" in line and not line.lstrip().startswith("#"))
    path_status_file = data_dir / "path_queue_status.json"
    path_status = json.loads(path_status_file.read_text()) if path_status_file.is_file() else {"available": False}
    if config.get("enable_link_queue_sampling", "false") == "true":
        assert_true(path_status["available"])
    if path_status["available"]:
        assert_true(path_status["duration_ns"] == simulation_end_time_ns)
        expected_samples = (simulation_end_time_ns - 1) // path_status["interval_ns"] + 2
        assert_true(path_status["samples_per_flow"] == expected_samples)
        assert_true(path_status["flow_count"] == len(traffic_pairs))
        assert_true((data_dir / "flow_path_queue_segments.csv").is_file())
        for flow_id in range(len(traffic_pairs)):
            count, previous_time = 0, -1
            with (data_dir / f"tcp_flow_{flow_id}_path_queue.csv").open() as source:
                for row in csv.DictReader(source):
                    time = float(row["time_s"])
                    assert_true(time > previous_time)
                    for direction in ("forward", "reverse"):
                        if row[direction + "_available"] == "True":
                            peak, total = float(row[direction + "_max_packets"]), float(row[direction + "_sum_packets"])
                            assert_true(0 <= peak <= total)
                            assert_true(peak <= max(isl_queue_size_pkt, gsl_queue_size_pkt))
                    previous_time = time
                    count += 1
            assert_true(count == expected_samples and previous_time == simulation_end_time_s)
    else:
        print("Path Queue unavailable for legacy run:", run_name)
    for filename in ("flow_summary.csv", "handover_events.csv", "isl_unused_per_link.csv",
                     "isl_unused_per_second.csv", "isl_unused_summary.json"):
        assert_true((data_dir / filename).is_file())
    for filename in CSV_NAMES + ("analysis_summary.json",):
        assert_true((data_dir / filename).is_file())
    for filename in PDF_NAMES:
        assert_true((pdf_dir / filename).is_file())
    with (data_dir / "flow_analysis.csv").open() as source:
        analysis_rows = list(csv.DictReader(source))
    assert_true(len(analysis_rows) == len(traffic_pairs))
    assert_true({int(row["flow_id"]) for row in analysis_rows} == set(range(len(traffic_pairs))))
    assert_true(all(float(row["rtt_p95_ms"]) >= float(row["rtt_median_ms"]) for row in analysis_rows))
    with (data_dir / "total_goodput_per_second.csv").open() as source:
        total_rows = list(csv.DictReader(source))
    assert_true(sum(int(row["acked_bytes"]) for row in total_rows) == sum(int(row[7]) for row in results))
    validate_event_outputs(logs.parent, data_dir)
    analysis_manifest = json.loads((data_dir / "analysis_manifest.json").read_text())
    from experiment_manifest import input_hashes
    assert_true(analysis_manifest["input_sha256"] == input_hashes(logs.parent))
    bandwidth = json.loads((data_dir / "isl_unused_summary.json").read_text())
    assert_true(bandwidth["duration_s"] == simulation_end_time_s)
    assert_true(0 <= bandwidth["mean_utilization"] <= 1)
    assert_true(local_shell.file_exists(f"{pdf_dir}/plot_isl_unused_bandwidth.pdf"))

    # --- 新增：確認 Queue 的 CSV 檔案存在 ---
    assert_true(local_shell.file_exists("temp/runs/" + run_name + "/logs_ns3/queue_size.csv"))

    # --- 新增：確認 Queue 的 PDF 檔案存在 ---
    assert_true(local_shell.file_exists(str(pdf_dir / "plot_queue_size.pdf")))
    assert_true(local_shell.file_exists(str(pdf_dir / "plot_three_in_one.pdf")))
print("Verification completed")
