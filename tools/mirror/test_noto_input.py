#!/usr/bin/env python3
"""Source-only controls for the authenticated shared Linux font input."""
import copy
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from email.message import Message
import hashlib
from io import BytesIO
import json
import stat
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import urllib.request
from urllib.response import addinfourl

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mirror_package as mp
import noto_input as noto
import platform_closures

REPO = Path(__file__).resolve().parents[2]


class CacheTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.deps = Path(self.temporary.name)
        self.data = b'small cache fault fixture'
        self.patch = mock.patch.dict(noto.LOCK, size=len(self.data),
                                     sha256=hashlib.sha256(self.data).hexdigest())
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def download(self, url, destination, *, opener):
        self.assertEqual(url, noto.LOCK['url'])
        destination.write_bytes(self.data)

    def test_explicit_prepare_and_offline_cache_positive(self):
        with mock.patch.object(noto, 'download_with_retry', side_effect=self.download) as network:
            path = noto.prepare(self.deps)
            network.assert_called_once()
        with mock.patch.object(noto, 'download_with_retry', side_effect=AssertionError('network')):
            self.assertEqual(noto.prepare(self.deps), path)
            self.assertEqual(noto.read(self.deps), self.data)

    def test_absent_and_corrupt_cache_never_fetch(self):
        with mock.patch.object(noto, 'download_with_retry', side_effect=AssertionError('network')):
            with self.assertRaisesRegex(noto.InputError, 'prepare'):
                noto.read(self.deps)
            path = noto.cache_path(self.deps)
            path.parent.mkdir(parents=True)
            path.write_bytes(b'wrong')
            for operation in (noto.read, noto.prepare):
                with self.assertRaisesRegex(noto.InputError, 'mismatch'):
                    operation(self.deps)

    def populate(self):
        path = noto.cache_path(self.deps)
        path.parent.mkdir(parents=True)
        path.write_bytes(self.data)
        return path

    def test_descriptor_type_and_size_checked_before_read(self):
        path = self.populate()
        actual = path.stat()
        for mode, size, links in ((stat.S_IFIFO, len(self.data), 1),
                                  (stat.S_IFREG, len(self.data) + 1, 1),
                                  (stat.S_IFREG, len(self.data), 2)):
            metadata = mock.Mock(st_mode=mode, st_size=size, st_nlink=links,
                                 st_dev=actual.st_dev, st_ino=actual.st_ino)
            with self.subTest(mode=mode, size=size, links=links), \
                    mock.patch.object(noto.os, 'fstat', return_value=metadata), \
                    mock.patch.object(noto.os, 'fdopen') as reader, \
                    mock.patch.object(Path, 'read_bytes', return_value=self.data):
                with self.assertRaises(noto.InputError):
                    noto.read(self.deps)
                reader.assert_not_called()

    def test_open_flags_and_bounded_read_reject_size_changes(self):
        path = self.populate()
        for content in (self.data, self.data[:-1], self.data + b'extra'):
            stream = mock.MagicMock()
            stream.__enter__.return_value = stream
            stream.read.return_value = content[:len(self.data) + 1]
            real_open = os.open
            def opened(*args):
                fd = real_open(*args)
                self.addCleanup(os.close, fd)
                return fd
            with mock.patch.object(noto.os, 'open', side_effect=opened) as opener, \
                    mock.patch.object(noto.os, 'fdopen', return_value=stream):
                if content == self.data:
                    self.assertEqual(noto.read(self.deps), self.data)
                else:
                    with self.assertRaisesRegex(noto.InputError, 'size mismatch'):
                        noto.read(self.deps)
                stream.read.assert_called_once_with(len(self.data) + 1)
                flags = opener.call_args.args[1]
                for flag in ('O_NONBLOCK', 'O_NOFOLLOW'):
                    if hasattr(os, flag):
                        self.assertTrue(flags & getattr(os, flag))

    def test_cache_links_refused_without_network(self):
        path = self.populate()
        target = self.deps / 'original.ttf'
        path.rename(target)
        for kind in ('symlink', 'hardlink', 'dangling'):
            path.unlink(missing_ok=True)
            with self.subTest(kind=kind):
                if kind == 'hardlink':
                    os.link(target, path)
                else:
                    path.symlink_to(target if kind == 'symlink' else self.deps / 'absent')
                with mock.patch.object(noto, 'download_with_retry') as network:
                    for operation in (noto.read, noto.prepare):
                        with self.assertRaises(noto.InputError):
                            operation(self.deps)
                    network.assert_not_called()
                path.unlink()

    def test_same_size_corruption_and_changed_descriptor_refused(self):
        path = self.populate()
        path.write_bytes(b'x' * len(self.data))
        with self.assertRaisesRegex(noto.InputError, 'SHA256 mismatch'):
            noto.read(self.deps)
        path.write_bytes(self.data)
        actual = path.stat()
        metadata = mock.Mock(st_mode=actual.st_mode, st_nlink=1,
                             st_dev=actual.st_dev, st_ino=actual.st_ino + 1)
        with mock.patch.object(noto.os, 'fstat', return_value=metadata), \
                mock.patch.object(noto.os, 'fdopen') as reader:
            with self.assertRaises(noto.InputError):
                noto.read(self.deps)
            reader.assert_not_called()

    def test_identical_regular_output_only(self):
        path = self.populate()
        self.assertTrue(noto.identical_regular(path, self.data))
        self.assertFalse(noto.identical_regular(path, b'changed'))
        link = self.deps / 'linked'
        link.symlink_to(path)
        self.assertFalse(noto.identical_regular(link, self.data))
        link.unlink()
        os.link(path, link)
        self.assertFalse(noto.identical_regular(link, self.data))

    def test_wrong_download_never_published(self):
        def wrong_download(url, path, *, opener):
            path.write_bytes(b'bad')

        with mock.patch.object(noto, 'download_with_retry', side_effect=wrong_download):
            with self.assertRaises(noto.InputError):
                noto.prepare(self.deps)
        self.assertEqual(list(noto.cache_path(self.deps).parent.iterdir()), [])

    @contextmanager
    def scripted_transport(self, location=None):
        def respond(connection, request, **kwargs):
            headers = Message()
            if location and request.full_url == noto.LOCK['url']:
                headers['Location'] = location
                response = addinfourl(BytesIO(b''), headers, request.full_url, 302)
                response.msg = 'Found'
            else:
                headers['Content-Length'] = str(len(self.data))
                response = addinfourl(BytesIO(self.data), headers, request.full_url, 200)
                response.msg = 'OK'
            return response

        with mock.patch.object(urllib.request.AbstractHTTPHandler, 'do_open',
                               side_effect=respond) as transport, \
                mock.patch.object(urllib.request, 'getproxies', return_value={}), \
                mock.patch.object(urllib.request, '_opener', None):
            yield transport

    def test_prepare_download_accepts_direct_response(self):
        with self.scripted_transport() as transport:
            self.assertEqual(noto.prepare(self.deps).read_bytes(), self.data)
        self.assertEqual([call.args[1].full_url for call in transport.call_args_list],
                         [noto.LOCK['url']])

    def test_prepare_download_rejects_redirects(self):
        source = noto.LOCK['url']
        for location in ('https://other.example/font.ttf', source.replace('https:', 'http:', 1),
                         source + '?redirected'):
            with self.subTest(location=location), tempfile.TemporaryDirectory() as temporary, \
                    self.scripted_transport(location) as transport:
                deps = Path(temporary)
                generic = deps / 'generic.ttf'
                noto.download_with_retry(source, generic)
                self.assertEqual(generic.read_bytes(), self.data)
                self.assertEqual([call.args[1].full_url for call in transport.call_args_list],
                                 [source, location])
                transport.reset_mock()

                with self.assertRaisesRegex(noto.DownloadError, 'HTTP Error 302'):
                    noto.prepare(deps)
                self.assertEqual([call.args[1].full_url for call in transport.call_args_list],
                                 [source])
                self.assertEqual(list(noto.cache_path(deps).parent.iterdir()), [])

    def test_interrupted_download_cleanup(self):
        def interrupted(url, path, *, opener):
            path.with_suffix('.partial').write_bytes(b'partial')
            raise OSError('truncated')
        with mock.patch.object(noto, 'download_with_retry', side_effect=interrupted):
            with self.assertRaises(OSError):
                noto.prepare(self.deps)
        self.assertEqual(list(noto.cache_path(self.deps).parent.iterdir()), [])

    def test_concurrent_preparers_publish_verified_bytes(self):
        with mock.patch.object(noto, 'download_with_retry', side_effect=self.download):
            with ThreadPoolExecutor(max_workers=4) as pool:
                paths = list(pool.map(noto.prepare, [self.deps] * 4))
        self.assertEqual(len(set(paths)), 1)
        self.assertEqual(noto.read(self.deps), self.data)
        self.assertEqual(list(paths[0].parent.iterdir()), [paths[0]])


class ReceiptTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.evidence = Path(os.environ.get('VELLUM_NOTO_EVIDENCE', REPO.parent / 'evidence'))
        if not cls.evidence.is_dir():
            raise unittest.SkipTest('set VELLUM_NOTO_EVIDENCE to the authenticated export fixtures')
        cls.temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.fixture = Path(cls.temporary.name)
        shutil.copytree(cls.evidence / 'provenance', cls.fixture / 'provenance')
        index = {'schema': 'vellum.framework-platform-index.v1', 'platforms': {
            key: f'provenance/framework/platforms/{key}/record.json'
            for key in ('linux-x64', 'linux-arm64')}}
        (cls.fixture / platform_closures.INDEX).write_text(json.dumps(index))
        cls.records = {}
        for key in index['platforms']:
            record, units = platform_closures.load_record(cls.fixture, key)
            platform_closures.verify_export_artifact(key, record, (cls.evidence / (key + '-export.zip')).read_bytes())
            cls.records[key] = (record, units)
        cls.specs = mp.binary_data_targets(REPO)

    def test_both_genuine_records_select_one_input(self):
        for key, (record, units) in self.records.items():
            self.assertTrue(noto.select(key, record, units, self.specs))

    def test_wrong_digest_target_feature_pin_namespace_and_path(self):
        for key, (record, units) in self.records.items():
            for fault in ('digest', 'target', 'feature', 'pin', 'namespace', 'path', 'absent', 'architecture'):
                r, u, specs = copy.deepcopy((record, units, self.specs))
                canvas = dict(u)['canvas']
                if fault == 'digest':
                    next(row for row in canvas['generated_inputs'] if row['path'].startswith(noto.PREFIX))['sha256'] = '0' * 64
                elif fault == 'target':
                    next(t for t in canvas['targets'] if t['name'] == noto.PRODUCER_TARGET)['name'] = 'wrong'
                elif fault == 'feature':
                    canvas['configure']['options']['PULP_BUNDLE_NOTO_COLOR_EMOJI'] = 'OFF'
                elif fault == 'pin':
                    r['pulp_sha'] = '0' * 40
                elif fault == 'namespace':
                    specs[noto.TARGET]['namespace'] = 'wrong'
                elif fault == 'path':
                    specs[noto.TARGET]['sources'] = ['/tmp/unverified.ttf']
                elif fault == 'architecture':
                    canvas['configure']['identity']['processor'] = 'wrong'
                else:
                    canvas['generated_inputs'] = [row for row in canvas['generated_inputs'] if not row['path'].startswith(noto.PREFIX)]
                with self.subTest(platform=key, fault=fault), self.assertRaises(noto.InputError):
                    noto.select(key, r, u, specs)

    def test_unrelated_platforms_and_disabled_input_do_nothing(self):
        record, units = self.records['linux-arm64']
        for platform in ('macos-arm64', 'windows-x64', 'android-arm64'):
            self.assertFalse(noto.select(platform, record, units, self.specs))
        self.assertFalse(noto.select('linux-x64', {}, [], {}))

    def test_real_generation_both_rows_and_post_configure_corruption(self):
        deps_env = os.environ.get('VELLUM_NOTO_TEST_DEPS')
        if not deps_env:
            self.skipTest('set VELLUM_NOTO_TEST_DEPS to the explicitly prepared genuine cache')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            deps = root / 'deps'
            dest = noto.cache_path(deps)
            dest.parent.mkdir(parents=True)
            dest.write_bytes(noto.read(Path(deps_env)))
            with mock.patch.object(noto, 'download_with_retry', side_effect=AssertionError('network')):
                for key, (record, units) in self.records.items():
                    canvas = copy.deepcopy(dict(units)['canvas'])
                    canvas['generated_inputs'] = [r for r in canvas['generated_inputs'] if r['path'].startswith(noto.PREFIX)]
                    generated = mp.prepare_generated(REPO, record, [('canvas', canvas)], root / key, noto_deps=deps)
                    spec = generated['binary_data'][noto.TARGET]
                    self.assertEqual(spec['header_sha256'], noto.LOCK['header_sha256'])
                    self.assertEqual(spec['sources_sha256'][noto.VAR], noto.LOCK['source_sha256'])
                    for row in canvas['generated_inputs']:
                        actual = root / key / 'noto' / Path(row['path']).name
                        self.assertEqual(hashlib.sha256(actual.read_bytes()).hexdigest(), row['sha256'])
                out = root / 'linux-x64' / 'noto'
                cpp = out / (noto.TARGET + '_data_' + noto.VAR + '.cpp')
                outputs = [cpp, out / (noto.TARGET + '_data.hpp')]
                inodes = [p.stat().st_ino for p in outputs]
                noto.generate(REPO, deps, out)
                self.assertEqual([p.stat().st_ino for p in outputs], inodes)
                for kind in ('symlink', 'hardlink'):
                    targets = []
                    for p in outputs:
                        target = root / (kind + p.name)
                        p.rename(target)
                        targets.append(target)
                        if kind == 'symlink':
                            p.symlink_to(target)
                        else:
                            os.link(target, p)
                    noto.generate(REPO, deps, out)
                    for p, target in zip(outputs, targets):
                        self.assertFalse(p.is_symlink())
                        self.assertEqual(p.stat().st_nlink, 1)
                        self.assertNotEqual(p.stat().st_ino, target.stat().st_ino)
                        self.assertEqual(p.read_bytes(), target.read_bytes())
                        target.write_bytes(b'changed linked producer')
                        self.assertNotEqual(p.read_bytes(), target.read_bytes())
                cpp.write_bytes(b'corrupt generated output')
                noto.generate(REPO, deps, out)
                self.assertEqual(hashlib.sha256(cpp.read_bytes()).hexdigest(), noto.LOCK['source_sha256'])
                with mock.patch.dict(noto.LOCK, source_sha256='0' * 64):
                    with self.assertRaisesRegex(noto.InputError, 'generated source'):
                        noto.generate(REPO, deps, out)
                with mock.patch.dict(noto.LOCK, header_sha256='0' * 64):
                    with self.assertRaisesRegex(noto.InputError, 'generated header'):
                        noto.generate(REPO, deps, out)
                dest.write_bytes(b'changed after configure')
                with self.assertRaisesRegex(noto.InputError, 'mismatch'):
                    noto.generate(REPO, deps, root / 'linux-x64' / 'noto')

    def test_cmake_consumption_without_compilation(self):
        deps_env = os.environ.get('VELLUM_NOTO_TEST_DEPS')
        if not deps_env:
            self.skipTest('set VELLUM_NOTO_TEST_DEPS to the explicitly prepared genuine cache')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            body = (REPO / 'tools/mirror/VellumMirror.cmake').read_text()
            start = body.index('function(_vellum_mirror_add_binary_data name)')
            function = body[start:body.index('endfunction()', start) + len('endfunction()')]
            stubs = ''.join('function(' + command + ')\nendfunction()\n' for command in
                            ('add_custom_target', 'add_library', 'add_dependencies',
                             'target_include_directories', 'set_target_properties', 'target_compile_options'))
            script = root / 'check.cmake'
            script.write_text(stubs + f"""
function(_vellum_mirror_key output name)
    string(REGEX REPLACE "[^A-Za-z0-9]" "_" key "${{name}}")
    string(TOUPPER "${{key}}" key)
    set(${{output}} "${{key}}" PARENT_SCOPE)
endfunction()
set(Python3_EXECUTABLE "{sys.executable}")
set(PROJECT_SOURCE_DIR "{REPO}")
set(VELLUM_MIRROR_BINARY_DATA_DIR "{root}/out")
set(VELLUM_MIRROR_BINARY_{noto.TARGET.upper().replace('-', '_')}_NOTO_DEPS "{Path(deps_env).resolve()}")
{function}
_vellum_mirror_add_binary_data({noto.TARGET})
""")
            subprocess.run(['cmake', '-P', str(script)], check=True, capture_output=True)
            for suffix, digest in (('.hpp', noto.LOCK['header_sha256']),
                                   ('_' + noto.VAR + '.cpp', noto.LOCK['source_sha256'])):
                self.assertEqual(hashlib.sha256((root / 'out' / (noto.TARGET + '_data' + suffix)).read_bytes()).hexdigest(), digest)

    def test_plan_refuses_absent_cache_before_dependency_acquisition(self):
        from contextlib import ExitStack
        for key, (record, units) in self.records.items():
            with ExitStack() as stack:
                for name, value in (
                    ('newest_receipt', ('fixture', {'pulp_sha': noto.LOCK['pulp_sha']})),
                    ('verify_framework_identity', 0), ('transferred', True),
                    ('framework_file_set_scoped', (set(), {}, set(), {})),
                    ('source_compile_options_for', {}), ('external_dependencies', {}),
                    ('declared_dependencies', {}), ('binary_data_targets', self.specs)):
                    stack.enter_context(mock.patch.object(mp, name, return_value=value))
                stack.enter_context(mock.patch.object(mp.framework_ports, 'declared_units', return_value=([], [])))
                dependencies = stack.enter_context(mock.patch.object(mp, 'prepare_dependencies', side_effect=AssertionError('acquisition')))
                stack.enter_context(mock.patch.object(noto, 'download_with_retry', side_effect=AssertionError('network')))
                with self.assertRaisesRegex(mp.PlanError, 'cache missing'):
                    mp.plan(self.fixture, self.fixture / 'absent-cache', self.fixture / 'generated', None, platform=key)
                dependencies.assert_not_called()

    def test_missing_license_is_refused(self):
        with self.assertRaisesRegex(noto.InputError, 'copyright/license'):
            noto.license_file(self.fixture)
        self.assertTrue(noto.license_file(REPO).is_file())

    def test_port_inverse_identity_and_scope(self):
        source = (REPO / 'framework/core/canvas/src/noto_color_emoji.cpp').read_bytes()
        self.assertEqual(mp.inverse_renamed(source), (self.evidence / 'pulp-noto_color_emoji.cpp').read_bytes())
        _, added, _, scopes = mp.framework_file_set_scoped(REPO)
        path = 'framework/core/canvas/src/noto_color_emoji.cpp'
        self.assertIn(path, added)
        self.assertEqual(scopes[path], frozenset(['linux-x64', 'linux-arm64']))


class LinuxWorkflowTest(unittest.TestCase):
    """The Linux lane must provision the font before the mirror configures."""

    def setUp(self):
        self.text = (REPO / '.github/workflows/linux.yml').read_text(encoding='utf-8')

    def test_font_is_prepared_before_configure_into_the_configured_directory(self):
        prepare = self.text.index('tools/mirror/noto_input.py prepare')
        configure = self.text.index('cmake -S . -B build-linux')
        self.assertLess(prepare, configure)
        directory = '"$RUNNER_TEMP/vellum-mirror-deps"'
        self.assertIn('--deps-dir ' + directory, self.text[prepare:configure])
        self.assertIn('-DVELLUM_MIRROR_DEPS_DIR=' + directory, self.text[configure:])

    def test_prepare_runs_with_its_sibling_modules_importable(self):
        # The workflow uses -I; noto_input.py must restore its sibling import path.
        line = next(l for l in self.text.splitlines() if 'noto_input.py prepare' in l)
        self.assertIn('python3 -I', line)
        result = subprocess.run(
            [sys.executable, '-I', '-c',
             'import runpy; runpy.run_path("tools/mirror/noto_input.py", run_name="not_main")'],
            cwd=REPO, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
