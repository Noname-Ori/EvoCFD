"""Acquire or verify text-and-mesh input samples used by the EvoCFD manuscript."""

from __future__ import annotations

import argparse
from functools import lru_cache
import hashlib
import json
from pathlib import Path, PurePosixPath
import sys
import urllib.request
from zipfile import ZipFile


HERE = Path(__file__).resolve().parent


def file_hash(path: Path) -> str:
    with path.open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def child(root: Path, relative: str) -> Path:
    value = PurePosixPath(relative)
    if value.is_absolute() or '..' in value.parts:
        raise ValueError(f'Invalid relative path: {relative}')
    path = root.joinpath(*value.parts).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError(f'Path leaves destination: {relative}')
    return path


@lru_cache(maxsize=None)
def fetch(url: str, expected: str, cache: Path) -> Path:
    cache.mkdir(parents=True, exist_ok=True)
    path = child(cache, expected)
    if path.is_file() and file_hash(path) == expected:
        return path
    partial = path.with_suffix('.part')
    request = urllib.request.Request(url, headers={'User-Agent': 'EvoCFD-mesh-inputs/1'})
    print(f'Downloading {url}', flush=True)
    digest = hashlib.sha256()
    with urllib.request.urlopen(request, timeout=180) as response, partial.open('wb') as output:
        while chunk := response.read(1024 * 1024):
            digest.update(chunk)
            output.write(chunk)
    if digest.hexdigest() != expected:
        raise ValueError(f'Download checksum differs: {url}')
    partial.replace(path)
    return path


def check(data: bytes, expected: dict, label: str) -> bytes:
    if len(data) != expected['bytes'] or hashlib.sha256(data).hexdigest() != expected['sha256']:
        raise ValueError(f'Input file differs from the recorded input: {label}')
    return data


@lru_cache(maxsize=None)
def local_archive(path: Path, expected: str) -> Path:
    if file_hash(path) != expected:
        raise ValueError('The supplied mesh archive does not match this manifest version.')
    return path


def verify(record: dict, output: Path) -> None:
    case = child(output, record['id'])
    mesh = case / 'constant/polyMesh'
    for item in record['files']:
        path = child(mesh, item['path'])
        if not path.is_file():
            raise ValueError(f'Missing mesh file: {path}')
        if path.stat().st_size != item['bytes'] or file_hash(path) != item['sha256']:
            raise ValueError(f'Mesh file differs from the recorded input: {path}')
    requirement = record['requirement']
    path = child(case, requirement['path'])
    if not path.is_file() or path.stat().st_size != requirement['bytes'] or file_hash(path) != requirement['sha256']:
        raise ValueError(f'Missing or changed text requirement: {path}')
    print(f"Verified {record['id']}: input.txt and {len(record['files'])} mesh files", flush=True)


def acquire(record: dict, manifest: dict, args: argparse.Namespace) -> None:
    if args.verify:
        verify(record, args.output)
        return
    case = child(args.output, record['id'])
    mesh = case / 'constant/polyMesh'
    requirement = record['requirement']
    if record['method'] == 'archive':
        is_postprocessing = record['cohort'] == 'physical'
        archive_info = manifest['postprocessing_archive' if is_postprocessing else 'tmr_archive']
        supplied = args.postprocessing_archive if is_postprocessing else args.tmr_archive
        archive = local_archive(supplied.resolve(), archive_info['sha256']) if supplied else fetch(archive_info['url'], archive_info['sha256'], args.cache)
        with ZipFile(archive) as package:
            values = [(child(mesh, item['path']), check(package.read(record['archive_directory']+'/'+item['path']), item, item['path'])) for item in record['files']]
            description = check(package.read(requirement['archive_path']), requirement, requirement['path'])
    else:
        values = []
        for item in record['files']:
            data = fetch(item['url'], item['download_sha256'], args.cache).read_bytes()
            if item['transform'] == 'lf_to_crlf':
                data = data.replace(b'\r\n', b'\n').replace(b'\n', b'\r\n')
            elif item['transform'] == 'crlf_to_lf':
                data = data.replace(b'\r\n', b'\n')
            elif item['transform'] != 'identity':
                raise ValueError(f"Unknown byte transformation: {item['transform']}")
            values.append((child(mesh, item['path']), check(data, item, item['path'])))
        description = check(fetch(requirement['url'], requirement['sha256'], args.cache).read_bytes(), requirement, requirement['path'])
    values.append((child(case, requirement['path']), description))
    for path, data in values:
        if path.is_file() and path.read_bytes() != data and not args.overwrite:
            raise ValueError(f'Destination differs: {path}; choose a fresh --output or explicitly use --overwrite.')
    for path, data in values:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    verify(record, args.output)
    print(f'Sample directory: {case}', flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case', action='append', default=[], help='Identifier printed by --list; may be repeated')
    parser.add_argument('--all-chatcfd', action='store_true', help='Download the 40 upstream ChatCFD text-and-mesh samples')
    parser.add_argument('--all-tmr', action='store_true', help='Extract the 33 TMR benchmark text-and-mesh samples')
    parser.add_argument('--all-postprocessing', action='store_true', help='Extract the three postprocessing text-and-mesh samples')
    parser.add_argument('--list', action='store_true')
    parser.add_argument('--verify', action='store_true', help='Verify text and mesh files already under --output')
    parser.add_argument('--output', type=Path, default=Path('meshes'))
    parser.add_argument('--cache', type=Path, default=Path('mesh-download-cache'))
    parser.add_argument('--tmr-archive', type=Path, help='Use a locally downloaded evocfd-meshes-tmr.zip')
    parser.add_argument('--postprocessing-archive', type=Path, help='Use a local evocfd-meshes-postprocessing.zip')
    parser.add_argument('--overwrite', action='store_true', help='Replace conflicting files inside the selected sample directories')
    args = parser.parse_args()
    manifest = json.loads((HERE/'manifest.json').read_text(encoding='utf-8'))
    records = manifest['cases']
    if args.list:
        for record in records:
            print(f"{record['id']}\t{record['method']}\tinput.txt + {len(record['files'])} mesh files")
        return
    known = {record['id']: record for record in records}
    if set(args.case)-known.keys():
        parser.error(f'Unknown mesh identifiers: {sorted(set(args.case)-known.keys())}')
    wanted = set(args.case)
    if args.all_chatcfd:
        wanted.update(record['id'] for record in records if record['dataset']=='openfoam40')
    if args.all_tmr:
        wanted.update(record['id'] for record in records if record['dataset']=='tmr33')
    if args.all_postprocessing:
        wanted.update(record['id'] for record in records if record['cohort']=='physical')
    if not wanted:
        parser.error('Choose --case, --all-chatcfd, --all-tmr, --all-postprocessing, or --list.')
    args.output=args.output.resolve()
    args.cache=args.cache.resolve()
    failures=[]
    for record in records:
        if record['id'] not in wanted:
            continue
        try:
            acquire(record,manifest,args)
        except Exception as error:
            failures.append(record['id'])
            print(f"FAILED {record['id']}: {error}",file=sys.stderr,flush=True)
    if failures:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
