"""Join sampled shared device queues to each flow's time-varying route.

Values are instantaneous snapshots, not maxima between samples. Forward and
reverse paths are kept separate. A queue contains traffic from all its users;
this is not a count of packets belonging exclusively to one TCP flow.
"""

import csv
from contextlib import ExitStack
import itertools
import json
from pathlib import Path


QUEUE_COLUMNS = ["time_s", "forward_available", "reverse_available",
                 "forward_sum_packets", "forward_max_packets", "forward_hops",
                 "forward_max_node", "forward_max_device",
                 "reverse_sum_packets", "reverse_max_packets", "reverse_hops",
                 "reverse_max_node", "reverse_max_device"]


def _config(run_dir):
    return dict(line.split("=", 1) for line in (Path(run_dir) / "config_ns3.properties").read_text().splitlines()
                if "=" in line and not line.lstrip().startswith("#"))


def _route_snapshots(directory, pairs, duration, update, interface_lookup):
    state = {}
    destinations = {dst for src, dst in pairs}
    previous_paths = {}
    for time in range(0, duration, update):
        path = directory / f"fstate_{time}.txt"
        with path.open() as source:
            for line in source:
                src, dst, hop, output, _ = map(int, line.split(","))
                if dst in destinations:
                    state[src, dst] = hop, output
        paths = {}
        for src, dst in pairs:
            node, visited, links = src, set(), []
            while node != dst and node >= 0 and node not in visited:
                visited.add(node)
                hop, output = state.get((node, dst), (-1, -1))
                if hop < 0:
                    break
                # fstate skips IPv4 loopback; its output index must gain one.
                key = (node, output + 1)
                if key not in interface_lookup:
                    raise ValueError(f"No device Queue mapping for route interface {key}")
                device, peer, _capacity = interface_lookup[key]
                if peer >= 0 and peer != hop:
                    raise ValueError(f"ISL mapping disagrees with route: {node} -> {hop}")
                links.append((node, hop, device, output + 1))
                node = hop
            route = tuple(links) if node == dst else None
            if route == previous_paths.get((src, dst)):
                route = previous_paths.get((src, dst))
            paths[src, dst] = route
        previous_paths = paths
        yield time, paths


def generate_path_queues(run_dir, data_dir, routes_dir=None):
    """Generate per-flow path CSVs from one streaming pass through queue samples.

    Missing old logs produce an explicit unavailable status. Corrupt or partial
    new logs raise an error. No global Queue fallback is ever used.
    """
    run_dir, data_dir = Path(run_dir).resolve(), Path(data_dir)
    logs = run_dir / "logs_ns3"
    data_dir.mkdir(parents=True, exist_ok=True)
    required = [logs / name for name in ("link_queue_samples.csv", "queue_interfaces.csv", "link_queue_samples.json")]
    missing = [p.name for p in required if not p.is_file()]
    if missing:
        status = dict(available=False, reason="Missing per-interface Queue samples: " + ", ".join(missing))
        (data_dir / "path_queue_status.json").write_text(json.dumps(status, indent=2) + "\n")
        print("Path Queue unavailable; existing run needs new simulation logging:", ", ".join(missing))
        return status
    config = _config(run_dir)
    duration = int(config["simulation_end_time_ns"])
    metadata = json.loads(required[2].read_text())
    interval = int(metadata["interval_ns"])
    if not metadata.get("complete") or metadata["duration_ns"] != duration or interval <= 0:
        raise ValueError("Queue sample coverage does not match this simulation")
    if routes_dir is None:
        routes_dir = run_dir / config["satellite_network_routes_dir"].strip('"')
    routes_dir = Path(routes_dir)
    interface_lookup, device_keys = {}, set()
    with required[1].open() as source:
        for row in csv.DictReader(source):
            node, device, ip_interface = (int(row[k]) for k in ("node", "device", "ipv4_interface"))
            if (node, device) in device_keys:
                raise ValueError("Duplicate queue interface mapping")
            device_keys.add((node, device))
            if ip_interface >= 0:
                if (node, ip_interface) in interface_lookup:
                    raise ValueError("Duplicate IPv4 interface mapping")
                interface_lookup[node, ip_interface] = device, int(row["peer_node"]), int(row["capacity_packets"])
    if len(device_keys) != metadata["interface_count"]:
        raise ValueError("Queue mapping count differs from sampler metadata")
    with (run_dir / "schedule.csv").open() as source:
        flows = [(int(row[0]), int(row[1]), int(row[2])) for row in csv.reader(source)]
    pairs = {(src, dst) for _, src, dst in flows} | {(dst, src) for _, src, dst in flows}
    routes = iter(_route_snapshots(routes_dir, pairs, duration,
                                   int(config["dynamic_state_update_interval_ns"]), interface_lookup))
    pending_route = next(routes, None)
    paths, current_values = {}, {}
    previous_time, initial_keys, final_keys = -1, set(), set()
    segments = {}
    missing_path_samples = 0
    sample_count = 0

    with ExitStack() as stack:
        sample_file = stack.enter_context(required[0].open())
        reader = csv.reader(sample_file)
        if next(reader) != ["time_ns", "node", "device", "ipv4_interface", "packets"]:
            raise ValueError("Unexpected Queue sample columns")
        groups = iter(itertools.groupby(reader, key=lambda row: int(row[0])))
        pending_group = next(groups, None)
        writers = {}
        for flow_id, _, _ in flows:
            handle = stack.enter_context((data_dir / f"tcp_flow_{flow_id}_path_queue.csv").open("w", newline=""))
            writers[flow_id] = csv.writer(handle)
            writers[flow_id].writerow(QUEUE_COLUMNS)
        segment_file = stack.enter_context((data_dir / "flow_path_queue_segments.csv").open("w", newline=""))
        segment_writer = csv.writer(segment_file)
        segment_writer.writerow(["flow_id", "direction", "start_ns", "end_ns", "available",
                                 "hop", "from_node", "next_node", "device", "ipv4_interface"])

        def write_segment(flow_id, direction, start, end, route):
            if not route:
                segment_writer.writerow([flow_id, direction, start, end, False, "", "", "", "", ""])
            else:
                for hop, link in enumerate(route):
                    segment_writer.writerow([flow_id, direction, start, end, True, hop, *link])

        def metrics(route):
            if route is None:
                return [False, "", "", 0, "", ""]
            if not route:
                return [True, 0, 0, 0, "", ""]
            values = [(current_values[node, device], node, device) for node, _, device, _ in route]
            peak, node, device = max(values)
            return [True, sum(value[0] for value in values), peak, len(values), node, device]

        ticks = itertools.chain(range(0, duration, interval), [duration])
        for time in ticks:
            while pending_route is not None and pending_route[0] <= time:
                route_time, paths = pending_route
                for flow_id, src, dst in flows:
                    for direction, pair in (("forward", (src, dst)), ("reverse", (dst, src))):
                        key = flow_id, direction
                        new_path = paths[pair]
                        if key not in segments:
                            segments[key] = route_time, new_path
                        elif segments[key][1] != new_path:
                            start, old_path = segments[key]
                            write_segment(flow_id, direction, start, route_time, old_path)
                            segments[key] = route_time, new_path
                pending_route = next(routes, None)
            while pending_group is not None and pending_group[0] <= time:
                event_time, rows = pending_group
                if event_time < previous_time or event_time < 0 or event_time > duration:
                    raise ValueError("Queue sample timestamps out of order")
                if event_time not in (0, duration) and event_time % interval:
                    raise ValueError("Queue sample is not on the configured sampling grid")
                previous_time = event_time
                seen = set()
                for row in rows:
                    _, node, device, ip_interface, packets = map(int, row)
                    key = node, device
                    if key not in device_keys or key in seen or packets < 0:
                        raise ValueError("Invalid or repeated Queue sample")
                    if ip_interface >= 0:
                        info = interface_lookup.get((node, ip_interface))
                        if info is None or info[0] != device or (info[2] >= 0 and packets > info[2]):
                            raise ValueError("Queue sample disagrees with interface mapping or capacity")
                    seen.add(key)
                    current_values[key] = packets
                if event_time == 0:
                    initial_keys = seen
                if event_time == duration:
                    final_keys = seen
                pending_group = next(groups, None)
            if initial_keys != device_keys:
                raise ValueError("Missing initial per-interface Queue snapshot")
            computed = {pair: metrics(route) for pair, route in paths.items()}
            for flow_id, src, dst in flows:
                forward, reverse = computed[src, dst], computed[dst, src]
                if not forward[0] or not reverse[0]:
                    missing_path_samples += 1
                writers[flow_id].writerow([time / 1e9, forward[0], reverse[0], *forward[1:], *reverse[1:]])
            sample_count += 1
        if pending_group is not None or final_keys != device_keys:
            raise ValueError("Truncated Queue samples or events beyond simulation end")
        for (flow_id, direction), (start, route) in segments.items():
            write_segment(flow_id, direction, start, duration, route)
    status = dict(available=True, interval_ns=interval, duration_ns=duration,
                  flow_count=len(flows), samples_per_flow=sample_count,
                  samples_with_unavailable_path=missing_path_samples,
                  definition="Instantaneous sampled occupancy of shared device TxQueues on current routes; not flow-exclusive packets or between-sample peaks.",
                  plotted_metric="Maximum single-interface occupancy on forward and reverse paths; route sums retained in CSV.")
    (data_dir / "path_queue_status.json").write_text(json.dumps(status, indent=2) + "\n")
    print(f"Path Queue: {len(flows)} flows, {sample_count} snapshots per flow")
    return status
