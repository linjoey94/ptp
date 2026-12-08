"""Geographic traffic selection without changing topology or ground-station IDs."""

import csv
from pathlib import Path
import random


HERE = Path(__file__).resolve().parent
REGION_FILE = HERE / "ground_station_regions.csv"
STATION_FILE = (HERE.parents[1] / "paper/satellite_networks_state/input_data/"
                "ground_stations_cities_sorted_by_estimated_2025_pop_top_100.basic.txt")
REGION_SOURCE = "https://unstats.un.org/unsd/methodology/m49/overview/"
REGIONS = {"Asia", "Americas", "Africa", "Europe", "Oceania"}


def load_station_catalog(station_file=STATION_FILE, region_file=REGION_FILE,
                         num_satellites=1156):
    """Join reviewed country/area classifications to the original city IDs.

    Regions follow country/area groupings, not longitude cutoffs. In particular,
    Türkiye is classified as Asia and the Russian Federation as Europe.
    """
    if type(num_satellites) is not int or num_satellites <= 0:
        raise ValueError("num_satellites must be a positive integer")
    with Path(station_file).open(newline="") as source:
        stations = list(csv.reader(source))
    local_ids = [int(row[0]) for row in stations]
    if len(set(local_ids)) != len(local_ids) or sorted(local_ids) != list(range(len(stations))):
        raise ValueError("Ground-station local IDs must be unique and consecutive from zero")
    with Path(region_file).open(newline="") as source:
        rows = list(csv.DictReader(source))
    classifications = {}
    for row in rows:
        local_id = int(row["local_id"])
        if local_id in classifications:
            raise ValueError(f"Duplicate geographic classification for station {local_id}")
        if row["region"] not in REGIONS:
            raise ValueError(f"Unknown region for station {local_id}: {row['region']}")
        if not row["country_or_area"] or len(row["iso_alpha2"]) != 2:
            raise ValueError(f"Missing country/area classification for station {local_id}")
        classifications[local_id] = row
    if set(classifications) != set(local_ids):
        raise ValueError("Geographic catalog must cover exactly the original ground stations")
    catalog = {}
    for row in stations:
        local_id = int(row[0])
        classification = classifications[local_id]
        if row[1] != classification["city"]:
            raise ValueError(f"City/ID mismatch in geographic catalog for station {local_id}")
        node_id = num_satellites + local_id
        catalog[node_id] = dict(classification, local_id=local_id, node_id=node_id,
                                latitude_deg=float(row[2]), longitude_deg=float(row[3]))
    return catalog


def generate_cross_region_pairing(asia_nodes, americas_nodes, seed, num_flows):
    """Return reciprocal cross-region flows, using each endpoint once per pair.

    Shuffle the full pools before selecting pairs so a 20-flow experiment is
    an exact prefix of the corresponding 50-flow experiment with the same seed.
    """
    if type(num_flows) is not int or num_flows <= 0 or num_flows % 2:
        raise ValueError("num_flows must be a positive even number of directed flows")
    asia, americas = list(asia_nodes), list(americas_nodes)
    if not asia or not americas:
        raise ValueError("Both Asia and Americas must contain ground stations")
    if len(set(asia)) != len(asia) or len(set(americas)) != len(americas):
        raise ValueError("Each geographic pool must contain unique node IDs")
    if set(asia) & set(americas):
        raise ValueError("Asia and Americas ground-station pools must be disjoint")
    maximum = 2 * min(len(asia), len(americas))
    if num_flows > maximum:
        raise ValueError(
            f"Requested {num_flows} directed flows, but {len(asia)} Asia and "
            f"{len(americas)} Americas stations support at most {maximum} without "
            "reusing endpoints. Choose fewer flows or explicitly design endpoint reuse."
        )
    asia.sort()
    americas.sort()
    rng = random.Random(seed)
    rng.shuffle(asia)
    rng.shuffle(americas)
    pairs = []
    for src, dst in list(zip(asia, americas))[:num_flows // 2]:
        pairs.extend(((src, dst), (dst, src)))
    return pairs


def describe_traffic_pairs(pairs, catalog):
    rows = []
    for flow_id, (src, dst) in enumerate(pairs):
        row = dict(flow_id=flow_id, source_id=src, target_id=dst)
        for prefix, node_id in (("source", src), ("target", dst)):
            station = catalog[node_id]
            row.update({f"{prefix}_{key}": station[key] for key in
                        ("city", "country_or_area", "iso_alpha2", "region")})
        rows.append(row)
    return rows


def compact_ground_stations(pairs, catalog, num_satellites):
    """Retain only traffic endpoints, with consecutive simulator station IDs."""
    endpoints = sorted({node for pair in pairs for node in pair})
    remap = {old: num_satellites + index for index, old in enumerate(endpoints)}
    selected = {}
    for old, new in remap.items():
        station = dict(catalog[old])
        station.update(original_local_id=station.get("original_local_id", station["local_id"]),
                       local_id=new - num_satellites, node_id=new)
        selected[new] = station
    return [(remap[src], remap[dst]) for src, dst in pairs], selected


def write_selected_ground_stations(catalog, basic_file, mapping_file):
    """Write a satgen input and an explicit mapping back to the source cities."""
    with STATION_FILE.open(newline="") as source:
        originals = {int(row[0]): row for row in csv.reader(source)}
    with Path(basic_file).open("x", newline="") as target:
        writer = csv.writer(target, lineterminator="\n")
        for station in catalog.values():
            row = originals[station["original_local_id"]].copy()
            row[0] = station["local_id"]
            writer.writerow(row)
    with Path(mapping_file).open("x", newline="") as target:
        fields = ("local_id", "node_id", "original_local_id", "city", "country_or_area", "region")
        writer = csv.DictWriter(target, fieldnames=fields, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        writer.writerows(catalog.values())


def load_high_overlap_pairs(catalog, report_file="high_overlap_10flows.json", network=None, duration_s=None, update_ms=None):
    """Load the route-validated, nonreciprocal ten-flow selection.

    Country pairs are unordered: A->B and B->A cannot both be selected.
    Every endpoint is distinct; sharing is on satellite links, not ground stations.
    """
    import json
    path = HERE / report_file
    if not path.is_file():
        raise FileNotFoundError("Run ensure_high_overlap_selection.py to prepare candidate routing and select flows: " + str(path))
    report = json.loads(path.read_text())
    if network is not None and report.get("route_validation", {}).get("network") != network:
        raise ValueError("High-overlap report does not match selected topology")
    validation = report.get("route_validation", {})
    if duration_s is not None and validation.get("duration_s") != duration_s:
        raise ValueError("High-overlap report duration mismatch; rerun ensure_high_overlap_selection.py")
    if update_ms is not None and validation.get("update_interval_ms") != update_ms:
        raise ValueError("High-overlap report routing interval mismatch")
    if validation.get("num_satellites") != min(catalog):
        raise ValueError("High-overlap report satellite count mismatch")
    if not validation.get("ordered_fstate_content_sha256"):
        raise ValueError("High-overlap report is missing its route fingerprint")
    if [row["flow_id"] for row in report["flows"]] != list(range(10)):
        raise ValueError("High-overlap flow IDs must be consecutive 0..9")
    for row in report["flows"]:
        for prefix in ("source", "target"):
            station = catalog[row[prefix + "_id"]]
            if row[prefix + "_city"] != station["city"] or row[prefix + "_country"] != station["iso_alpha2"]:
                raise ValueError("High-overlap city/catalog mismatch")
    pairs = [(row["source_id"], row["target_id"]) for row in report["flows"]]
    if len(pairs) != 10 or len({n for pair in pairs for n in pair}) != 20:
        raise ValueError("High-overlap selection requires ten flows with distinct endpoints")
    countries = set()
    for index, (src, dst) in enumerate(pairs):
        source, target = catalog[src], catalog[dst]
        expected = (("Asia", "Oceania"), ("Americas",)) if index < 5 else (("Americas",), ("Asia", "Oceania"))
        if source["region"] not in expected[0] or target["region"] not in expected[1]:
            raise ValueError("High-overlap flow directions must be five per region")
        key = tuple(sorted((source["iso_alpha2"], target["iso_alpha2"])))
        if key in countries:
            raise ValueError("Duplicate country connection in high-overlap selection")
        countries.add(key)
    return pairs




def load_fixed_station_catalog(num_satellites, fixed_file=HERE / "fixed_ground_stations.csv"):
    """Load the reviewed twenty-city list, assigning stable consecutive node IDs."""
    full = load_station_catalog(num_satellites=num_satellites)
    with Path(fixed_file).open(newline="") as source:
        rows = list(csv.DictReader(source))
    ids = [int(row["original_local_id"]) for row in rows]
    if len(ids) != 20 or len(set(ids)) != 20:
        raise ValueError("Fixed stations require exactly twenty distinct cities")
    selected = {}
    for local_id, row in enumerate(rows):
        original_id = int(row["original_local_id"])
        station = dict(full[num_satellites + original_id])
        if row["city"] != station["city"] or row["iso_alpha2"] != station["iso_alpha2"]:
            raise ValueError("Fixed station city/catalog mismatch")
        node_id = num_satellites + local_id
        station.update(original_local_id=original_id, local_id=local_id, node_id=node_id)
        selected[node_id] = station
    if (sum(row["region"] in ("Asia", "Oceania") for row in selected.values()) != 10
            or sum(row["region"] == "Americas" for row in selected.values()) != 10):
        raise ValueError("Fixed stations require ten APAC and ten Americas cities")
    return selected
