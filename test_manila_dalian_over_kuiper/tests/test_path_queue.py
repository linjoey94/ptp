"""Run with: ../../env/bin/python -m unittest discover -s tests -v"""
import csv
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from path_queue_analysis import generate_path_queues


class PathQueueTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="path_queue_test_")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.run, self.data, self.routes = (self.base / name for name in ("run", "data", "routes"))
        self.logs = self.run / "logs_ns3"
        for path in (self.logs, self.routes):
            path.mkdir(parents=True)
        (self.run / "config_ns3.properties").write_text(
            'simulation_end_time_ns=30000000\ndynamic_state_update_interval_ns=10000000\n')
        (self.run / "schedule.csv").write_text('0,10,11,1000000000000,0,,\n1,11,10,1000000000000,0,,\n')
        # IPv4 interface IDs intentionally differ from NetDevice IDs.
        self.mapping = [(10, 4, 1, -1), (11, 5, 1, -1), (0, 8, 3, -1),
                        (1, 6, 2, -1), (1, 7, 4, 2), (2, 9, 2, -1)]
        with (self.logs / "queue_interfaces.csv").open("w", newline="") as output:
            writer = csv.writer(output)
            writer.writerow(["node", "device", "ipv4_interface", "peer_node", "type", "capacity_packets"])
            writer.writerows([(*row, "device", 100) for row in self.mapping])
        self.metadata = dict(interval_ns=10000000, duration_ns=30000000,
                             interface_count=len(self.mapping), complete=True)
        (self.logs / "link_queue_samples.json").write_text(json.dumps(self.metadata))
        initial = [7, 2, 5, 9, 4, 6]
        final = [1, 2, 3, 9, 4, 6]
        self.samples = [[0, node, dev, ip, q] for (node, dev, ip, _), q in zip(self.mapping, initial)]
        self.samples += [[10000000, 10, 4, 1, 0], [10000000, 0, 8, 3, 3], [20000000, 10, 4, 1, 1]]
        self.samples += [[30000000, node, dev, ip, q] for (node, dev, ip, _), q in zip(self.mapping, final)]
        self.write_samples()
        # Two GSL hops initially; handover at 10 ms; ISL path at 20 ms.
        (self.routes / "fstate_0.txt").write_text(
            '10,11,0,0,2\n0,11,11,2,0\n11,10,0,0,2\n0,10,10,2,0\n')
        (self.routes / "fstate_10000000.txt").write_text('10,11,1,0,1\n1,11,11,1,0\n')
        (self.routes / "fstate_20000000.txt").write_text('1,11,2,3,1\n2,11,11,1,0\n')

    def write_samples(self):
        with (self.logs / "link_queue_samples.csv").open("w", newline="") as output:
            writer = csv.writer(output)
            writer.writerow(["time_ns", "node", "device", "ipv4_interface", "packets"])
            writer.writerows(self.samples)

    def analyze(self):
        return generate_path_queues(self.run, self.data, self.routes)

    def records(self, flow=0):
        with (self.data / f"tcp_flow_{flow}_path_queue.csv").open() as source:
            return list(csv.DictReader(source))

    def test_forward_reverse_shared_gsl_handover_and_interface_mapping(self):
        status = self.analyze()
        self.assertTrue(status["available"])
        self.assertEqual(status["samples_per_flow"], 4)
        rows = self.records()
        self.assertEqual([int(row["forward_max_packets"]) for row in rows], [7, 9, 6, 6])
        self.assertEqual([int(row["forward_sum_packets"]) for row in rows], [12, 9, 11, 11])
        self.assertEqual([int(row["reverse_max_packets"]) for row in rows], [5, 3, 3, 3])
        reverse = self.records(1)
        self.assertEqual([r["forward_max_packets"] for r in reverse], [r["reverse_max_packets"] for r in rows])
        self.assertEqual(rows[1]["forward_max_device"], "6")
        self.assertEqual(rows[2]["forward_hops"], "3")
        with (self.data / "flow_path_queue_segments.csv").open() as source:
            segments = list(csv.DictReader(source))
        self.assertTrue(any(row["start_ns"] == "20000000" and row["from_node"] == "1"
                            and row["next_node"] == "2" for row in segments))

    def test_unreachable_route_is_missing_not_zero_or_global(self):
        (self.routes / "fstate_20000000.txt").write_text('10,11,-1,-1,-1\n')
        self.analyze()
        row = self.records()[2]
        self.assertEqual(row["forward_available"], "False")
        self.assertEqual(row["forward_max_packets"], "")

    def test_missing_old_logs_explicitly_unavailable(self):
        (self.logs / "link_queue_samples.csv").unlink()
        (self.logs / "queue_size.csv").write_text('Time,QueueSize\n0,9999\n')
        self.assertFalse(self.analyze()["available"])
        self.assertFalse((self.data / "tcp_flow_0_path_queue.csv").exists())

    def test_truncated_final_snapshot_rejected(self):
        self.samples.pop()
        self.write_samples()
        with self.assertRaisesRegex(ValueError, "Truncated"):
            self.analyze()

    def test_incomplete_initial_snapshot_rejected(self):
        self.samples.pop(0)
        self.write_samples()
        with self.assertRaisesRegex(ValueError, "initial"):
            self.analyze()

    def test_wrong_peer_rejected(self):
        (self.routes / "fstate_20000000.txt").write_text('1,11,0,3,2\n')
        with self.assertRaisesRegex(ValueError, "ISL mapping"):
            self.analyze()

    def test_sparse_unchanged_samples_carried_forward(self):
        self.samples = [row for row in self.samples if row[0] != 10000000]
        self.write_samples()
        self.analyze()
        self.assertEqual(self.records()[1]["forward_sum_packets"], "16")


if __name__ == "__main__":
    unittest.main()
