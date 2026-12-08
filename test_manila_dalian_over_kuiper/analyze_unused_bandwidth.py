"""Summarize directed ISL idle capacity from compressed utilization intervals."""

import argparse
import csv
import json
import math
from pathlib import Path


def analyze(run_dir, output_dir=None):
    run_dir = Path(run_dir).resolve()
    config = dict(line.split("=", 1) for line in
                  (run_dir / "config_ns3.properties").read_text().splitlines()
                  if "=" in line and not line.lstrip().startswith("#"))
    capacity = float(config["isl_data_rate_megabit_per_s"])
    duration_ns = int(config["simulation_end_time_ns"])
    bins = math.ceil(duration_ns / 1e9)
    links = {}
    with (run_dir / "logs_ns3/isl_utilization.csv").open() as source:
        for src, dst, start, end, value in csv.reader(source):
            start, end, value = int(start), min(int(end), duration_ns), float(value)
            if not 0 <= value <= 1 or not 0 <= start < end <= duration_ns:
                raise ValueError("Invalid utilization interval")
            key = (int(src), int(dst))
            link = links.setdefault(key, {"end": 0, "busy_ns": 0., "bins": [0.] * bins})
            if start != link["end"]:
                raise ValueError(f"Non-contiguous utilization for {key}")
            link["end"] = end
            link["busy_ns"] += (end - start) * value
            # Equal adjacent samples may be compressed into a long interval.
            for index in range(start // 10**9, (end - 1) // 10**9 + 1):
                overlap = min(end, (index + 1) * 10**9) - max(start, index * 10**9)
                link["bins"][index] += overlap * value
    if not links or any(link["end"] != duration_ns for link in links.values()):
        raise ValueError("Missing utilization coverage")
    active = [link for link in links.values() if link["busy_ns"] > 0]
    output = Path(output_dir) if output_dir is not None else run_dir / "unused_bandwidth"
    output.mkdir(parents=True, exist_ok=True)
    with (output / "per_link.csv").open("w", newline="") as target:
        writer = csv.writer(target)
        writer.writerow(("source", "target", "capacity_mbps", "mean_utilization",
                         "mean_used_mbps", "mean_unused_mbps", "ever_used"))
        for (src, dst), link in sorted(links.items()):
            utilization = link["busy_ns"] / duration_ns
            writer.writerow((src, dst, capacity, utilization, capacity * utilization,
                             capacity * (1 - utilization), int(link["busy_ns"] > 0)))
    rows = []
    for index in range(bins):
        width = min(duration_ns, (index + 1) * 10**9) - index * 10**9
        used = capacity * sum(link["bins"][index] for link in links.values()) / width
        active_used = capacity * sum(link["bins"][index] for link in active) / width
        total = capacity * len(links)
        rows.append((index, min(duration_ns / 1e9, index + 1), total, used, total - used,
                     (total - used) / len(links),
                     capacity - active_used / len(active) if active else 0))
    with (output / "per_second.csv").open("w", newline="") as target:
        writer = csv.writer(target)
        writer.writerow(("start_s", "end_s", "total_directed_capacity_mbps", "used_sum_mbps",
                         "unused_sum_mbps", "mean_unused_per_link_mbps",
                         "mean_unused_per_ever_used_link_mbps"))
        writer.writerows(rows)
    mean_used = capacity * sum(link["busy_ns"] for link in links.values()) / duration_ns
    summary = {
        "scope": "directed ISLs only; busy-time utilization; includes all packet traffic",
        "duration_s": duration_ns / 1e9,
        "directed_links": len(links), "ever_used_directed_links": len(active),
        "per_link_capacity_mbps": capacity,
        "total_directed_capacity_mbps": capacity * len(links),
        "mean_used_sum_mbps": mean_used,
        "mean_unused_sum_mbps": capacity * len(links) - mean_used,
        "mean_utilization": mean_used / (capacity * len(links)),
        "mean_unused_per_ever_used_link_mbps": capacity - mean_used / len(active) if active else None,
        "note": "Summed link capacity is not end-to-end available bandwidth. GSLs excluded. "
                "Ever-used subset is fixed over the entire run. Utilization input is rounded to six decimals.",
    }
    (output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(figsize=(10, 4))
    ax.stairs([row[5] for row in rows], [row[0] for row in rows] + [rows[-1][1]],
              label="All directed ISLs")
    if active:
        ax.stairs([row[6] for row in rows], [row[0] for row in rows] + [rows[-1][1]],
                  label="ISLs used at least once in this run")
    ax.set(xlabel="Time (s)", ylabel="Mean unused capacity per link (Mbps)",
           ylim=(0, capacity * 1.05), title="Unused directed ISL capacity (1-second averages)")
    ax.grid(alpha=.3)
    ax.legend()
    fig.tight_layout()
    fig.savefig(output / "unused_bandwidth.pdf")
    plt.close(fig)
    print(json.dumps(summary, indent=2))
    print("Outputs:", output)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    analyze(parser.parse_args().run_dir)
