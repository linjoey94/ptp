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
import os
import sys
import csv
import json
import shutil
import subprocess
from pathlib import Path
from analyze_unused_bandwidth import analyze
from analysis_summary import generate_summary
from path_queue_analysis import generate_path_queues
from tcp_event_analysis import generate_event_analysis, annotate_tcp_events
from experiment_manifest import record_analysis
from run_execution import validate_completed_run
from analysis_outputs import reserve_analysis_outputs, select_analysis
from functools import lru_cache
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt

try:
    from .run_list import *
except (ImportError, SystemError):
    from run_list import *

# ==========================================
# [原有的] 繪製全網總 Queue 的函式
# ==========================================
@lru_cache(maxsize=1)
def _queue_plot_summary(csv_file, modified_ns, file_size):
    """Bound memory while retaining each 10-ms bin's extrema and final sample."""
    bins = {}
    for chunk in pd.read_csv(csv_file, chunksize=200_000,
                             dtype={"Time": "float64", "QueueSize": "int64"}):
        if chunk.empty:
            continue
        chunk["bin"] = np.floor(chunk["Time"] * 100).astype("int64")
        grouped = chunk.groupby("bin", sort=False)["QueueSize"].agg(["min", "max", "last"])
        for index, low, high, last in grouped.itertuples(name=None):
            previous = bins.get(index)
            bins[index] = (min(previous[0], low), max(previous[1], high), last) if previous else (low, high, last)
    return pd.DataFrame([(index / 100, *values) for index, values in sorted(bins.items())],
                        columns=["Time", "MinQueue", "MaxQueue", "LastQueue"])


def load_queue_plot_summary(csv_file):
    path = Path(csv_file).resolve()
    status = path.stat()
    return _queue_plot_summary(str(path), status.st_mtime_ns, status.st_size)


def draw_queue_summary(ax, summary):
    if summary.empty:
        return
    ax.fill_between(summary["Time"], summary["MinQueue"], summary["MaxQueue"],
                    step="post", color="red", alpha=0.25,
                    label="Network Queue min–max per 10 ms")
    ax.step(summary["Time"], summary["LastQueue"], where="post", color="red",
            linewidth=0.6, label="Network Queue last sample per 10 ms")


def plot_global_queue_size(csv_file, output_pdf):
    if not os.path.exists(csv_file):
        print("提示：找不到 Global Queue CSV 檔案 (" + csv_file + ")，跳過繪圖。")
        return

    df = load_queue_plot_summary(csv_file)
    if df.empty:
        return

    plt.figure(figsize=(10, 6))
    draw_queue_summary(plt.gca(), df)
    
    plt.title('Total Device TxQueue Occupancy Across the Network', fontsize=14)
    plt.xlabel('Time (seconds)', fontsize=12)
    plt.ylabel('Total Queued Packets (All Device TxQueues)', fontsize=12)
    plt.grid(True, linestyle='--', alpha=0.7)
    plt.ylim(bottom=0)
    plt.legend(loc='upper right')
    
    plt.savefig(output_pdf, format='pdf', bbox_inches='tight')
    plt.close()
    print("成功產生全網 Queue 變化圖: " + output_pdf)


# ==========================================
# 從動態路由檔找出兩端地面站的衛星換手事件
# ==========================================
def find_handover_events(dynamic_state_dir, from_node, to_node):
    route_pairs = {
        (from_node, to_node): "Source",
        (to_node, from_node): "Destination",
    }
    current_satellite = {}
    events = []

    if not os.path.isdir(dynamic_state_dir):
        print("提示：找不到動態路由資料夾 (" + dynamic_state_dir + ")，不標示換手時間。")
        return events

    state_files = []
    for filename in os.listdir(dynamic_state_dir):
        if filename.startswith("fstate_") and filename.endswith(".txt"):
            timestamp_text = filename[len("fstate_"):-len(".txt")]
            if timestamp_text.isdigit():
                state_files.append((int(timestamp_text), filename))

    for timestamp_ns, filename in sorted(state_files):
        filepath = os.path.join(dynamic_state_dir, filename)
        with open(filepath, "r") as f_in:
            for line in f_in:
                fields = line.strip().split(",")
                if len(fields) < 3:
                    continue

                try:
                    source = int(fields[0])
                    target = int(fields[1])
                    next_hop = int(fields[2])
                except ValueError:
                    continue

                route_pair = (source, target)
                if route_pair not in route_pairs:
                    continue

                previous_satellite = current_satellite.get(route_pair)
                if previous_satellite is not None and previous_satellite != next_hop:
                    events.append({
                        "time_s": timestamp_ns / 1e9,
                        "endpoint": route_pairs[route_pair],
                        "old_satellite": previous_satellite,
                        "new_satellite": next_hop,
                    })
                current_satellite[route_pair] = next_hop

    return events


# ==========================================
# 繪製三合一綜合圖表 (CWND與Queue合併)
# ==========================================
def plot_three_in_one_metrics(data_dir, logs_dir, pdf_dir, handover_events, flow_id, source_node, target_node):
    # 建立 3x1 的子圖，共享 X 軸
    fig, axs = plt.subplots(3, 1, figsize=(10, 12), sharex=True)
    
    # ------------------------------------------
    # 1. 第一張圖：共用數值軸，圖例分別標示 Queue packets 與 CWND segments。
    # ------------------------------------------
    axs[0].set_title(f'Flow {flow_id}: {source_node} → {target_node}\nCWND and Shared Device Queues on the Forward Route', fontsize=14)
    axs[0].set_ylabel('Count (Queue packets / CWND segments)', fontsize=12)
    
    # Per-flow routes only. Never substitute the global queue total.
    status_path = Path(data_dir) / "path_queue_status.json"
    status = json.loads(status_path.read_text()) if status_path.is_file() else {"available": False}
    if status["available"]:
        queue_csv = Path(data_dir) / f"tcp_flow_{flow_id}_path_queue.csv"
        df_queue = pd.read_csv(queue_csv)
        sample_ms = status["interval_ns"] / 1e6
        axs[0].step(df_queue.time_s, df_queue.forward_max_packets, where="post",
                    color="red", linewidth=1,
                    label=f"Forward path max Queue ({sample_ms:g}-ms samples)")
    else:
        axs[0].text(.02, .05, "Route Queue unavailable: this run has no per-interface samples",
                    transform=axs[0].transAxes, fontsize=9, color="darkred")

    # 畫 CWND
    cwnd_csv = os.path.join(data_dir, f"tcp_flow_{flow_id}_cwnd.csv")
    if os.path.exists(cwnd_csv):
        # 加上 header=None，避免吃掉數據
        df_cwnd = pd.read_csv(cwnd_csv, header=None)
        
        # 格式：[flow_id, time_ns, cwnd_bytes]；此測試的 TCP segment 是 1380 bytes。
        mss_size = 1380
        axs[0].step(
            df_cwnd.iloc[:, 1] / 1e9,
            df_cwnd.iloc[:, 2] / mss_size,
            color='blue',
            linewidth=1.5,
            alpha=0.7,
            where='post',
            label=f'Flow {flow_id} CWND (Segments)',
        )

    # Both series determine the shared upper bound; retain their original values.
    axs[0].grid(True, linestyle='--', alpha=0.7)
    axs[0].set_ylim(bottom=0)

    # ------------------------------------------
    # 2. 第二張圖：RTT (單位：毫秒)
    # ------------------------------------------
    rtt_csv = os.path.join(data_dir, f"tcp_flow_{flow_id}_rtt.csv")
    if os.path.exists(rtt_csv):
        df_rtt = pd.read_csv(rtt_csv, header=None)
        # 格式：[flow_id, time_ns, rtt_ns]；與官方圖一致，以毫秒顯示 RTT。
        axs[1].plot(
            df_rtt.iloc[:, 1] / 1e9,
            df_rtt.iloc[:, 2] / 1e6,
            color='green',
            linewidth=1.5,
        )
        axs[1].set_ylabel('RTT (ms)', fontsize=12)
        axs[1].set_title('Round Trip Time (RTT)', fontsize=14)
        axs[1].grid(True, linestyle='--', alpha=0.7)
        axs[1].set_ylim(bottom=0)

    # ------------------------------------------
    # 3. 第三張圖：Rate / Bandwidth (單位：Mbps)
    # ------------------------------------------
    rate_csv = os.path.join(data_dir, f"tcp_flow_{flow_id}_rate_in_intervals.csv")
    if os.path.exists(rate_csv):
        df_rate = pd.read_csv(rate_csv, header=None)
        # 格式：[flow_id, time_ns, rate_mbps]；第三欄已經是 Mbps。
        axs[2].plot(
            df_rate.iloc[:, 1] / 1e9,
            df_rate.iloc[:, 2],
            color='orange',
            linewidth=1.5,
        )
        axs[2].set_ylabel('Goodput (Mbps)', fontsize=12)
        axs[2].set_title('ACK-based Application Goodput (1-second intervals)', fontsize=14)
        axs[2].grid(True, linestyle='--', alpha=0.7)
        axs[2].set_ylim(bottom=0)

    # 在所有子圖標出衛星換手時間；只用兩種樣式區分來源端與目的端。
    handover_styles = {
        "Source": {"color": "green", "linestyle": "--"},
        "Destination": {"color": "black", "linestyle": ":"},
    }
    labeled_endpoints = set()
    for event in handover_events:
        style = handover_styles[event["endpoint"]]
        endpoint = event["endpoint"]
        endpoint_times = [
            f'{item["time_s"]:.1f}'
            for item in handover_events
            if item["endpoint"] == endpoint
        ]
        label = None
        if endpoint not in labeled_endpoints:
            label = f'{endpoint} handover ({", ".join(endpoint_times)}s)'
            labeled_endpoints.add(endpoint)
        for index, ax in enumerate(axs):
            ax.axvline(
                x=event["time_s"],
                color=style["color"],
                linestyle=style["linestyle"],
                linewidth=1.2,
                alpha=0.9,
                label=label if index == 0 else None,
            )

    annotate_tcp_events(axs, logs_dir, flow_id)

    axs[0].legend(loc='upper right', fontsize=8)

    # ------------------------------------------
    # 共用設定與存檔
    # ------------------------------------------
    axs[2].set_xlabel('Time (seconds)', fontsize=12)
    plt.tight_layout()
    
    output_pdf = os.path.join(pdf_dir, f"plot_three_in_one_{flow_id}.pdf")
    plt.savefig(output_pdf, format='pdf', bbox_inches='tight')
    plt.close()
    print("成功產生三合一綜合圖表: " + output_pdf)

# ==========================================
# 主程式開始
# ==========================================
local_shell = exputil.LocalShell()

# Refuse incomplete/failed simulation results before creating analysis outputs.
for pending_run in get_tcp_run_list():
    validate_completed_run(Path("temp/runs") / pending_run["name"])

local_shell.make_full_dir("temp/pdf")
local_shell.make_full_dir("temp/data")

for run in get_tcp_run_list():
    run_name = run["name"]
    data_output, pdf_output = reserve_analysis_outputs(run_name)
    print("Analysis data:", data_output)
    print("Analysis plots:", pdf_output)
    
    # 定義絕對/相對路徑
    base_logs_dir = "temp/runs/" + run_name + "/logs_ns3"
    base_data_dir = str(data_output)
    base_pdf_dir = str(pdf_output)
    run_path = Path("temp/runs") / run_name
    record_analysis(run_path, data_output)
    generate_path_queues(run_path, base_data_dir)
    generate_event_analysis(run_path, data_output, pdf_output)

    tools_dir = Path(__file__).resolve().parents[2] / "ns3-sat-sim/simulator/contrib/basic-sim/tools/plotting"
    # Absolute paths keep analysis output versions and spaces in paths unambiguous.
    for flow_id in range(len(traffic_pairs)):
        tool = tools_dir / "plot_tcp_flow/plot_tcp_flow.py"
        subprocess.run([sys.executable, str(tool), str(Path(base_logs_dir).resolve()),
                        str(data_output.resolve()), str(pdf_output.resolve()), str(flow_id), "1000000000"],
                       cwd=tool.parent, check=True)

    # Application goodput uses acknowledged bytes over the full experiment.
    with open(base_logs_dir + "/tcp_flows.csv", newline="") as source:
        results = list(csv.reader(source))
    with open(base_data_dir + "/flow_summary.csv", "w", newline="") as target:
        writer = csv.writer(target)
        writer.writerow(("flow_id", "source", "target", "acked_bytes", "goodput_mbps"))
        for row in results:
            writer.writerow((row[0], row[1], row[2], row[7],
                             int(row[7]) * 8e3 / run["simulation_end_time_ns"]))
    run_path = Path("temp/runs") / run_name
    unused_output = data_output / "unused_bandwidth"
    analyze(run_path, output_dir=unused_output)
    for filename in ("per_link.csv", "per_second.csv", "summary.json"):
        shutil.copyfile(unused_output / filename,
                        Path(base_data_dir) / ("isl_unused_" + filename))
    shutil.copyfile(unused_output / "unused_bandwidth.pdf",
                    Path(base_pdf_dir) / "plot_isl_unused_bandwidth.pdf")

    # 2. 畫出全網總 Queue 的獨立變化圖 (各別產出 queue_size 的 pdf)
    global_csv_path = base_logs_dir + "/queue_size.csv"
    global_pdf_path = base_pdf_dir + "/plot_queue_size.pdf"
    plot_global_queue_size(global_csv_path, global_pdf_path)
    load_queue_plot_summary(global_csv_path).to_csv(
        Path(base_data_dir) / "queue_plot_summary_10ms.csv", index=False)

    # 3. 將 CSV 讀出來，並在三合一 PDF 上標記兩端地面站的衛星換手時間
    dynamic_state_dir = "temp/gen_data/" + run["satellite_network"] + "/" + run["dynamic_state"]
    handovers_by_flow = {}
    handover_columns = ["flow_id", "source_node", "target_node", "time_s",
                        "endpoint", "old_satellite", "new_satellite"]
    with open(base_data_dir + "/handover_events.csv", "w", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=handover_columns)
        writer.writeheader()
        for flow_id, (source_node, target_node) in enumerate(traffic_pairs):
            events = find_handover_events(dynamic_state_dir, source_node, target_node)
            handovers_by_flow[flow_id] = events
            with open(f"{base_data_dir}/tcp_flow_{flow_id}_handovers.csv", "w", newline="") as flow_output:
                flow_writer = csv.DictWriter(flow_output, fieldnames=handover_columns)
                flow_writer.writeheader()
                if not events:
                    print(f"Flow {flow_id} ({source_node} -> {target_node}): 無兩端換手事件")
                for event in events:
                    record = dict(flow_id=flow_id, source_node=source_node,
                                  target_node=target_node, **event)
                    writer.writerow(record)
                    flow_writer.writerow(record)
                    print(
                        f'Flow {flow_id} ({source_node} -> {target_node}): '
                        f'{event["endpoint"]} 換手 {event["time_s"]:.1f}s, '
                        f'{event["old_satellite"]} -> {event["new_satellite"]}'
                    )
    for flow_id, (source_node, target_node) in enumerate(traffic_pairs):
        plot_three_in_one_metrics(base_data_dir, base_logs_dir, base_pdf_dir,
                                 handovers_by_flow[flow_id], flow_id, source_node, target_node)
    # Preserve the existing flow-0 filename for compatibility.
    shutil.copyfile(Path(base_pdf_dir) / "plot_three_in_one_0.pdf",
                    Path(base_pdf_dir) / "plot_three_in_one.pdf")

    # Aggregate statistics use existing traces only; no simulation is started.
    generate_summary(run_path, base_data_dir, base_pdf_dir, dynamic_state_dir, num_satellites)

    # 4. 動態抓出連線過的衛星，畫出各自的 Queue 圖
    link_csv_path = base_logs_dir + "/link_queue_pkt.csv"
    from_node = run["from_id"]
    
    if local_shell.file_exists(link_csv_path):
        df = pd.read_csv(link_csv_path, names=['from_node', 'to_node', 'start_ns', 'end_ns', 'pkt_size'])
        df_source = df[df['from_node'] == from_node]
        connected_satellites = df_source['to_node'].unique()
        
        print("Run [" + run_name + "]: 節點 " + str(from_node) + " 曾經連線過這些節點 -> " + str(connected_satellites))
        
        for to_node in connected_satellites:
            to_node_int = int(to_node)
            tool = tools_dir / "plot_link_queue/plot_link_queue.py"
            subprocess.run([sys.executable, str(tool), str(Path(base_logs_dir).resolve()),
                            str(data_output.resolve()), str(pdf_output.resolve()), str(from_node), str(to_node_int)],
                           cwd=tool.parent, check=True)


    # Publish only after every analysis output was produced successfully.
    select_analysis(run_name, data_output, pdf_output)
