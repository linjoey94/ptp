"""Summary plots for step 4. This module never starts ns-3.

Goodput is acknowledged application bytes, including startup in run averages.
RTT quantiles are sample weighted, not time weighted. Handover windows are
observational comparisons, not evidence of causation; windows are +/-5 seconds.
"""

import csv
import json
from pathlib import Path

import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
from tcp_event_analysis import PDF_NAMES as EVENT_PDFS, CSV_NAMES as EVENT_CSVS, read_tcp_events


PDF_NAMES = ("plot_flow_goodput_comparison.pdf", "plot_flow_rtt_comparison.pdf",
             "plot_total_goodput.pdf", "plot_top10_isl_utilization.pdf",
             "plot_handover_comparison.pdf") + EVENT_PDFS
CSV_NAMES = ("flow_analysis.csv", "total_goodput_per_second.csv",
             "top10_isl_utilization.csv", "handover_comparison.csv") + EVENT_CSVS


def route_categories(routes_dir, pairs, duration_ns, satellite_count):
    """Classify actual forward paths over time, retaining delta-state updates."""
    targets = {dst for src, dst in pairs}
    files = sorted((int(p.stem.split("_")[1]), p)
                   for p in Path(routes_dir).glob("fstate_*.txt"))
    files = [(t, p) for t, p in files if t < duration_ns]
    if not files or files[0][0] != 0:
        raise ValueError("Routing state must start at time zero")
    state = {}
    counts = [dict(direct=0, isl=0, unavailable=0) for _ in pairs]
    for index, (time_ns, path) in enumerate(files):
        with path.open() as source:
            for line in source:
                fields = line.split(",")
                src, dst = int(fields[0]), int(fields[1])
                if dst in targets:
                    state[src, dst] = int(fields[2])
        end_ns = files[index + 1][0] if index + 1 < len(files) else duration_ns
        width = end_ns - time_ns
        for pair_index, (src, dst) in enumerate(pairs):
            node, visited, satellite_hops = src, set(), 0
            while node != dst and node not in visited and node >= 0:
                visited.add(node)
                next_node = state.get((node, dst), -1)
                if 0 <= node < satellite_count and 0 <= next_node < satellite_count:
                    satellite_hops += 1
                node = next_node
            kind = "unavailable" if node != dst else "isl" if satellite_hops else "direct"
            counts[pair_index][kind] += width
    output = []
    for count in counts:
        category = ("same_satellite" if count["direct"] == duration_ns else
                    "via_isl" if count["isl"] == duration_ns else "mixed_or_unavailable")
        output.append((category, count["direct"] / duration_ns,
                       count["isl"] / duration_ns, count["unavailable"] / duration_ns))
    return output


def progress_at(times, values, time_ns):
    index = np.searchsorted(times, time_ns, side="right") - 1
    return float(values[index]) if index >= 0 else 0.


def window_stats(times, values, rtt_times, rtt_ms, start_ns, end_ns):
    goodput = (progress_at(times, values, end_ns) - progress_at(times, values, start_ns)) * 8e3 / (end_ns - start_ns)
    samples = rtt_ms[(rtt_times >= start_ns) & (rtt_times < end_ns)]
    return goodput, float(np.median(samples)) if len(samples) else np.nan


def generate_summary(run_dir, data_dir, pdf_dir, routes_dir, satellite_count):
    run_dir, data_dir, pdf_dir = map(Path, (run_dir, data_dir, pdf_dir))
    data_dir.mkdir(parents=True, exist_ok=True)
    pdf_dir.mkdir(parents=True, exist_ok=True)
    config = dict(line.split("=", 1) for line in
                  (run_dir / "config_ns3.properties").read_text().splitlines()
                  if "=" in line and not line.lstrip().startswith("#"))
    duration_ns = int(config["simulation_end_time_ns"])
    duration_s = duration_ns / 1e9
    with (run_dir / "schedule.csv").open() as source:
        schedule = list(csv.reader(source))
    pairs = [(int(row[1]), int(row[2])) for row in schedule]
    categories = route_categories(routes_dir, pairs, duration_ns, satellite_count)
    network = Path(routes_dir).parent
    with (network / "ground_stations.txt").open() as source:
        cities = {int(row[0]) + satellite_count: row[1] for row in csv.reader(source)}
    events = pd.read_csv(data_dir / "handover_events.csv")
    flow_rows, event_rows = [], []
    total_bytes = np.zeros(int(np.ceil(duration_s)))
    edges_ns = np.minimum(np.arange(len(total_bytes) + 1, dtype=np.int64) * 10**9, duration_ns)
    logs = run_dir / "logs_ns3"
    with (logs / "tcp_flows.csv").open() as source:
        acked = {int(row[0]): int(row[7]) for row in csv.reader(source)}
    for row, category in zip(schedule, categories):
        flow_id, src, dst = map(int, row[:3])
        progress = pd.read_csv(logs / f"tcp_flow_{flow_id}_progress.csv", header=None).to_numpy(dtype=np.int64)
        times, values = progress[:, 1], progress[:, 2]
        if np.any(np.diff(times) < 0) or np.any(np.diff(values) < 0):
            raise ValueError(f"Non-monotonic progress for flow {flow_id}")
        if times[-1] != duration_ns or values[-1] != acked[flow_id]:
            raise ValueError(f"Progress/result mismatch for flow {flow_id}")
        # Attribute each acknowledged-byte increment to its actual one-second bin.
        increments = np.diff(values, prepend=0)
        bins = np.minimum(times // 10**9, len(total_bytes) - 1)
        np.add.at(total_bytes, bins, increments)
        rtt = pd.read_csv(logs / f"tcp_flow_{flow_id}_rtt.csv", header=None).to_numpy(dtype=np.int64)
        valid = (rtt[:, 2] > 0) & (rtt[:, 1] < duration_ns)
        rt, rv = rtt[valid, 1], rtt[valid, 2] / 1e6
        median, p95 = np.quantile(rv, [.5, .95]) if len(rv) else (np.nan, np.nan)
        own_events = events[events.flow_id == flow_id]
        tcp_events = read_tcp_events(logs, flow_id)
        flow_rows.append(dict(flow_id=flow_id, source=src, target=dst,
                              source_city=cities.get(src, str(src)), target_city=cities.get(dst, str(dst)),
                              route_category=category[0], direct_time_fraction=category[1],
                              isl_time_fraction=category[2], unavailable_time_fraction=category[3],
                              acked_bytes=acked[flow_id], goodput_mbps=acked[flow_id] * 8e3 / duration_ns,
                              rtt_median_ms=median, rtt_p95_ms=p95,
                              rtt_max_ms=float(np.max(rv)) if len(rv) else np.nan,
                              endpoint_handover_count=len(own_events)))
        # A simultaneous source/destination change is one comparison event.
        event_times = sorted(own_events.time_s.unique())
        for time_s in event_times:
            time_ns = int(round(time_s * 1e9))
            complete = 5e9 <= time_ns <= duration_ns - 5e9
            nearby = any(0 < abs(time_s - other) < 10 for other in event_times)
            before_g = after_g = before_r = after_r = np.nan
            if complete:
                before_g, before_r = window_stats(times, values, rt, rv, time_ns - 5*10**9, time_ns)
                after_g, after_r = window_stats(times, values, rt, rv, time_ns, time_ns + 5*10**9)
            counts = {}
            for kind in ("data_rto", "retransmission"):
                for side, start, end in (("before", time_ns - 5*10**9, time_ns),
                                         ("after", time_ns, time_ns + 5*10**9)):
                    counts[f"{side}_{kind}_events"] = sum(
                        row["event"] == kind and start <= int(row["time_ns"]) < end
                        for row in tcp_events or []) if complete and tcp_events is not None else np.nan
            event_rows.append(dict(flow_id=flow_id, time_s=time_s,
                                   endpoints="+".join(own_events[own_events.time_s == time_s].endpoint),
                                   window_s=5, complete_window=complete, overlapping_event_window=nearby,
                                   before_goodput_mbps=before_g, after_goodput_mbps=after_g,
                                   before_rtt_median_ms=before_r, after_rtt_median_ms=after_r, **counts))
    flows = pd.DataFrame(flow_rows)
    for filename in ("tcp_event_summary.csv", "flow_drop_summary.csv"):
        if (data_dir / filename).exists():
            flows = flows.merge(pd.read_csv(data_dir / filename), on="flow_id", how="left", validate="one_to_one")
    comparisons = pd.DataFrame(event_rows, columns=["flow_id", "time_s", "endpoints", "window_s",
        "complete_window", "overlapping_event_window", "before_goodput_mbps", "after_goodput_mbps",
        "before_rtt_median_ms", "after_rtt_median_ms", "before_data_rto_events", "after_data_rto_events",
        "before_retransmission_events", "after_retransmission_events"])
    total = pd.DataFrame(dict(start_s=edges_ns[:-1] / 1e9, end_s=edges_ns[1:] / 1e9,
                             acked_bytes=total_bytes.astype(np.int64),
                             goodput_mbps=total_bytes * 8e3 / np.diff(edges_ns)))
    top = pd.read_csv(data_dir / "isl_unused_per_link.csv").nlargest(10, "mean_utilization")
    for table, name in zip((flows, total, top, comparisons), CSV_NAMES):
        table.to_csv(data_dir / name, index=False)
    rates = flows.goodput_mbps.to_numpy()
    summary = dict(flow_count=len(flows), duration_s=duration_s,
                   total_mean_goodput_mbps=float(rates.sum()),
                   jain_goodput_fairness=float(rates.sum()**2 / (len(rates)*np.sum(rates**2))) if np.any(rates) else None,
                   rtt_quantiles="sample weighted; positive estimates before simulation end",
                   handover_comparison="5 seconds before/after; complete windows only; not causal",
                   fairness_note="Descriptive only: paths and bottlenecks differ; inspect route categories.")
    (data_dir / "analysis_summary.json").write_text(json.dumps(summary, indent=2) + "\n")

    def save(fig, name):
        fig.tight_layout()
        fig.savefig(pdf_dir / name)
        plt.close(fig)

    colors = {"same_satellite": "tab:green", "via_isl": "tab:blue", "mixed_or_unavailable": "tab:orange"}
    ordered = flows.sort_values("goodput_mbps")
    fig, ax = plt.subplots(figsize=(10, max(5, len(flows)*.25)))
    ax.barh([f"F{r.flow_id}: {r.source_city} → {r.target_city}" for r in ordered.itertuples()],
            ordered.goodput_mbps, color=[colors[c] for c in ordered.route_category])
    from matplotlib.patches import Patch
    ax.legend(handles=[Patch(color=c, label=k) for k, c in colors.items()], fontsize=8)
    ax.set(xlabel="Mean application goodput (Mbps)", title="Per-flow goodput over the full run")
    save(fig, PDF_NAMES[0])
    fig, ax = plt.subplots(figsize=(10, 5))
    ax.plot(flows.flow_id, flows.rtt_median_ms, "o-", label="Median")
    ax.plot(flows.flow_id, flows.rtt_p95_ms, "o-", label="P95")
    ax.set(xlabel="Flow ID", ylabel="RTT estimate (ms)", title="Sample-weighted RTT estimates")
    ax.legend(); ax.grid(alpha=.3)
    save(fig, PDF_NAMES[1])
    fig, ax = plt.subplots(figsize=(10, 4))
    ax.stairs(total.goodput_mbps, edges_ns / 1e9)
    ax.set(xlabel="Time (s)", ylabel="Total application goodput (Mbps)", title="All flows: one-second goodput")
    ax.grid(alpha=.3)
    save(fig, PDF_NAMES[2])
    fig, ax = plt.subplots(figsize=(10, 5))
    ax.barh([f"{int(r.source)} → {int(r.target)}" for r in top.itertuples()], top.mean_utilization * 100)
    ax.invert_yaxis()
    ax.set(xlabel="Mean utilization (%)", xlim=(0, 100), title="10 busiest directed ISLs (full-run means)")
    save(fig, PDF_NAMES[3])
    fig, axes = plt.subplots(2, 1, figsize=(10, 8))
    selected = comparisons[comparisons.complete_window == True]
    for ax, metric, label in zip(axes, ("goodput_mbps", "rtt_median_ms"), ("Goodput (Mbps)", "Median RTT (ms)")):
        if selected.empty:
            ax.text(.5, .5, "No handover with complete +/-5 s windows", ha="center", transform=ax.transAxes)
        else:
            before, after = selected["before_"+metric], selected["after_"+metric]
            for overlap, color, label_text in ((False, "tab:blue", "Isolated event window"),
                                               (True, "tab:orange", "Overlapping event windows")):
                subset = selected[selected.overlapping_event_window == overlap]
                if not subset.empty:
                    ax.scatter(subset["before_"+metric], subset["after_"+metric],
                               color=color, label=label_text, alpha=.75)
            ax.legend(fontsize=8)
            valid = np.concatenate((before.dropna(), after.dropna()))
            high = float(valid.max()) * 1.1 if len(valid) and valid.max() > 0 else 1
            ax.plot([0, high], [0, high], "--", color="gray")
            ax.set(xlim=(0, high), ylim=(0, high))
        ax.set(xlabel="Before: " + label, ylabel="After: " + label)
        ax.grid(alpha=.3)
    axes[0].set_title("Handover comparison: 5-second windows (association, not causation)")
    save(fig, PDF_NAMES[4])
    print(f"Summary analysis: {len(flows)} flows; {len(comparisons)} handover comparisons; {pdf_dir}")
    return summary
