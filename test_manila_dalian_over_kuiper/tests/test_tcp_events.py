from pathlib import Path
import csv
import json
import sys
import tempfile
import unittest

import matplotlib
matplotlib.use("Agg")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tcp_event_analysis import EVENT_COLUMNS, DROP_COLUMNS, generate_event_analysis, validate_event_outputs


class EventTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="tcp_event_test_")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.run, self.data, self.pdf = (self.base / name for name in ("run", "data", "pdf"))
        self.logs = self.run / "logs_ns3"
        self.logs.mkdir(parents=True)
        (self.run / "schedule.csv").write_text("0,10,11,1000,0,,\n1,11,10,1000,0,,\n")
        (self.logs / "link_interfaces.csv").write_text("node,device,peer_node,type,ipv4\n5,1,6,ISL,10.1.0.1\n")
        self.write_events(0, [self.event(0, "connection_established"), self.event(0, "data_rto"),
                              self.event(0, "retransmission"), self.event(0, "retransmission")])
        self.write_events(1, [self.event(1, "connection_established")])
        self.write_drops([
            self.drop("10.0.0.1", 4000, "10.0.0.2", 1024),
            self.drop("10.0.0.2", 1024, "10.0.0.1", 4000, device=-1),
            self.drop("10.0.0.2", 4000, "10.0.0.1", 1024),
            self.drop("10.0.0.9", 1234, "10.0.0.8", 1024),
        ])

    def event(self, flow, kind):
        local, peer = ("10.0.0.1", "10.0.0.2") if flow == 0 else ("10.0.0.2", "10.0.0.1")
        return dict(zip(EVENT_COLUMNS, [1000000000, flow, kind, 1, 1380 if kind == "retransmission" else 0,
                    1000000000 if kind == "data_rto" else -1, 13800, -1, local, 4000, peer, 1024]))

    def drop(self, src, sport, dst, dport, device=1):
        return dict(zip(DROP_COLUMNS, [1000000000, 5, 6 if device == 1 else -1, device,
                    "device_queue" if device == 1 else "traffic_control", "drop", 100, -1, 50,
                    src, dst, 6, sport, dport, 1, 1, 16, 100]))

    def write_events(self, flow, rows):
        with (self.logs / f"tcp_flow_{flow}_events.csv").open("w", newline="") as target:
            writer = csv.DictWriter(target, fieldnames=EVENT_COLUMNS)
            writer.writeheader(); writer.writerows(rows)

    def write_drops(self, rows):
        with (self.logs / "link_drops.csv").open("w", newline="") as target:
            writer = csv.DictWriter(target, fieldnames=DROP_COLUMNS)
            writer.writeheader(); writer.writerows(rows)

    def analyze(self):
        generate_event_analysis(self.run, self.data, self.pdf)
        validate_event_outputs(self.run, self.data)

    def rows(self, name):
        with (self.data / name).open() as source:
            return list(csv.DictReader(source))

    def test_rto_repeated_retransmissions_and_zero_vs_missing(self):
        self.analyze()
        rows = self.rows("tcp_event_summary.csv")
        self.assertEqual(rows[0]["rto_events"], "1")
        self.assertEqual(rows[0]["retransmission_events"], "2")
        self.assertEqual(rows[0]["retransmitted_payload_bytes"], "2760")
        self.assertEqual(rows[1]["retransmission_events"], "0")
        (self.logs / "tcp_flow_1_events.csv").unlink()
        self.analyze()
        self.assertEqual(self.rows("tcp_event_summary.csv")[1]["tcp_event_log_available"], "False")
        self.assertEqual(self.rows("tcp_event_summary.csv")[1]["rto_events"], "")

    def test_reciprocal_data_is_not_the_same_as_reverse_ack(self):
        self.analyze()
        drops = self.rows("flow_drop_events.csv")
        self.assertEqual([(r["flow_id"], r["flow_direction"]) for r in drops[:3]],
                         [("0", "forward"), ("0", "reverse"), ("1", "forward")])
        self.assertEqual(drops[1]["interface_match"], "unknown")
        self.assertEqual(drops[1]["device"], "-1")
        self.assertEqual(drops[3]["flow_match"], "unknown")
        self.assertEqual(drops[3]["flow_id"], "")

    def test_ambiguous_tuple_is_not_guessed(self):
        row = self.event(0, "connection_established")
        row["flow_id"] = 1
        self.write_events(1, [row])
        self.analyze()
        drop = self.rows("flow_drop_events.csv")[0]
        self.assertEqual(drop["flow_match"], "ambiguous")
        self.assertEqual(drop["flow_id"], "")

    def test_missing_drop_log_does_not_mean_zero_drops(self):
        (self.logs / "link_drops.csv").unlink()
        self.analyze()
        row = self.rows("flow_drop_summary.csv")[0]
        self.assertEqual(row["drop_log_available"], "False")
        self.assertEqual(row["forward_drop_observations"], "")

    def test_modified_derived_counts_fail_validation(self):
        self.analyze()
        path = self.data / "tcp_event_summary.csv"
        rows = self.rows(path.name)
        rows[0]["rto_events"] = "99"
        with path.open("w", newline="") as target:
            writer = csv.DictWriter(target, fieldnames=rows[0])
            writer.writeheader(); writer.writerows(rows)
        with self.assertRaises(ValueError):
            validate_event_outputs(self.run, self.data)


if __name__ == "__main__":
    unittest.main()
