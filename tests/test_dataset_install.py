from hashlib import sha256
from io import BytesIO
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.error import HTTPError

import pytest
from pydantic import SecretStr

from scripts.dataset import assets, install, publish


def sample(payload=b"abcdef"):
    return {"format": "oria-dataset-v1", "tag": "dataset-v1", "assets": [
        {"name": "oria-dataset-v1-001.zip", "bytes": len(payload), "sha256": sha256(payload).hexdigest()}]}


@pytest.mark.parametrize("origin", ["me/or", "git@github.com:me/or.git",
                                    "https://github.com/me/or.git", "ssh://git@github.com/me/or.git"])
def test_github_name(origin):
    assert assets.github_repo(origin) == "me/or"


@pytest.mark.parametrize("origin", ["", "../x", "me/..", "https://token@github.com/me/or", "https://other.invalid/o/r"])
def test_invalid_repo(origin):
    with pytest.raises(ValueError):
        assets.github_repo(origin)


@pytest.mark.parametrize("code", [200, 206])
def test_resume_or_restart(tmp_path, code):
    data = sample()
    target = tmp_path / data['assets'][0]['name']
    part = target.with_suffix(".zip.part")
    part.write_bytes(b"abc")
    response = BytesIO(b"def" if code == 206 else b"abcdef")
    response.status = code
    response.headers = {"Content-Range": "bytes 3-5/6"}
    with patch.object(assets, 'urlopen', return_value=response) as op:
        assets.ensure_assets(tmp_path, data, 'me/or')
        assets.ensure_assets(tmp_path, data, 'me/or')
    op.assert_called_once()
    request = op.call_args.args[0]
    assert request.full_url == "https://github.com/me/or/releases/download/dataset-v1/oria-dataset-v1-001.zip"
    assert request.headers['Range'] == 'bytes=3-'
    assert target.read_bytes() == b"abcdef"
    assert not part.exists()


def test_reject_bad_input_before_loading(tmp_path):
    target = tmp_path / "oria-dataset-v1-001.zip"
    target.write_bytes(b"abcdeg")
    with patch.object(assets, 'urlopen') as op, pytest.raises(ValueError, match="SHA-256"):
        assets.ensure_assets(tmp_path, sample())
    op.assert_not_called()
    assert target.read_bytes() == b"abcdeg"


def test_switch_source_resume_and_prefer_working_mirror(tmp_path):
    data = sample()
    data['assets'].append({**data['assets'][0], 'name': 'oria-dataset-v1-002.zip'})
    truncated, resumed, normal = BytesIO(b'abc'), BytesIO(b'def'), BytesIO(b'abcdef')
    truncated.status, resumed.status, normal.status = 200, 206, 200
    resumed.headers = {'Content-Range': 'bytes 3-5/6'}
    with patch.object(assets, 'urlopen', side_effect=[truncated, resumed, normal]) as op:
        assets.ensure_assets(tmp_path, data, '')
    first, second, third = [call.args[0] for call in op.call_args_list]
    assert first.full_url.startswith('https://github.com/SouvenirAa/oria/releases/download/dataset-v1/')
    assert second.full_url == ('https://modelscope.cn/api/v1/datasets/souvenirA/oria-dataset/repo'
                               '?Revision=dataset-v1&FilePath=oria-dataset-v1-001.zip')
    assert second.headers['Range'] == 'bytes=3-'
    assert third.host == second.host
    assert all(assets.valid_file(tmp_path / i['name'], i) for i in data['assets'])


@pytest.mark.parametrize('bad', [HTTPError('https://github.com', 404, 'Not found', {}, None),
                                 TimeoutError(), b'xxxxxx'])
def test_unavailable_or_corrupt_source_falls_back(tmp_path, bad):
    if isinstance(bad, bytes):
        bad = BytesIO(bad)
        bad.status = 200
    good = BytesIO(b'abcdef')
    good.status = 200
    with patch.object(assets, 'urlopen', side_effect=[bad, good]) as op:
        assets.ensure_assets(tmp_path, sample(), 'me/or')
    assert op.call_args.args[0].host == 'modelscope.cn'
    assert (tmp_path / 'oria-dataset-v1-001.zip').read_bytes() == b'abcdef'


def test_local_permission_error_does_not_retry_another_source(tmp_path):
    with patch.object(assets, 'urlopen', side_effect=PermissionError(13, 'Denied', 'file.zip.part')) as op:
        with pytest.raises(PermissionError):
            assets.ensure_assets(tmp_path, sample(), '')
    op.assert_called_once()


def test_neither_source_verified(tmp_path):
    with patch.object(assets, 'urlopen', side_effect=TimeoutError()), patch.object(assets, 'sleep'):
        with pytest.raises(ValueError, match='两个来源'):
            assets.ensure_assets(tmp_path, sample(), '')
    assert not list(tmp_path.glob('*.zip'))


def test_publish_verified_files_only(tmp_path, monkeypatch):
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps(sample()))
    (tmp_path / "oria-dataset-v1-001.zip").write_bytes(b"abcdef")
    (tmp_path / "do-not-upload.env").write_text("placeholder")
    for module in (assets, publish):
        monkeypatch.setattr(module, 'MANIFEST', manifest)
    with patch.object(publish.subprocess, 'run') as run:
        publish.prepare(tmp_path)
        run.assert_not_called()
        with patch.object(publish.subprocess, 'check_output', side_effect=['a' * 40, manifest.read_bytes()]):
            publish.prepare(tmp_path, 'me/or')
        command = run.call_args.args[0]
        assert '--draft' in command and '--latest=false' in command
        assert not any('do-not-upload' in arg for arg in command)


def test_never_use_existing_deployment():
    settings = SimpleNamespace(runtime_environment='integration', deployment_id='oria-full',
        database_url=SecretStr('postgresql+asyncpg://oria_full:local@postgres:5432/oria_full'),
        agent_allow_model_calls=False, routing_allow_model_calls=False,
        worker_model_calls_enabled=False, retrieval_allow_model_calls=False)
    assert install.full_url(settings).database == 'oria_full'
    for database in ('oria_demo', 'oria', 'oria_integration', 'oria_prod'):
        settings.database_url = SecretStr(f'postgresql+asyncpg://oria_full:local@postgres:5432/{database}')
        with pytest.raises(RuntimeError):
            install.full_url(settings)


@pytest.mark.asyncio
async def test_install_reuses_identical_release_only():
    c = AsyncMock()
    c.fetchval.side_effect = ['oria_full', True, sha256(install.MANIFEST.read_bytes()).hexdigest()]
    with patch.object(install, 'ensure_assets') as download:
        await install.provision(c, {})
        c.fetchval.side_effect = ['oria_full', True, 'stale']
        with pytest.raises(RuntimeError, match="版本不同"):
            await install.provision(c, {})
        download.assert_not_called()
