"""Explicit completion marker prevents using partly generated routing files."""
import json
from pathlib import Path

def mark_complete(directory, duration_s, update_ms):
    directory = Path(directory)
    routes = directory / f"dynamic_state_{update_ms}ms_for_{duration_s}s"
    for name in ("tles.txt", "isls.txt", "ground_stations.txt", "description.txt", "gsl_interfaces_info.txt"):
        if not (directory / name).is_file():
            raise ValueError("Missing topology file: " + name)
    for t in range(0, duration_s * 1_000_000_000, update_ms * 1_000_000):
        for prefix in ("fstate", "gsl_if_bandwidth"):
            if not (routes / f"{prefix}_{t}.txt").is_file():
                raise ValueError("Incomplete routing: " + str(routes / f"{prefix}_{t}.txt"))
    document = json.dumps(dict(network=directory.name, duration_s=duration_s,
                               update_ms=update_ms, complete=True), indent=2) + "\n"
    # The per-interval marker is authoritative; preserve the legacy root marker.
    marker = routes / "network_state_complete.json"
    temporary = marker.with_suffix(".tmp")
    temporary.write_text(document)
    temporary.replace(marker)
    legacy = directory / "network_state_complete.json"
    if not legacy.exists():
        with legacy.open("x") as target:
            target.write(document)

def is_complete(directory, duration_s, update_ms):
    directory = Path(directory)
    marker = directory / f"dynamic_state_{update_ms}ms_for_{duration_s}s" / "network_state_complete.json"
    if not marker.is_file():
        marker = directory / "network_state_complete.json"
    if not marker.is_file():
        return False
    try:
        data = json.loads(marker.read_text())
    except (ValueError, OSError):
        return False
    if data != dict(network=directory.name, duration_s=duration_s, update_ms=update_ms, complete=True):
        return False
    routes = directory / f"dynamic_state_{update_ms}ms_for_{duration_s}s"
    static_files = ("tles.txt", "isls.txt", "ground_stations.txt", "description.txt", "gsl_interfaces_info.txt")
    if not all((directory / name).is_file() and (directory / name).stat().st_size > 0 for name in static_files):
        return False
    # Incremental forwarding files can legitimately be empty.
    return all((routes / f"{prefix}_{t}.txt").is_file()
               for t in range(0, duration_s * 1_000_000_000, update_ms * 1_000_000)
               for prefix in ("fstate", "gsl_if_bandwidth"))


def routing_digest(directory, duration_s, update_ms):
    """Hash ordered, named forwarding snapshots (including empty delta files)."""
    import hashlib
    digest = hashlib.sha256()
    routes = Path(directory) / f"dynamic_state_{update_ms}ms_for_{duration_s}s"
    for time in range(0, duration_s * 1_000_000_000, update_ms * 1_000_000):
        path = routes / f"fstate_{time}.txt"
        digest.update(path.name.encode() + b"\0")
        digest.update(str(path.stat().st_size).encode() + b"\0")
        with path.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
    return digest.hexdigest()
