import gzip
import hashlib
import json
from zipfile import ZipFile

import pytest

from scripts.dataset import pack


def source_table(root, row):
    data = gzip.compress(row + b'\n')
    name = 'tables/source_imports.jsonl.gz'
    (root / 'tables').mkdir()
    (root / name).write_bytes(data)
    return {'table': 'source_imports', 'path': name, 'count': 1,
            'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}


def test_preserve_exact_numbers_and_make_project_paths_relative(tmp_path):
    row = rb'{"id":1,"value":0.12345678901234567890,"path":"D:\\code\\Projects\\oria\\data\\a\\b"}'
    entry = source_table(tmp_path, row)
    patch = {'tables': {}}
    output = pack.table_bytes(tmp_path, entry, patch)
    assert output == pack.table_bytes(tmp_path, entry, patch)
    assert gzip.decompress(output) == b'{"id":1,"value":0.12345678901234567890,"path":"data/a/b"}\n'
    assert gzip.decompress((tmp_path / entry['path']).read_bytes()) == row + b'\n'


def test_refuse_corrupt_sources(tmp_path):
    entry = source_table(tmp_path, b'{}')
    with pytest.raises(ValueError, match='count'):
        pack.checked_jsonl(tmp_path, entry | {'count': 2})
    with pytest.raises(ValueError, match='count'):
        pack.table_bytes(tmp_path, entry | {'count': 2}, {'tables': {}})
    with pytest.raises(ValueError, match='differs'):
        pack.checked_bytes(tmp_path, entry | {'sha256': '0' * 64})
    with pytest.raises(ValueError, match='relative'):
        pack.checked_bytes(tmp_path, entry | {'path': '../bad'})


def test_reject_added_private_table_before_packing(tmp_path, monkeypatch):
    package = tmp_path / 'data-release'
    supplement = tmp_path / 'runtime-supplement'
    package.mkdir()
    supplement.mkdir()
    source = {'ready': True, 'private_data_exported': False,
              'tables': [{'table': key} for key in (*pack.release.TABLES, 'users')]}
    (package / 'manifest.json').write_text(json.dumps(source))
    (supplement / 'manifest.json').write_text('{}')
    monkeypatch.setattr(pack.release, 'DEFAULT', package)
    monkeypatch.setattr(pack, 'PACKAGE_SHA', pack.release.sha(package / 'manifest.json'))
    monkeypatch.setattr(pack, 'SUPPLEMENT_SHA', pack.release.sha(supplement / 'manifest.json'))
    with pytest.raises(ValueError, match='scope'):
        pack.pack(tmp_path / 'out')
    assert not list((tmp_path / 'out').iterdir())


def test_archives_are_independent_reproducible_and_bounded(tmp_path, monkeypatch):
    files = [('tables/a', b'a' * 50), ('artifacts/data/图', b'b' * 50)]
    monkeypatch.setattr(pack, 'MAX_BYTES', 190)
    monkeypatch.setattr(pack, 'members', lambda manifest: iter(files))
    for output in (tmp_path / 'first', tmp_path / 'second'):
        pack.pack(output)
        manifest = json.loads((output / 'manifest.json').read_bytes())
        assert len(manifest['assets']) == 2
        for asset, (name, data) in zip(manifest['assets'], files):
            path = output / asset['name']
            assert path.stat().st_size == asset['bytes'] <= pack.MAX_BYTES
            assert pack.release.sha(path) == asset['sha256']
            with ZipFile(path) as archive:
                assert archive.namelist() == [name]
                assert archive.read(name) == data
    with pytest.raises(ValueError, match='empty'):
        pack.pack(output)
    assert (tmp_path / 'first/manifest.json').read_bytes() == (output / 'manifest.json').read_bytes()
    monkeypatch.setattr(pack, 'MAX_BYTES', 120)
    with pytest.raises(ValueError, match='limit'):
        pack.pack(tmp_path / 'bad')
    assert not list((tmp_path / 'bad').iterdir())
