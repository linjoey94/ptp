from pathlib import Path
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from experiment_manifest import create_run_manifest, verify_inputs, sha256
from run_execution import run_experiment, V6_NS_LOG
from analysis_outputs import reserve_analysis_outputs, select_analysis, selected_analysis


class ExecutionTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="execution_test_")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.run, self.simulator = self.base / "run", self.base / "simulator"
        self.run.mkdir(); self.simulator.mkdir()
        (self.run / "config_ns3.properties").write_text('simulation_end_time_ns=1000000000\ntcp_flow_schedule_filename="schedule.csv"\n')
        (self.run / "schedule.csv").write_text('0,10,11,1000,0,,\n')

    def command(self, body):
        return [sys.executable, "-c", "from pathlib import Path; p=Path(__import__('sys').argv[1]); " + body, str(self.run)]

    def test_success_requires_exit_code_finished_marker_and_matching_results(self):
        create_run_manifest(self.run, {"seed": 123, "pairs": [[10, 11]]})
        command = self.command("(p/'logs_ns3/finished.txt').write_text('Yes'); (p/'logs_ns3/tcp_flows.csv').write_text('0,10,11,1000,0,1000000000,1000000000,1000,YES,\\n'); print('done')")
        result = run_experiment(self.run, self.simulator, command)
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["returncode"], 0)
        manifest = json.loads((self.run / "run_manifest.json").read_text())
        self.assertEqual(manifest["settings"]["seed"], 123)
        snapshot = self.run / "source_snapshot/prepared_config.properties"
        self.assertEqual(sha256(snapshot), manifest["input_sha256"]["config_ns3.properties"])

    def test_v6_logging_reaches_child_console_and_manifest(self):
        command = self.command(
            "(p/'logs_ns3/finished.txt').write_text('Yes'); "
            "(p/'logs_ns3/tcp_flows.csv').write_text('0,10,11,1000,0,1000000000,1000000000,1000,YES,\\n'); "
            "print(__import__('os').environ['NS_LOG']); "
            "print(__import__('os').environ['HARP_EXECUTION_TEST']); "
            "print('HarpV6Decision classification=NORMAL_LOSS', file=__import__('sys').stderr)")
        with patch.dict(os.environ, {"NS_LOG": "existing-setting", "HARP_EXECUTION_TEST": "preserved"}):
            result = run_experiment(self.run, self.simulator, command)
            self.assertEqual(os.environ['NS_LOG'], 'existing-setting')
        console = (self.run / 'logs_ns3/console.txt').read_text()
        self.assertIn(V6_NS_LOG, console)
        self.assertIn('preserved', console)
        self.assertIn('HarpV6Decision classification=NORMAL_LOSS', console)
        expected = {'NS_LOG': V6_NS_LOG}
        self.assertEqual(result['environment'], expected)
        manifest = json.loads((self.run / 'execution_manifest.json').read_text())
        self.assertEqual(manifest['environment'], expected)

    def test_nonzero_exit_is_failure_even_with_finished_marker(self):
        command = self.command("(p/'logs_ns3/finished.txt').write_text('Yes'); print('failure'); raise SystemExit(7)")
        with self.assertRaisesRegex(RuntimeError, "status 7"):
            run_experiment(self.run, self.simulator, command)
        result = json.loads((self.run / "execution_manifest.json").read_text())
        self.assertEqual((result["status"], result["returncode"]), ("failed", 7))
        self.assertIn("failure", (self.run / "logs_ns3/console.txt").read_text())

    def test_zero_exit_without_finished_marker_is_failure(self):
        with self.assertRaisesRegex(RuntimeError, "did not finish"):
            run_experiment(self.run, self.simulator, self.command("print('early exit')"))
        self.assertEqual(json.loads((self.run / "execution_manifest.json").read_text())["status"], "failed")

    def test_tampered_inputs_are_rejected_before_launch(self):
        create_run_manifest(self.run, {})
        (self.run / "schedule.csv").write_text('0,11,10,1000,0,,\n')
        with self.assertRaisesRegex(ValueError, "Inputs changed"):
            run_experiment(self.run, self.simulator, self.command("raise SystemExit('must not execute')"))
        self.assertFalse((self.run / "logs_ns3").exists())

    def test_result_endpoint_mismatch_is_failure(self):
        command = self.command("(p/'logs_ns3/finished.txt').write_text('Yes'); (p/'logs_ns3/tcp_flows.csv').write_text('0,11,10,1000,0,1000000000,1000000000,1000,YES,\\n')")
        with self.assertRaisesRegex(RuntimeError, "endpoints"):
            run_experiment(self.run, self.simulator, command)

    def test_interrupt_terminates_the_launched_process(self):
        command = self.command("print('ready', flush=True); __import__('time').sleep(60)")
        with patch("run_execution.print", side_effect=KeyboardInterrupt, create=True):
            with self.assertRaises(KeyboardInterrupt):
                run_experiment(self.run, self.simulator, command)
        manifest = json.loads((self.run / "execution_manifest.json").read_text())
        self.assertEqual(manifest["status"], "failed")
        self.assertLess(manifest["returncode"], 0)

    def test_changed_shared_network_state_is_rejected(self):
        network = self.base / "network"
        routes = network / "routes"
        routes.mkdir(parents=True)
        for name in ("description.txt", "ground_stations.txt", "gsl_interfaces_info.txt", "isls.txt", "tles.txt"):
            (network / name).write_text("original")
        for name in ("fstate_0.txt", "gsl_if_bandwidth_0.txt"):
            (routes / name).write_text("original")
        with (self.run / "config_ns3.properties").open("a") as target:
            target.write(f'satellite_network_dir="{network}"\nsatellite_network_routes_dir="{routes}"\ndynamic_state_update_interval_ns=1000000000\n')
        manifest = create_run_manifest(self.run, {})
        self.assertTrue(manifest["network_inputs"]["complete"])
        (routes / "fstate_0.txt").write_text("changed")
        with self.assertRaisesRegex(ValueError, "routing data changed"):
            verify_inputs(self.run)

    def test_repeat_analysis_preserves_old_outputs_and_selection(self):
        previous = Path.cwd()
        os.chdir(self.base)
        try:
            first = reserve_analysis_outputs("experiment_5")
            (first[0] / "keep.csv").write_text("old")
            select_analysis("experiment_5", *first)
            second = reserve_analysis_outputs("experiment_5")
            self.assertEqual(second[0].name, "experiment_5_analysis_1")
            self.assertEqual(selected_analysis("experiment_5"), first)
            select_analysis("experiment_5", *second)
            self.assertEqual(selected_analysis("experiment_5"), second)
            self.assertEqual((first[0] / "keep.csv").read_text(), "old")
        finally:
            os.chdir(previous)


if __name__ == "__main__":
    unittest.main()
