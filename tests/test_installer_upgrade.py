"""Side-by-side upgrades without replacing shortcuts or configuring models."""
import hashlib
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from installer import engine, system_info


class UpgradeTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name).resolve() / '한글 사용자'
        self.roots = system_info.directories(home, home/'Local', home/'Docs', home/'Desktop')
        self.app = self.roots['desk']
        self.old = self.app.parent / '2.0.0'
        self.previous = self.app.parent / '2.1.0'
        self.desktop = self.roots['desktop']
        self.desktop.mkdir(parents=True)
        self.launchers = {'Model Desk': 'Start.cmd', 'Model Desk Terminal': 'Terminal.cmd'}

    @staticmethod
    def shell_link(path, target=None):
        if target is None:
            return path.read_text(encoding='utf-8')
        path.write_text(str(target), encoding='utf-8')

    def setup_launchers(self, folder):
        folder.mkdir(parents=True)
        for cmd in self.launchers.values():
            (folder / cmd).write_text(folder.name, encoding='utf-8')

    def links(self):
        return {p.stem: self.shell_link(p) for p in self.desktop.glob('*.lnk')}

    def install_links(self, selected=('desk',)):
        with patch.object(system_info, '_shell_link', side_effect=self.shell_link):
            return system_info._windows_shortcuts(self.roots, selected)

    def test_fresh_install_uses_standard_names_on_first_and_second_run(self):
        self.setup_launchers(self.app)
        self.assertEqual(self.app, self.roots['local'] / 'Programs/ModelDesk/2.2.0')
        self.assertEqual(engine.TITLES['desk'], 'Model Desk 2.2')
        self.assertEqual(engine.EXPANDED['ModelDesk-windows-x64.zip'], 650)
        self.assertEqual(self.install_links([]), [])
        self.assertFalse(self.links())
        for _ in range(2):
            self.assertEqual(self.install_links(), [])
            self.assertEqual(self.links(), {n: str(self.app/c) for n, c in self.launchers.items()})

    def test_partial_old_install_only_adds_numbered_link_where_needed(self):
        self.setup_launchers(self.app)
        self.setup_launchers(self.old)
        self.shell_link(self.desktop/'Model Desk.lnk', self.old/'Start.cmd')
        notices = self.install_links()
        self.assertEqual(len(notices), 1)
        self.assertIn('Model Desk 2.2', notices[0])
        self.assertFalse(self.install_links())
        self.assertEqual(self.links(), {
            'Model Desk': str(self.old/'Start.cmd'),
            'Model Desk 2.2': str(self.app/'Start.cmd'),
            'Model Desk Terminal': str(self.app/'Terminal.cmd'),
        })
        # Removing the obsolete link should not create two launchers for 2.2.
        (self.desktop/'Model Desk.lnk').unlink()
        self.assertFalse(self.install_links())
        self.assertNotIn('Model Desk', self.links())

    def test_upgrade_from_21_preserves_both_original_links(self):
        self.setup_launchers(self.app)
        self.setup_launchers(self.previous)
        for name, cmd in self.launchers.items():
            self.shell_link(self.desktop/(name+'.lnk'), self.previous/cmd)
        expected = self.links()
        expected.update({name+' 2.2': str(self.app/cmd) for name, cmd in self.launchers.items()})
        self.assertEqual(len(self.install_links()), 2)
        self.assertEqual(self.links(), expected)
        self.assertFalse(self.install_links())
        self.assertEqual(self.links(), expected)

    def test_old_link_survives_even_if_previous_folder_was_removed(self):
        self.setup_launchers(self.app)
        self.shell_link(self.desktop/'Model Desk.lnk', self.previous/'Start.cmd')
        self.assertEqual(len(self.install_links()), 1)
        self.assertEqual(self.links()['Model Desk'], str(self.previous/'Start.cmd'))
        self.assertEqual(self.links()['Model Desk 2.2'], str(self.app/'Start.cmd'))

    def test_custom_links_never_replaced(self):
        self.setup_launchers(self.app)
        self.setup_launchers(self.old)
        for name in ['Model Desk', 'Model Desk 2.2', 'Model Desk Terminal',
                     'Model Desk Terminal 2.2', 'Other']:
            self.shell_link(self.desktop/(name+'.lnk'), Path('custom')/name)
        before = self.links()
        notices = self.install_links()
        self.assertEqual(before, self.links())
        self.assertTrue(any(str(self.app/'Start.cmd') in line for line in notices))

    def test_cached_desk_only_upgrade_preserves_models_and_logs_shortcut_guidance(self):
        self.setup_launchers(self.old)
        self.setup_launchers(self.previous)
        for name, cmd in self.launchers.items():
            self.shell_link(self.desktop/(name+'.lnk'), self.old/cmd)
            self.shell_link(self.desktop/(name+' 2.1.lnk'), self.previous/cmd)
        protected = [self.roots[k]/'settings.json' for k in ('fast', 'glimmer', 'atomic')]
        for item in protected:
            item.parent.mkdir(parents=True)
            item.write_bytes(b'custom')
        # Minimal offline fixture. Reuse production cache validation and extraction.
        payload = self.roots['home']/'fixtures'
        for key, spec in engine.VERSIONS.items():
            if key == 'desk':
                continue
            folder = payload / spec['repo']
            folder.mkdir(parents=True)
            archives = [] if key != 'qwen' else [dict(asset='qwen4-gufo-8060s-runtime.zip',
                                                       target_root='atomic',sha256='a'*64,size=1)]
            manifest = dict(repo='Ulsancl/'+spec['repo'], tag=spec['tag'], archives=archives, files=[])
            (folder/'release-manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
        blob = io.BytesIO()
        with ZipFile(blob, 'w') as z:
            for filename in ('Start.cmd','Terminal.cmd','center.py','desk_cli.py','static/index.html',
                             'runtime/python.exe','runtime/node/node.exe','runtime/uv/uv.exe',
                             'search_worker.py','runtime/search/searx/__init__.py'):
                z.writestr('ModelDesk/'+filename, b'2.2.0')
        data = blob.getvalue()
        spec = dict(engine.VERSIONS['desk'], size=len(data), sha256=hashlib.sha256(data).hexdigest())
        cache = self.roots['cache']/'packages'/spec['sha256']
        cache.parent.mkdir(parents=True)
        cache.write_bytes(data)
        with (patch.dict(engine.VERSIONS, desk=spec),
              patch.object(system_info, 'platform_errors', return_value=[]),
              patch.object(system_info, 'volume_error', return_value=''),
              patch.object(engine.shutil, 'disk_usage') as disk,
              patch.object(engine.configure, 'configure') as configure,
              patch.object(system_info, 'shortcuts', side_effect=system_info._windows_shortcuts),
              patch.object(system_info, '_shell_link', side_effect=self.shell_link)):
            disk.return_value.free = 1024 * engine.GIB
            app = engine.Engine(self.roots, payload)
            self.assertEqual(app.plan(['desk'])['download'], 0)
            first = app.install(['desk'], lambda event: None, Event())
            self.assertEqual(len(first), 2)
            self.assertFalse(app.install(['desk'], lambda event: None, Event()))
            configure.assert_not_called()
        for name, cmd in self.launchers.items():
            self.assertEqual(self.links()[name], str(self.old/cmd))
            self.assertEqual(self.links()[name+' 2.1'], str(self.previous/cmd))
            self.assertEqual((self.previous/cmd).read_bytes(), b'2.1.0')
            self.assertEqual(self.links()[name+' 2.2'], str(self.app/cmd))
            self.assertIn(name+' 2.2', app.log.read_text(encoding='utf-8'))
            self.assertEqual((self.old/cmd).read_bytes(), b'2.0.0')
        self.assertEqual(len(self.links()), 6)
        for rel in ('search_worker.py', 'runtime/search/searx/__init__.py'):
            with self.subTest(rel=rel):
                path = self.app / rel
                self.assertEqual(path.read_bytes(), b'2.2.0')
                path.unlink()
                with self.assertRaises(ValueError) as problem:
                    engine.verify_desk(self.app)
                self.assertIn(rel, str(problem.exception))
                path.touch()
                with self.assertRaises(ValueError):
                    engine.verify_desk(self.app)
                path.write_bytes(b'2.2.0')
        self.assertTrue(all(item.read_bytes() == b'custom' for item in protected))

    @unittest.skipUnless(os.name == 'nt', 'Native Windows shell link round trip')
    def test_native_old_and_new_shortcuts(self):
        self.setup_launchers(self.app)
        self.setup_launchers(self.old)
        self.setup_launchers(self.previous)
        for name, cmd in self.launchers.items():
            system_info._new_link(self.desktop/(name+'.lnk'), self.old/cmd)
            system_info._new_link(self.desktop/(name+' 2.1.lnk'), self.previous/cmd)
        self.assertEqual(len(system_info.shortcuts(self.roots, ['desk'])), 2)
        self.assertFalse(system_info.shortcuts(self.roots, ['desk']))
        for name, cmd in self.launchers.items():
            self.assertTrue(system_info._current_link(self.desktop/(name+'.lnk'), self.old/cmd))
            self.assertTrue(system_info._current_link(self.desktop/(name+' 2.1.lnk'), self.previous/cmd))
            self.assertTrue(system_info._current_link(self.desktop/(name+' 2.2.lnk'), self.app/cmd))


if __name__ == '__main__':
    unittest.main()
