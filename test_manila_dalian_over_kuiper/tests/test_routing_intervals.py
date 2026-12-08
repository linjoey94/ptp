"""Different routing intervals coexist without rewriting shared or old inputs."""
import contextlib
import io
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import network_environment as environment
import network_state_status as status
import satgen
from experiment_manifest import sha256


class RoutingIntervalsTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix='ptp_route_intervals_')
        self.addCleanup(directory.cleanup)
        previous = Path.cwd()
        os.chdir(directory.name)
        self.addCleanup(os.chdir, previous)
        self.module = runpy.run_path(str(HERE / 'step_1_generate_satellite_networks_state.py'))
        self.network = Path('temp/gen_data') / environment.full_satellite_network_isls

    def generate(self, duration=1, update=100, failure=False):
        def routing(output, threads, name, interval, seconds, *args):
            routes = Path(output) / name / f'dynamic_state_{interval}ms_for_{seconds}s'
            self.assertTrue(routes.is_dir())
            for time in range(0, seconds * 1000000000, interval * 1000000):
                (routes / f'fstate_{time}.txt').write_text('1584,1585,0,0,0\n' if time == 0 else '')
                if failure:
                    raise RuntimeError('routing interrupted')
                (routes / f'gsl_if_bandwidth_{time}.txt').write_text('1584,0,1\n' if time == 0 else '')
        with patch.dict(self.module['generate_network'].__globals__,
                        experiment_timing=lambda: (duration, update)):
            with patch.object(satgen, 'help_dynamic_state', side_effect=routing) as helper:
                with contextlib.redirect_stdout(io.StringIO()):
                    self.module['generate_network'](candidates=True)
        return helper

    def snapshot(self):
        return {path.relative_to(self.network): (sha256(path), path.stat().st_mtime_ns)
                for path in self.network.rglob('*') if path.is_file()}

    def assert_preserved(self, before):
        for relative, original in before.items():
            path = self.network / relative
            self.assertEqual((sha256(path), path.stat().st_mtime_ns), original, str(relative))

    def test_add_50ms_preserves_100ms_and_reuses_both(self):
        self.generate(update=100)
        before = self.snapshot()
        self.generate(update=50).assert_called_once()
        self.assert_preserved(before)
        self.assertTrue(status.is_complete(self.network, 1, 100))
        self.assertTrue(status.is_complete(self.network, 1, 50))
        both = self.snapshot()
        self.generate(update=100).assert_not_called()
        self.generate(update=50).assert_not_called()
        self.assertEqual(self.snapshot(), both)

    def test_add_duration_preserves_previous_duration_and_legacy_marker(self):
        self.generate(duration=1)
        before = self.snapshot()
        self.generate(duration=2)
        self.assert_preserved(before)
        self.assertTrue(status.is_complete(self.network, 1, 100))
        self.assertTrue(status.is_complete(self.network, 2, 100))

    def test_incomplete_requested_interval_is_not_overwritten(self):
        self.generate()
        routes = self.network / 'dynamic_state_50ms_for_1s'
        routes.mkdir()
        (routes / 'fstate_0.txt').write_text('preserve incomplete data')
        before = self.snapshot()
        with self.assertRaisesRegex(FileExistsError, 'Requested routing exists but is incomplete'):
            self.generate(update=50)
        self.assertEqual(self.snapshot(), before)

    def test_changed_or_missing_static_input_prevents_new_interval(self):
        self.generate()
        description = self.network / 'description.txt'
        description.write_text('different topology')
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, 'description.txt'):
            self.generate(update=50)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse((self.network / 'dynamic_state_50ms_for_1s').exists())
        description.unlink()
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, 'description.txt'):
            self.generate(update=50)
        self.assertEqual(self.snapshot(), before)

    def test_failed_new_interval_keeps_old_complete_and_refuses_retry(self):
        self.generate()
        before = self.snapshot()
        with self.assertRaisesRegex(RuntimeError, 'routing interrupted'):
            self.generate(update=50, failure=True)
        self.assert_preserved(before)
        self.assertTrue(status.is_complete(self.network, 1, 100))
        self.assertFalse(status.is_complete(self.network, 1, 50))
        partial = self.snapshot()
        with self.assertRaises(FileExistsError):
            self.generate(update=50)
        self.assertEqual(self.snapshot(), partial)

    def test_legacy_root_marker_still_works_after_adding_interval(self):
        self.generate()
        (self.network / 'dynamic_state_100ms_for_1s/network_state_complete.json').unlink()
        self.assertTrue(status.is_complete(self.network, 1, 100))
        before = self.snapshot()
        self.generate(update=50)
        self.assert_preserved(before)
        self.assertTrue(status.is_complete(self.network, 1, 100))
        self.assertTrue(status.is_complete(self.network, 1, 50))


if __name__ == '__main__':
    unittest.main()
