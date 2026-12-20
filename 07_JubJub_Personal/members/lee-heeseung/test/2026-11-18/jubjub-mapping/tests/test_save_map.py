"""Offline export tests: no ROS installation or robot is required."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from jubjub_mapping.save_map import main


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.args = ['--output-dir', str(self.root), '--name', 'room-01']
        self.destination = self.root / 'room-01'

    def export_files(self, command, **kwargs):
        self.assertTrue(kwargs['check'])
        self.assertGreater(kwargs['timeout'], 15)
        prefix = Path(command[command.index('-f') + 1])
        prefix.with_suffix('.pgm').write_bytes(b'P5\n2 2\n255\n\x00\xff\xff\x00')
        # Nav2 may write an absolute image filename: export must remain movable.
        prefix.with_suffix('.yaml').write_text(
            f'image: {json.dumps(str(prefix.with_suffix(".pgm")))}\n'
            'resolution: 0.05\norigin: [0.0, 0.0, 0.0]\n'
            'negate: 0\noccupied_thresh: 0.65\nfree_thresh: 0.25\n',
            encoding='utf-8')

    @patch('jubjub_mapping.save_map.subprocess.run')
    def test_dry_run_has_no_side_effects(self, run):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(self.args + ['--dry-run']), 0)
        run.assert_not_called()
        self.assertFalse(self.destination.exists())

    @patch('jubjub_mapping.save_map.subprocess.run')
    def test_success_checks_and_records_portable_map(self, run):
        run.side_effect = self.export_files
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(self.args + ['--map-topic', '/robot1/map']), 0)
        self.assertIn('/robot1/map', run.call_args.args[0])
        import yaml
        data = yaml.safe_load((self.destination / 'map.yaml').read_text())
        self.assertEqual(data['image'], 'map.pgm')
        manifest = json.loads((self.destination / 'session.json').read_text())
        self.assertEqual(manifest['map_topic'], '/robot1/map')

    @patch('jubjub_mapping.save_map.subprocess.run')
    def test_existing_map_is_never_overwritten(self, run):
        self.destination.mkdir()
        marker = self.destination / 'keep.txt'
        marker.write_text('existing map')
        with redirect_stderr(io.StringIO()):
            self.assertEqual(main(self.args), 1)
        run.assert_not_called()
        self.assertEqual(marker.read_text(), 'existing map')

    @patch('jubjub_mapping.save_map.subprocess.run')
    def test_failed_missing_and_malformed_exports_have_no_success_marker(self, run):
        def malformed(*args, **kwargs):
            (self.destination / 'map.yaml').write_text('image: [invalid')

        def missing_image(*args, **kwargs):
            (self.destination / 'map.yaml').write_text(
                'image: absent.pgm\nresolution: 0.05\norigin: [0, 0, 0]\n')

        cases = [subprocess.CalledProcessError(1, 'map_saver_cli'),
                 subprocess.TimeoutExpired('map_saver_cli', 45),
                 FileNotFoundError('ros2'), lambda *a, **k: None,
                 malformed, missing_image]
        for index, effect in enumerate(cases):
            with self.subTest(effect=effect):
                self.destination = self.root / f'failure-{index}'
                run.side_effect = effect
                with redirect_stderr(io.StringIO()):
                    self.assertEqual(main(['--output-dir', str(self.root),
                                           '--name', self.destination.name]), 1)
                self.assertFalse((self.destination / 'session.json').exists())

    def test_invalid_name_and_timeout_are_rejected_before_writes(self):
        for extra in [['--name', '../escape'], ['--timeout', 'nan'],
                      ['--timeout', '-1'], ['--map-topic', 'map']]:
            with self.subTest(extra=extra), redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as error:
                    main(self.args + extra)
                self.assertEqual(error.exception.code, 2)
        self.assertEqual(list(self.root.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
