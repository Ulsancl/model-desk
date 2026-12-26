"""Exercise offline ZIP handling and installer planning without touching user folders."""
from itertools import combinations
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch
from zipfile import ZipFile, ZipInfo

from installer import archives, engine, system_info, transfer


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.archive = root / 'input.zip'
        self.target = root / '설치 폴더'
        self.cancel = Event()

    def write(self, *items):
        with ZipFile(self.archive, 'w') as z:
            for name, data in items:
                z.writestr(name, data)

    def unpack(self, report=lambda i, n: None, **kwargs):
        archives.unpack(self.archive, self.target, self.cancel, report, **kwargs)

    def test_traversal_or_duplicate_rejected_before_first_write(self):
        for bad in ('../escape', r'folder\..\escape', '/absolute', 'D:/system',
                    'stream:ads', 'aux.txt', 'bad.', 'FIRST.TXT'):
            with self.subTest(name=bad):
                self.write(('first.txt', b'first'), (bad, b'bad'))
                with self.assertRaises(ValueError):
                    self.unpack()
                self.assertFalse((self.target / 'first.txt').exists())
                self.assertFalse((self.target.parent / 'escape').exists())

    def test_strip_and_limit(self):
        self.write(('Desk/bin/file', b'123'))
        for options in (dict(strip='Wrong/'), dict(strip='Desk/', max_bytes=2)):
            with self.assertRaises(ValueError):
                self.unpack(**options)
        self.unpack(strip='Desk/', max_bytes=3)
        self.assertEqual((self.target / 'bin/file').read_bytes(), b'123')

    def test_reject_archived_link(self):
        link = ZipInfo('link')
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        self.write((link, b'../escape'))
        with self.assertRaises(ValueError):
            self.unpack()

    def test_identical_file_reused_and_user_edits_preserved(self):
        self.write(('file.txt', b'first'))
        self.unpack()
        file = self.target / 'file.txt'
        before = file.stat()
        self.unpack()
        self.assertTrue(os.path.samestat(before, file.stat()))
        for value in (b'other', b'longer content'):
            file.write_bytes(value)
            with self.assertRaises(ValueError):
                self.unpack()
            self.assertEqual(file.read_bytes(), value)

    def test_pause_cleans_temporary_file_and_allows_restart(self):
        self.write(('first', b'a'), ('second', b'b'))

        def pause(i, n):
            if i == n:
                self.cancel.set()

        with self.assertRaises(InterruptedError):
            self.unpack(pause)
        self.assertEqual(list(self.target.iterdir()), [self.target / 'first'])
        self.cancel.clear()
        self.unpack()
        self.assertEqual((self.target / 'second').read_bytes(), b'b')


class EngineTests(unittest.TestCase):
    def setUp(self):
        payload = Path(os.environ.get('MODELDESK_SETUP_SOURCES') or engine.sources_root())
        if not all((payload / v['repo'] / 'release-manifest.json').is_file()
                   for k, v in engine.VERSIONS.items() if k != 'desk'):
            self.skipTest('Run installer/build.py --prepare-only to stage release manifests')
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name).resolve()
        roots = system_info.directories(home, home / 'Local', home / 'Docs', home / 'Desktop')
        self.app = engine.Engine(roots, payload)
        self.mock(system_info, 'platform_errors', side_effect=list)
        self.volume = self.mock(system_info, 'volume_error', return_value=None)
        self.disk = self.mock(engine.shutil, 'disk_usage')
        self.disk.return_value.free = 1024 * engine.GIB
        self.fetch = self.mock(transfer, 'fetch_file')

    def mock(self, obj, attr, **kwargs):
        handle = patch.object(obj, attr, **kwargs)
        self.addCleanup(handle.stop)
        return handle.start()

    def test_only_selected_models_weights_requested(self):
        # Keep actual planning, iteration and fetch calls, skipping installation side effects.
        self.mock(engine, 'verify_desk')
        self.mock(self.app, '_shared_runtime')
        self.mock(engine.configure, 'configure', return_value=[])
        self.mock(engine.configure, 'verify')
        self.mock(system_info, 'shortcuts', return_value=[])

        def markers(path, dest, *args, **kwargs):
            for items in self.app.index.values():
                for item in items:
                    if item.path == path and item.spec.get('check_file'):
                        marker = dest / item.spec['check_file']
                        marker.parent.mkdir(exist_ok=True, parents=True)
                        marker.touch()

        self.mock(engine, 'unpack', side_effect=markers)
        keys = ['qwen', 'mistral', 'glimmer']
        weights = {key: {i.path for i in self.app.index[key] if not i.unpack_to}
                   for key in keys}
        self.assertTrue(all(weights.values()))
        for n in range(len(keys) + 1):
            for models in combinations(keys, n):
                with self.subTest(selected=models):
                    self.fetch.reset_mock()
                    self.app.install(['desk', *models], lambda event: None, Event())
                    actual = [call.args[2] for call in self.fetch.call_args_list]
                    expected = set().union(*(weights[key] for key in models))
                    self.assertCountEqual([p for p in actual if p.suffix.lower() == '.gguf'], expected)

    def test_insufficient_space_or_invalid_selection_stops_before_network(self):
        for selected in (['qwen'], ['desk', 'unknown']):
            with self.assertRaises(ValueError):
                self.app.install(selected, lambda event: None, Event())
        self.disk.return_value.free = 0
        plan = self.app.plan(['desk', 'qwen'])
        self.assertTrue(plan['errors'])
        self.assertTrue(plan['disks'])
        with self.assertRaises(ValueError):
            self.app.install(['desk', 'qwen'], lambda event: None, Event())
        self.assertFalse(self.app.ready)
        self.fetch.assert_not_called()

    def test_unsupported_volume_blocks_install(self):
        self.volume.return_value = 'NTFS required'
        with self.assertRaisesRegex(ValueError, 'NTFS required'):
            self.app.install(['desk', 'glimmer'], lambda event: None, Event())
        self.disk.assert_not_called()
        self.fetch.assert_not_called()

    def test_partial_download_reduces_remaining_bytes(self):
        choices = ['desk', 'mistral']
        before = self.app.plan(choices)
        self.assertFalse(before['errors'])
        weight = next(i for i in self.app.index['mistral'] if not i.unpack_to)
        part = transfer.partial_path(weight.path)
        part.parent.mkdir(parents=True, exist_ok=True)
        part.write_bytes(b'partial')
        after = self.app.plan(choices)
        self.assertFalse(after['errors'])
        self.assertEqual(before['download'] - after['download'], part.stat().st_size)
        part.rename(weight.path)
        self.assertTrue(self.app.plan(choices)['errors'])
        self.fetch.assert_not_called()


if __name__ == '__main__':
    unittest.main()
