"""Exercise candidate generation, real selection, reuse and reduced run preparation."""
import ast
import contextlib
import csv
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
import network_environment as environment
import network_state_status as state
import traffic_pairing
import ensure_high_overlap_selection as ensure
import select_high_overlap_flows as selector
import satgen


class HighOverlapTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix='high_overlap_')
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / 'run_list.py').write_text((HERE / 'run_list.py').read_text())
        self.network = self.root / 'temp/gen_data' / environment.full_satellite_network_isls
        self.report = self.root / environment.selection_report_for(3, 1000)
        self.routes = self.network / 'dynamic_state_1000ms_for_3s'
        self.routes.mkdir(parents=True)
        for name in ('tles.txt', 'isls.txt', 'description.txt', 'ground_stations.txt', 'gsl_interfaces_info.txt'):
            (self.network / name).write_text('fixture')
        # All candidate city pairs share directed ISL 0 -> 1. Real selector and
        # validator replay these complete paths, with two legitimate empty deltas.
        catalog = environment.fixed_station_catalog
        lines = []
        for dst in catalog:
            lines.extend(f'{src},{dst},0,0,0\n' for src in catalog if src != dst)
            lines.extend((f'0,{dst},1,0,0\n', f'1,{dst},{dst},0,0\n'))
        for time in (0, 1000000000, 2000000000):
            (self.routes / f'fstate_{time}.txt').write_text(''.join(lines) if time == 0 else '')
            (self.routes / f'gsl_if_bandwidth_{time}.txt').write_text('fixture' if time == 0 else '')
        state.mark_complete(self.network, 3, 1000)
        for module in (ensure, selector, environment):
            item = patch.object(module, 'experiment_timing', return_value=(3, 1000))
            item.start()
            self.addCleanup(item.stop)

    def select(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return selector.select(self.root)

    def configuration(self):
        tree = ast.parse((HERE / 'run_list.py').read_text())
        for node in tree.body:
            if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
                if node.targets[0].id == 'simulation_end_time_s': node.value = ast.Constant(3)
                if node.targets[0].id == 'dynamic_state_update_interval_ms': node.value = ast.Constant(1000)
        ast.fix_missing_locations(tree)
        values = {'__file__': str(HERE / 'run_list.py'), '__name__': 'high_overlap_fixture'}
        with patch.object(traffic_pairing, 'HERE', self.root):
            exec(compile(tree, str(HERE / 'run_list.py'), 'exec'), values)
        return values

    def test_real_selector_validates_and_compacts_ten_nonreciprocal_flows(self):
        report = self.select()
        self.assertEqual(len(report['flows']), 10)
        self.assertTrue(all(row['shared_time_pct'] == 100 for row in report['flows']))
        config = self.configuration()
        self.assertEqual(config['num_flows'], 10)
        self.assertEqual(config['num_ground_stations'], 20)
        self.assertEqual(set(config['station_catalog']), set(range(1584, 1604)))
        self.assertEqual(config['full_satellite_network_isls'], environment.full_satellite_network_isls)
        self.assertEqual(
            [row['city'] for row in config['station_catalog'].values()],
            [row['city'] for row in environment.fixed_station_catalog.values()])
        self.assertEqual(
            [row['original_local_id'] for row in config['station_catalog'].values()],
            [row['original_local_id'] for row in environment.fixed_station_catalog.values()])
        pairs = config['traffic_pairs']
        self.assertEqual(len({node for pair in pairs for node in pair}), 20)
        self.assertFalse(any((dst, src) in pairs for src, dst in pairs))
        for index, (src, dst) in enumerate(pairs):
            regions = (config['station_catalog'][src]['region'], config['station_catalog'][dst]['region'])
            self.assertIn(regions[0], ('Asia', 'Oceania') if index < 5 else ('Americas',))
            self.assertIn(regions[1], ('Americas',) if index < 5 else ('Asia', 'Oceania'))
        self.assertEqual(config['get_tcp_run_list'](False)[0]['tcp_socket_type'], 'TcpCubic')
        self.assertEqual((config['isl_data_rate_megabit_per_s'], config['gsl_data_rate_megabit_per_s']), (200, 400))
        self.assertEqual((config['isl_queue_size_pkt'], config['gsl_queue_size_pkt']), (250, 250))
        self.assertEqual(config['flow_size_byte'], 1_000_000_000_000)

    def test_ensure_creates_selection_then_reuses_and_rejects_changed_routes(self):
        with contextlib.redirect_stdout(io.StringIO()), patch.object(ensure.subprocess, 'run') as generation:
            ensure.ensure_selection(self.root)
            generation.assert_not_called()
            original = self.report.read_bytes()
            with patch.object(selector, 'select', side_effect=AssertionError('must reuse')):
                ensure.ensure_selection(self.root)
            self.assertEqual(original, self.report.read_bytes())
            with (self.routes / 'fstate_1000000000.txt').open('a') as out:
                out.write('0,1584,1,0,0\n')
            with self.assertRaisesRegex(ValueError, 'does not match candidate routing'):
                ensure.ensure_selection(self.root)

    def test_incomplete_routes_do_not_produce_a_report(self):
        (self.routes / 'fstate_2000000000.txt').unlink()
        with self.assertRaisesRegex(ValueError, 'missing or incomplete'):
            self.select()
        self.assertFalse(self.report.exists())
        with patch.object(ensure.subprocess, 'run') as generate:
            with self.assertRaisesRegex(ValueError, 'remains incomplete'):
                ensure.ensure_selection(self.root)
            self.assertEqual(generate.call_args.args[0][-1], '--candidates')

    def test_wrong_environment_or_city_is_rejected(self):
        report = self.select()
        for field, value, message in [('duration_s', 9, 'duration'), ('num_satellites', 1156, 'satellite count')]:
            changed = json.loads(json.dumps(report))
            changed['route_validation'][field] = value
            self.report.write_text(json.dumps(changed))
            with self.assertRaisesRegex(ValueError, message): self.configuration()
        report['flows'][0]['source_city'] = 'wrong'
        self.report.write_text(json.dumps(report))
        with self.assertRaisesRegex(ValueError, 'city/catalog'): self.configuration()

    def test_candidates_generate_without_importing_route_dependent_run_list(self):
        with tempfile.TemporaryDirectory(prefix='high_overlap_candidates_') as directory:
            project = Path(directory)
            (project / 'paper').symlink_to(ROOT / 'paper', target_is_directory=True)
            experiment = project / 'integration' / 'experiment'
            experiment.mkdir(parents=True)
            script = experiment / 'step_1_generate_satellite_networks_state.py'
            script.write_text((HERE / script.name).read_text())
            def generate(output, threads, name, update, duration, *args):
                routes = Path(output) / name / f'dynamic_state_{update}ms_for_{duration}s'
                routes.mkdir(parents=True, exist_ok=True)
                for item in self.routes.glob('*.txt'):
                    shutil.copy2(item, routes / item.name)
            previous = Path.cwd()
            try:
                with patch.dict(sys.modules, {'run_list': None}), patch.object(sys, 'argv', [str(script), '--candidates']):
                    with patch.object(satgen, 'help_dynamic_state', side_effect=generate) as routing:
                        with contextlib.redirect_stdout(io.StringIO()):
                            runpy.run_path(str(script), run_name='__main__')
                    self.assertEqual(routing.call_args.args[3:5], (1000, 3))
                    network = experiment / 'temp/gen_data' / environment.full_satellite_network_isls
                    self.assertEqual(len(satgen.read_ground_stations_extended(str(network / 'ground_stations.txt'))), 20)
                    self.assertTrue(state.is_complete(network, 3, 1000))
                    with patch.object(satgen, 'help_dynamic_state', side_effect=AssertionError('must reuse')):
                        with contextlib.redirect_stdout(io.StringIO()):
                            runpy.run_path(str(script), run_name='__main__')
                    self.assertFalse((experiment / self.report.name).exists())
            finally:
                os.chdir(previous)

    def test_reduced_static_inputs_and_real_step_two_schedule(self):
        self.select()
        config = self.configuration()
        module = types.ModuleType('run_list')
        module.__dict__.update(config)
        with tempfile.TemporaryDirectory(prefix='high_overlap_generation_') as directory:
            project = Path(directory)
            (project / 'paper').symlink_to(ROOT / 'paper', target_is_directory=True)
            experiment = project / 'integration' / 'experiment'
            experiment.mkdir(parents=True)
            script = experiment / 'step_1_generate_satellite_networks_state.py'
            script.write_text((HERE / script.name).read_text())
            (experiment / 'templates').symlink_to(HERE / 'templates', target_is_directory=True)
            previous = Path.cwd()
            try:
                with patch.dict(sys.modules, {'run_list': module}), patch.object(sys, 'argv', [str(script)]):
                    with patch.object(satgen, 'help_dynamic_state') as routes, patch('network_state_status.mark_complete'):
                        with contextlib.redirect_stdout(io.StringIO()):
                            runpy.run_path(str(script), run_name='__main__')
                    network = experiment / 'temp/gen_data' / config['full_satellite_network_isls']
                    self.assertEqual(len(satgen.read_ground_stations_extended(str(network / 'ground_stations.txt'))), 20)
                    self.assertEqual(len(satgen.read_tles(str(network / 'tles.txt'))['satellites']), 1584)
                    with (network / 'ground_station_mapping.csv').open() as source:
                        mapping = list(csv.DictReader(source))
                    self.assertEqual([row['city'] for row in mapping],
                                     [row['city'] for row in environment.fixed_station_catalog.values()])
                    with (network / 'ground_stations.basic.txt').open() as source:
                        basic = list(csv.reader(source))
                    self.assertEqual([row[1] for row in basic], [row['city'] for row in mapping])
                    for item, station in zip(basic, environment.fixed_station_catalog.values()):
                        self.assertEqual(float(item[2]), station['latitude_deg'])
                        self.assertEqual(float(item[3]), station['longitude_deg'])
                    self.assertEqual(routes.call_args.args[3:5], (1000, 3))
                    with self.assertRaises(FileExistsError):
                        runpy.run_path(str(script), run_name='__main__')
                    with contextlib.redirect_stdout(io.StringIO()):
                        runpy.run_path(str(HERE / 'step_2_generate_runs.py'))
                    runs = list((experiment / 'temp/runs').iterdir())
                    self.assertEqual(len(runs), 1)
                    with (runs[0] / 'schedule.csv').open() as source:
                        schedule = list(csv.reader(source))
                    self.assertEqual([(int(row[1]), int(row[2])) for row in schedule], config['traffic_pairs'])
                    self.assertEqual(len(schedule), 10)
                    from experiment_manifest import verify_inputs
                    verify_inputs(runs[0])
                    fixed_snapshot = (runs[0] / 'source_snapshot/prepared'
                                      / HERE.relative_to(ROOT) / 'fixed_ground_stations.csv')
                    self.assertEqual(fixed_snapshot.read_bytes(), (HERE / 'fixed_ground_stations.csv').read_bytes())
                    from experiment_manifest import config_values
                    from run_selection import validate_run_inputs
                    values = config_values(runs[0])
                    self.assertEqual(values['tcp_socket_type'], 'TcpCubic')
                    self.assertIn('_with_TcpCubic_', runs[0].name)
                    self.assertEqual(
                        tuple(values[key] for key in ('isl_data_rate_megabit_per_s',
                                                     'gsl_data_rate_megabit_per_s',
                                                     'isl_max_queue_size_pkts',
                                                     'gsl_max_queue_size_pkts')),
                        ('200.0', '400.0', '250', '250'))
                    expected = {
                        'enable_harp_packet_marking': 'true',
                        'harp_mark_duration_ns': '250000000',
                        'harp_echo_duration_ns': '250000000',
                        'enable_link_queue_sampling': 'true',
                        'link_queue_sampling_interval_ns': '10000000',
                        'enable_link_queue_event_logging': 'true',
                        'enable_link_drop_logging': 'true',
                        'enable_gsl_random_loss': 'false',
                        'enable_isl_utilization_tracking': 'true',
                        'isl_utilization_tracking_interval_ns': '1000000000',
                    }
                    self.assertEqual({key: values[key] for key in expected}, expected)
                    self.assertFalse(any(key.startswith('gsl_random_loss_') for key in values))
                    config_path = runs[0] / 'config_ns3.properties'
                    original_config = config_path.read_text()
                    self.assertNotIn('[', original_config)
                    run = config['get_tcp_run_list'](False)[0]
                    validate_run_inputs(runs[0].name, run, config['traffic_pairs'],
                                        config['flow_size_byte'], config['flow_start_time_ns'])
                    for key, value in expected.items():
                        replacement = 'false' if value == 'true' else 'true' if value == 'false' else str(int(value) + 1)
                        config_path.write_text(original_config.replace(f'{key}={value}', f'{key}={replacement}'))
                        with self.assertRaisesRegex(ValueError, key):
                            validate_run_inputs(runs[0].name, run, config['traffic_pairs'],
                                                config['flow_size_byte'], config['flow_start_time_ns'])
                    config_path.write_text(original_config)
            finally:
                os.chdir(previous)


if __name__ == '__main__':
    unittest.main()
