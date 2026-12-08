import ast
import csv
from pathlib import Path
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
from traffic_pairing import (REGION_FILE, describe_traffic_pairs,
                             generate_cross_region_pairing, load_station_catalog)


def configured_run_list(mode, flows=20):
    """Exercise configuration variants without changing the user's run_list."""
    path = HERE / "run_list.py"
    tree = ast.parse(path.read_text())
    replacements = {"traffic_matrix_mode": mode, "num_flows": flows}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in replacements:
                    node.value = ast.Constant(replacements[target.id])
    ast.fix_missing_locations(tree)
    namespace = {"__file__": str(path), "__name__": "traffic_configuration_fixture"}
    exec(compile(tree, str(path), "exec"), namespace)
    return namespace


class TrafficPairingTest(unittest.TestCase):
    def setUp(self):
        self.catalog = load_station_catalog()
        self.asia = [node for node, row in self.catalog.items() if row["region"] == "Asia"]
        self.americas = [node for node, row in self.catalog.items() if row["region"] == "Americas"]

    def test_catalog_preserves_city_node_ids_and_reviewed_region_boundaries(self):
        self.assertEqual(set(self.catalog), set(range(1156, 1256)))
        self.assertEqual((len(self.asia), len(self.americas)), (56, 26))
        self.assertEqual(self.catalog[1165]["city"], "New-York-Newark")
        self.assertEqual(self.catalog[1170]["region"], "Asia")  # Türkiye, M49 grouping
        self.assertEqual(self.catalog[1177]["region"], "Europe")  # Moscow
        self.assertEqual(self.catalog[1159]["region"], "Americas")  # São Paulo
        self.assertEqual(self.catalog[1240]["region"], "Oceania")  # Sydney

    def test_every_pair_crosses_regions_and_is_reciprocal_without_endpoint_reuse(self):
        pairs = generate_cross_region_pairing(self.asia, self.americas, 123456789, 20)
        self.assertEqual(len(pairs), 20)
        for index in range(0, 20, 2):
            src, dst = pairs[index]
            self.assertIn(src, self.asia)
            self.assertIn(dst, self.americas)
            self.assertEqual(pairs[index + 1], (dst, src))
        self.assertEqual(len({node for pair in pairs[::2] for node in pair}), 20)
        details = describe_traffic_pairs(pairs, self.catalog)
        self.assertEqual([row["flow_id"] for row in details], list(range(20)))
        self.assertEqual(details[0]["source_city"], self.catalog[pairs[0][0]]["city"])

    def test_fifty_flows_preserve_first_twenty_and_seed_is_reproducible(self):
        small = generate_cross_region_pairing(self.asia, self.americas, 123456789, 20)
        large = generate_cross_region_pairing(self.asia, self.americas, 123456789, 50)
        self.assertEqual(large[:20], small)
        self.assertEqual(len({node for pair in large[::2] for node in pair}), 50)
        self.assertEqual(small, generate_cross_region_pairing(
            list(reversed(self.asia)), list(reversed(self.americas)), 123456789, 20))
        self.assertNotEqual(small, generate_cross_region_pairing(self.asia, self.americas, 987, 20))

    def test_infeasible_one_hundred_flows_fail_without_silent_truncation(self):
        with self.assertRaisesRegex(ValueError, "at most 52"):
            generate_cross_region_pairing(self.asia, self.americas, 123456789, 100)

    def test_invalid_pools_and_flow_counts_are_rejected(self):
        for asia, americas, count in (([1], [2], 1), ([1], [2], 0),
                                     ([], [2], 2), ([1, 1], [2], 2),
                                     ([1], [2, 2], 2), ([1], [1], 2)):
            with self.subTest(asia=asia, americas=americas, count=count):
                with self.assertRaises(ValueError):
                    generate_cross_region_pairing(asia, americas, 1, count)

    def test_city_id_mismatch_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            altered = Path(directory) / "regions.csv"
            with REGION_FILE.open() as source:
                reader = csv.DictReader(source)
                fields, rows = reader.fieldnames, list(reader)
            rows[0]["city"] = "Wrong city"
            with altered.open("w", newline="") as target:
                writer = csv.DictWriter(target, fieldnames=fields)
                writer.writeheader()
                writer.writerows(rows)
            with self.assertRaisesRegex(ValueError, "City/ID mismatch"):
                load_station_catalog(region_file=altered)

    def test_missing_and_duplicate_region_entries_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            altered = Path(directory) / "regions.csv"
            with REGION_FILE.open() as source:
                reader = csv.DictReader(source)
                fields, rows = reader.fieldnames, list(reader)
            for changed, message in ((rows[:-1], "cover exactly"), (rows + rows[:1], "Duplicate")):
                with altered.open("w", newline="") as target:
                    writer = csv.DictWriter(target, fieldnames=fields)
                    writer.writeheader()
                    writer.writerows(changed)
                with self.assertRaisesRegex(ValueError, message):
                    load_station_catalog(region_file=altered)

    def test_global_mode_preserves_original_city_pairing(self):
        settings = configured_run_list("global_reciprocal")
        original_pairs = [
            (1214, 1250), (1250, 1214), (1213, 1166), (1166, 1213),
            (1204, 1249), (1249, 1204), (1165, 1212), (1212, 1165),
            (1242, 1195), (1195, 1242), (1157, 1251), (1251, 1157),
            (1219, 1167), (1167, 1219), (1211, 1196), (1196, 1211),
            (1177, 1216), (1216, 1177), (1248, 1198), (1198, 1248)]
        actual = [(settings["station_catalog"][src]["original_local_id"] + 1156,
                   settings["station_catalog"][dst]["original_local_id"] + 1156)
                  for src, dst in settings["traffic_pairs"]]
        self.assertEqual(actual, original_pairs)
        self.assertTrue(settings["get_tcp_run_list"](False)[0]["name"].startswith(
            "starlink_550_random_reciprocal_tm_selected_"))

    def test_regional_configuration_uses_reduced_starlink_network(self):
        settings = configured_run_list("asia_americas_reciprocal")
        run = settings["get_tcp_run_list"](False)[0]
        self.assertEqual(run["satellite_network"],
                         settings["full_satellite_network_isls"])
        self.assertTrue(run["satellite_network"].startswith("starlink_550_selected_20cities_"))
        self.assertEqual(settings["num_ground_stations"], 20)
        self.assertTrue(run["name"].startswith("starlink_550_asia_americas_reciprocal_tm_selected_"))
        self.assertEqual(len(settings["traffic_pairs"]), 20)
        self.assertEqual(len(settings["traffic_pair_details"]), 20)
        with self.assertRaisesRegex(ValueError, "at most 52"):
            configured_run_list("asia_americas_reciprocal", flows=100)


if __name__ == "__main__":
    unittest.main()
