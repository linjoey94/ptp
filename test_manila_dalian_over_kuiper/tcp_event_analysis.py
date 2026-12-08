"""Analyze observed TCP events and attribute queue-drop observations by 5-tuple.

Retransmission events are not lost-packet counts. A packet can be retransmitted
more than once, or observed by more than one drop trace. No packet-loss rate is
inferred. Missing legacy logs are distinguished from observed zero events.
"""

from collections import Counter, defaultdict
import csv
import json
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

PDF_NAMES = ("plot_tcp_event_counts.pdf", "plot_flow_drop_counts.pdf")
CSV_NAMES = ("tcp_event_summary.csv", "tcp_events.csv", "flow_drop_summary.csv",
             "flow_drop_events.csv", "link_drop_summary.csv")
EVENT_COLUMNS = ["time_ns", "flow_id", "event", "seq", "payload_bytes", "rto_ns",
                 "cwnd_bytes", "bytes_in_flight", "local_ip", "local_port", "peer_ip", "peer_port"]
DROP_COLUMNS = ["time_ns", "from_node", "peer_node", "device", "layer", "reason",
                "device_queue_packets", "qdisc_packets", "packet_uid", "src_ip", "dst_ip",
                "ip_protocol", "src_port", "dst_port", "seq", "ack", "flags", "payload_bytes"]
ATTR_COLUMNS = ["flow_id", "flow_direction", "flow_match", "candidate_flows", "interface_match",
                "interface_type", "mapped_peer_node"]


def _tuple(src, src_port, dst, dst_port, protocol=6):
    try:
        key = str(src), int(src_port), str(dst), int(dst_port), int(protocol)
    except (ValueError, TypeError):
        return None
    if key[0] in ("", "0.0.0.0") or key[2] in ("", "0.0.0.0") or not (0 < key[1] < 65536 and 0 < key[3] < 65536):
        return None
    return key


def read_tcp_events(logs, flow_id):
    path = Path(logs) / f"tcp_flow_{flow_id}_events.csv"
    if not path.exists():
        return None
    records, previous = [], -1
    with path.open() as source:
        reader = csv.DictReader(source)
        if reader.fieldnames != EVENT_COLUMNS:
            raise ValueError(f"Unexpected TCP event columns: {path}")
        for row in reader:
            if int(row["flow_id"]) != flow_id or int(row["time_ns"]) < max(0, previous):
                raise ValueError(f"Invalid TCP event identity/time: {path}")
            if row["event"] == "data_rto" and int(row["rto_ns"]) <= 0:
                raise ValueError(f"Invalid recorded RTO: {path}")
            if row["event"] == "retransmission" and int(row["payload_bytes"]) < 0:
                raise ValueError(f"Invalid retransmission payload: {path}")
            previous = int(row["time_ns"])
            records.append(row)
    return records


def generate_event_analysis(run_dir, data_dir, pdf_dir):
    run_dir, data_dir, pdf_dir = map(Path, (run_dir, data_dir, pdf_dir))
    logs = run_dir / "logs_ns3"
    data_dir.mkdir(parents=True, exist_ok=True)
    pdf_dir.mkdir(parents=True, exist_ok=True)
    with (run_dir / "schedule.csv").open() as source:
        ids = [int(row[0]) for row in csv.reader(source)]
    owners, summaries = defaultdict(set), []
    with (data_dir / "tcp_events.csv").open("w", newline="") as target:
        writer = csv.DictWriter(target, fieldnames=EVENT_COLUMNS)
        writer.writeheader()
        for flow_id in ids:
            events = read_tcp_events(logs, flow_id)
            known = events is not None
            counts = Counter(row["event"] for row in events or [])
            rtos = [int(row["rto_ns"]) / 1e9 for row in events or [] if row["event"] == "data_rto"]
            for row in events or []:
                writer.writerow(row)
                key = _tuple(row["local_ip"], row["local_port"], row["peer_ip"], row["peer_port"])
                if key:
                    owners[key].add((flow_id, "forward"))
                    owners[key[2], key[3], key[0], key[1], key[4]].add((flow_id, "reverse"))
            summaries.append(dict(flow_id=flow_id, tcp_event_log_available=known,
                                  rto_events=counts["data_rto"] if known else None,
                                  retransmission_events=counts["retransmission"] if known else None,
                                  retransmitted_payload_bytes=sum(int(row["payload_bytes"]) for row in events or []
                                      if row["event"] == "retransmission") if known else None,
                                  rto_min_s=min(rtos) if rtos else None, rto_max_s=max(rtos) if rtos else None))
    summary = pd.DataFrame(summaries)
    for column in ("rto_events", "retransmission_events", "retransmitted_payload_bytes"):
        summary[column] = summary[column].astype("Int64")
    summary.to_csv(data_dir / "tcp_event_summary.csv", index=False)

    interfaces = {}
    mapping = logs / "link_interfaces.csv"
    if mapping.exists():
        with mapping.open() as source:
            for row in csv.DictReader(source):
                interfaces[int(row["node"]), int(row["device"])] = row
    drop_path = logs / "link_drops.csv"
    per_flow, per_link, matches, interface_matches = Counter(), Counter(), Counter(), Counter()
    drop_count = 0
    with (data_dir / "flow_drop_events.csv").open("w", newline="") as target:
        writer = csv.DictWriter(target, fieldnames=DROP_COLUMNS + ATTR_COLUMNS)
        writer.writeheader()
        if drop_path.exists():
            with drop_path.open() as source:
                reader = csv.DictReader(source)
                if reader.fieldnames != DROP_COLUMNS:
                    raise ValueError("Unexpected link drop columns")
                for row in reader:
                    key = _tuple(row["src_ip"], row["src_port"], row["dst_ip"], row["dst_port"], row["ip_protocol"])
                    candidates = owners.get(key, set())
                    match = "matched" if len(candidates) == 1 else "ambiguous" if candidates else "unknown"
                    flow_id, direction = next(iter(candidates)) if match == "matched" else ("", "unknown")
                    node, device = int(row["from_node"]), int(row["device"])
                    info = interfaces.get((node, device))
                    interface_match = "recorded" if device >= 0 and info else "recorded_unmapped" if device >= 0 else "unknown"
                    attribution = dict(flow_id=flow_id, flow_direction=direction, flow_match=match,
                                       candidate_flows=";".join(f"{i}:{d}" for i, d in sorted(candidates)),
                                       interface_match=interface_match,
                                       interface_type=info["type"] if info else "",
                                       mapped_peer_node=info["peer_node"] if info else "")
                    writer.writerow(dict(row, **attribution))
                    matches[match] += 1
                    interface_matches[interface_match] += 1
                    drop_count += 1
                    per_link[node, device, row["peer_node"], row["layer"], row["reason"], interface_match] += 1
                    if match == "matched":
                        per_flow[flow_id, direction] += 1
    flow_drops = pd.DataFrame([dict(flow_id=i, drop_log_available=drop_path.exists(),
                                   forward_drop_observations=per_flow[i, "forward"] if drop_path.exists() else None,
                                   reverse_drop_observations=per_flow[i, "reverse"] if drop_path.exists() else None,
                                   tuple_known=any(any(owner[0] == i for owner in users) for users in owners.values()))
                              for i in ids])
    flow_drops.to_csv(data_dir / "flow_drop_summary.csv", index=False)
    with (data_dir / "link_drop_summary.csv").open("w", newline="") as target:
        writer = csv.writer(target)
        writer.writerow(["from_node", "device", "peer_node", "layer", "reason", "interface_match", "drop_observations"])
        writer.writerows([(*key, count) for key, count in sorted(per_link.items())])
    status = dict(tcp_event_logs_available=sum(row["tcp_event_log_available"] for row in summaries),
                  flow_count=len(ids), drop_log_available=drop_path.exists(), drop_observations=drop_count,
                  flow_matches=dict(matches), interface_matches=dict(interface_matches),
                  notes=["Counts are trace observations, not unique lost packets or a packet-loss rate.",
                         "Five-tuple matching distinguishes reverse ACK traffic from the reciprocal data flow.",
                         "Unknown or ambiguous flow/device identities remain unassigned.",
                         "RTO values are recorded at expiration before exponential backoff."])
    (data_dir / "tcp_drop_analysis.json").write_text(json.dumps(status, indent=2) + "\n")
    fig, axes = plt.subplots(2, 1, figsize=(10, 7), sharex=True)
    for ax, column, title in zip(axes, ("rto_events", "retransmission_events"), ("Observed data RTO events", "Observed TCP retransmission events")):
        ax.bar(summary.flow_id, summary[column].fillna(0))
        ax.set(ylabel="Event count", title=title)
        if not summary.tcp_event_log_available.all():
            ax.text(.02, .9, "Missing logs are unknown; see CSV availability flags", transform=ax.transAxes)
    axes[-1].set_xlabel("Flow ID")
    fig.tight_layout(); fig.savefig(pdf_dir / PDF_NAMES[0]); plt.close(fig)
    fig, ax = plt.subplots(figsize=(10, 4))
    x = np.arange(len(ids))
    ax.bar(x - .2, flow_drops.forward_drop_observations.fillna(0), width=.4, label="Forward data direction")
    ax.bar(x + .2, flow_drops.reverse_drop_observations.fillna(0), width=.4, label="Reverse direction (same connection)")
    ax.set(xticks=x, xticklabels=ids, xlabel="Flow ID", ylabel="Matched drop observations",
           title=f"Drop attribution: {matches['unknown']} unknown, {matches['ambiguous']} ambiguous observations")
    ax.legend()
    fig.tight_layout(); fig.savefig(pdf_dir / PDF_NAMES[1]); plt.close(fig)
    print(f"TCP/drop analysis: {len(ids)} flows; {drop_count} drop observations; {dict(matches)}")
    return summary, flow_drops


def annotate_tcp_events(axes, logs_dir, flow_id):
    records = read_tcp_events(logs_dir, flow_id)
    if records is None:
        axes[-1].text(.02, .88, "RTO/retransmission log unavailable", transform=axes[-1].transAxes, fontsize=8)
        return
    for kind, label, color, y, marker in (("data_rto", "Observed data RTO", "purple", .98, "v"),
                                         ("retransmission", "Retransmission events", "gray", .92, "|")):
        times = [int(row["time_ns"]) / 1e9 for row in records if row["event"] == kind]
        if times:
            axes[-1].plot(times, [y] * len(times), linestyle="None", marker=marker,
                          markersize=4, color=color, alpha=.7, transform=axes[-1].get_xaxis_transform(), label=label)
    handles, labels = axes[-1].get_legend_handles_labels()
    if handles:
        axes[-1].legend(handles, labels, fontsize=8, loc="upper right")


def validate_event_outputs(run_dir, data_dir):
    """Cross-check derived counts against raw events and drop observations."""
    run_dir, data_dir = Path(run_dir), Path(data_dir)
    with (run_dir / "schedule.csv").open() as source:
        ids = {int(row[0]) for row in csv.reader(source)}
    with (data_dir / "tcp_event_summary.csv").open() as source:
        rows = list(csv.DictReader(source))
    if len(rows) != len(ids) or {int(row["flow_id"]) for row in rows} != ids:
        raise ValueError("TCP event summaries do not cover every flow")
    raw_event_count = 0
    for row in rows:
        records = read_tcp_events(run_dir / "logs_ns3", int(row["flow_id"]))
        known = records is not None
        if row["tcp_event_log_available"] != str(known):
            raise ValueError("TCP event availability does not match raw logs")
        if known:
            counts = Counter(record["event"] for record in records)
            if int(row["rto_events"]) != counts["data_rto"] or int(row["retransmission_events"]) != counts["retransmission"]:
                raise ValueError("TCP event counts differ from raw logs")
            raw_event_count += len(records)
        elif row["rto_events"] or row["retransmission_events"]:
            raise ValueError("Missing TCP logs must not be interpreted as zero events")
    with (data_dir / "tcp_events.csv").open() as source:
        if sum(1 for _ in csv.DictReader(source)) != raw_event_count:
            raise ValueError("Combined TCP event log has missing or duplicate observations")
    counts, flow_counts = Counter(), Counter()
    with (data_dir / "flow_drop_events.csv").open() as source:
        for row in csv.DictReader(source):
            counts[row["flow_match"]] += 1
            if row["flow_match"] == "matched":
                flow_id = int(row["flow_id"])
                if flow_id not in ids or row["flow_direction"] not in ("forward", "reverse"):
                    raise ValueError("Invalid attributed drop identity")
                flow_counts[flow_id, row["flow_direction"]] += 1
            elif row["flow_id"]:
                raise ValueError("Ambiguous/unknown drops must not be assigned to a flow")
    raw_drop = run_dir / "logs_ns3/link_drops.csv"
    with raw_drop.open() if raw_drop.exists() else (data_dir / "flow_drop_events.csv").open() as source:
        observed = sum(1 for _ in csv.DictReader(source)) if raw_drop.exists() else 0
    if sum(counts.values()) != observed:
        raise ValueError("Attributed drops do not conserve raw observations")
    status = json.loads((data_dir / "tcp_drop_analysis.json").read_text())
    if (status["drop_observations"] != observed or sum(status["flow_matches"].values()) != observed
            or any(status["flow_matches"].get(k, 0) != v for k, v in counts.items())):
        raise ValueError("Drop status totals differ from attributed CSV")
    with (data_dir / "flow_drop_summary.csv").open() as source:
        rows = list(csv.DictReader(source))
    if {int(row["flow_id"]) for row in rows} != ids or len(rows) != len(ids):
        raise ValueError("Drop summaries do not cover every flow")
    for row in rows:
        for direction in ("forward", "reverse"):
            value = row[direction + "_drop_observations"]
            if raw_drop.exists() and int(value) != flow_counts[int(row["flow_id"]), direction]:
                raise ValueError("Flow drop summary differs from event CSV")
            if not raw_drop.exists() and value:
                raise ValueError("Missing drop logs must not be interpreted as zero observations")
    with (data_dir / "link_drop_summary.csv").open() as source:
        if sum(int(row["drop_observations"]) for row in csv.DictReader(source)) != observed:
            raise ValueError("Per-interface drop totals differ from raw logs")
