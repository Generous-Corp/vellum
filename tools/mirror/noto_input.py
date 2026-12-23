#!/usr/bin/env python3
"""Pinned Linux Noto input. Acquisition is an explicit, separate operation."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
from pathlib import Path
import subprocess
import sys
import tempfile
from urllib.request import HTTPRedirectHandler, build_opener

# Keep the sibling helper importable when CI runs this script with Python's
# isolated mode (`python3 -I`).
sys.path.insert(0, str(Path(__file__).resolve().parent))
from retrying_download import DownloadError, download_with_retry

LOCK = json.loads(Path(__file__).with_name('noto-input.json').read_text())
TARGET = 'vellum-bundled-noto-color-emoji'
PRODUCER_TARGET = 'pulp-bundled-noto-color-emoji'
LOGICAL = 'external/fonts/NotoColorEmoji.ttf'
VAR = 'NotoColorEmoji_ttf'
NAMESPACE = 'vellum_bundled_noto_color_emoji'
PRODUCER_NAMESPACE = 'pulp_bundled_noto_color_emoji'
PREFIX = '@build/core/canvas/' + PRODUCER_TARGET + '_data'


class InputError(ValueError):
    pass


class _NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def checked(data: bytes) -> bytes:
    if len(data) != LOCK['size'] or hashlib.sha256(data).hexdigest() != LOCK['sha256']:
        raise InputError('Noto input size/SHA256 mismatch; remove corrupt cache and prepare again')
    return data


def cache_path(deps: Path) -> Path:
    return deps / 'noto-color-emoji' / LOCK['sha256'] / 'NotoColorEmoji.ttf'


def regular_bytes(path: Path, size: int) -> bytes:
    # Check the descriptor before reading; O_NONBLOCK also keeps FIFO open bounded.
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        raise InputError('Noto input must be a regular file with one link')
    flags = os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_NOFOLLOW', 0)
    descriptor = os.open(path, flags)
    try:
        opened = os.fstat(descriptor)
        if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1
                or (before.st_dev, before.st_ino) != (opened.st_dev, opened.st_ino)):
            raise InputError('Noto input must be a regular file with one link')
        if opened.st_size != size:
            raise InputError('Noto input size mismatch')
        with os.fdopen(descriptor, 'rb') as stream:
            descriptor = None
            data = stream.read(size + 1)
        if len(data) != size:
            raise InputError('Noto input size mismatch during read')
        return data
    finally:
        if descriptor is not None:
            os.close(descriptor)


def read(deps: Path) -> bytes:
    try:
        return checked(regular_bytes(cache_path(deps), LOCK['size']))
    except OSError as error:
        raise InputError('Noto cache missing/unreadable; run tools/mirror/noto_input.py prepare '
                         '--deps-dir <VELLUM_MIRROR_DEPS_DIR> explicitly') from error


def identical_regular(path: Path, data: bytes) -> bool:
    try:
        return regular_bytes(path, len(data)) == data
    except (OSError, InputError):
        return False


def prepare(deps: Path) -> Path:
    destination = cache_path(deps)
    if destination.exists() or destination.is_symlink():
        read(deps)
        return destination
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.noto-', dir=destination.parent) as temporary:
        staged = Path(temporary) / destination.name
        download_with_retry(LOCK['url'], staged, opener=build_opener(_NoRedirects()))
        checked(regular_bytes(staged, LOCK['size']))
        os.replace(staged, destination)
    return destination


def select(platform: str, receipt: dict, units: list, specs: dict) -> bool:
    if platform not in ('linux-x64', 'linux-arm64'):
        return False
    rows = [row for _, closure in units for row in closure.get('generated_inputs', [])
            if row.get('path', '').startswith(PREFIX)]
    targets = [target for _, closure in units for target in closure.get('targets', [])]
    enabled = any(t.get('name') == PRODUCER_TARGET for t in targets)
    if not rows and not enabled:
        return False
    expected = {PREFIX + '.hpp': LOCK['header_sha256'],
                PREFIX + '_' + VAR + '.cpp': LOCK['source_sha256']}
    canvas = [c for name, c in units if name == 'canvas']
    if (receipt.get('pulp_sha') != LOCK['pulp_sha'] or not enabled or not canvas
            or any(c.get('configure', {}).get('identity', {}).get('system') != 'Linux'
                   or c.get('configure', {}).get('identity', {}).get('processor') not in
                   ({'x86_64', 'AMD64'} if platform == 'linux-x64' else {'aarch64', 'arm64'})
                   for c in canvas)
            or specs.get(TARGET) != {'namespace': NAMESPACE, 'sources': [LOGICAL]}
            or {r['path']: r.get('sha256') for r in rows} != expected
            or any(r.get('sha256') != expected.get(r['path']) or
                   LOGICAL not in r.get('producer_paths', []) for r in rows)
            or not all(c.get('configure', {}).get('options', {}).get(
                'PULP_BUNDLE_NOTO_COLOR_EMOJI') == 'ON' for c in canvas)
            or not any(t.get('name') == 'pulp-canvas'
                       and 'core/canvas/src/noto_color_emoji.cpp' in t.get('sources', [])
                       and PRODUCER_TARGET in t.get('link_targets', []) for t in targets)):
        raise InputError('Noto closure/feature/target/source binding differs from the shared Linux lock')
    return True


def license_file(repo: Path) -> Path:
    path = repo / 'tools/mirror/licenses/NotoColorEmoji.txt'
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != LOCK['license_sha256']:
        raise InputError('Noto copyright/license is missing or changed')
    return path


def header() -> bytes:
    return (f'#pragma once\n#include <cstddef>\n\nnamespace {NAMESPACE} {{\n\n'
            f'extern const unsigned char {VAR}[];\n'
            f'extern const std::size_t {VAR}_size;\n\n'
            f'}}  // namespace {NAMESPACE}\n').encode()


def generate(repo: Path, deps: Path, output: Path) -> None:
    # Encode the verified snapshot, never a caller-supplied or mutable staged path.
    data = read(deps)
    license_file(repo)
    import mirror_package as package
    encoder = package.mirrored(repo, 'tools/cmake/scripts/encode_binary_data.py')
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.noto-', dir=output) as temporary:
        root = Path(temporary)
        source = root / 'NotoColorEmoji.ttf'
        source.write_bytes(data)
        generated = root / (TARGET + '_data_' + VAR + '.cpp')
        subprocess.run([sys.executable, str(encoder), '--src', str(source), '--out', str(generated),
                        '--namespace', NAMESPACE, '--var', VAR], check=True)
        if not package.generated_matches(repo, generated.read_bytes(), LOCK['source_sha256']):
            raise InputError('Noto generated source differs from the authenticated closure')
        declaration = root / (TARGET + '_data.hpp')
        declaration.write_bytes(header())
        if not package.generated_matches(repo, declaration.read_bytes(), LOCK['header_sha256']):
            raise InputError('Noto generated header differs from the authenticated closure')
        for staged in (generated, declaration):
            destination = output / staged.name
            if not identical_regular(destination, staged.read_bytes()):
                os.replace(staged, destination)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=['prepare', 'generate'])
    parser.add_argument('--deps-dir', type=Path, required=True)
    parser.add_argument('--repo', type=Path)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    try:
        if args.operation == 'prepare':
            prepare(args.deps_dir)
        else:
            if args.repo is None or args.output is None:
                parser.error('generate requires --repo and --output')
            generate(args.repo, args.deps_dir, args.output)
    except (InputError, DownloadError, OSError, subprocess.CalledProcessError) as error:
        print(f'noto_input: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
