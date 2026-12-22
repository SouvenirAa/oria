"""Download immutable public assets. Only trust the manifest in this checkout."""
import hashlib
from http.client import IncompleteRead
import json
from pathlib import Path
import re
from time import sleep
from urllib.error import HTTPError
from urllib.request import Request, urlopen

MANIFEST = Path(__file__).with_name('manifest.json')


def read_manifest():
    data = json.loads(MANIFEST.read_bytes())
    if data['format'] != 'oria-dataset-v1' or not re.fullmatch(r'dataset-v[0-9]+', data['tag']):
        raise ValueError('Unsupported dataset manifest')
    names = set()
    for entry in data['assets']:
        name = entry['name']
        if (not re.fullmatch(r'oria-' + data['tag'] + r'-[0-9]+\.zip', name)
                or not 0 < entry['bytes'] < 2**31 or not re.fullmatch('[0-9a-f]{64}', entry['sha256'])
                or name in names):
            raise ValueError('Invalid dataset asset')
        names.add(name)
    if not names:
        raise ValueError('Missing dataset assets')
    return data


def github_repo(value):
    value = re.sub(r'^(https://github\.com/|git@github\.com:|ssh://git@github\.com/)', '', value)
    value = value.rstrip('/').removesuffix('.git')
    if not re.fullmatch(r'[\w-]+/[\w.-]+', value, re.ASCII) or value.split('/')[1] in ('.', '..'):
        raise ValueError('请指定 GitHub 仓库 owner/repo 或提供本机分卷目录。')
    return value


def valid_file(path, asset):
    if not path.is_file() or path.stat().st_size != asset['bytes']:
        return False
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest() == asset['sha256']


def download(url, path, asset):
    part = path.with_suffix('.zip.part')
    for attempt in range(3):
        if part.exists() and part.stat().st_size >= asset['bytes']:
            if valid_file(part, asset):
                part.replace(path)
                return
            part.unlink()
        offset = part.stat().st_size if part.exists() else 0
        headers = {'Range': f'bytes={offset}-'} if offset else {}
        try:
            with urlopen(Request(url, headers=headers), timeout=90) as response:
                if response.status == 200:
                    offset = 0
                elif response.status != 206 or not response.headers.get('Content-Range', '').startswith(f'bytes {offset}-'):
                    raise ValueError('Unexpected download range')
                with part.open('ab' if offset else 'wb') as target:
                    while block := response.read(1024 * 1024):
                        if target.tell() + len(block) > asset['bytes']:
                            raise ValueError('Release file larger than manifest')
                        target.write(block)
        except (OSError, IncompleteRead) as exc:
            if isinstance(exc, HTTPError) and exc.code == 404:
                raise RuntimeError(f'找不到公开数据分卷，请检查仓库名和 Release 是否已发布。{url}') from exc
            if attempt == 2:
                raise
            sleep(2 ** attempt)
            continue
        if valid_file(part, asset):
            part.replace(path)
            return
    raise ValueError(f'{path.name} 下载不完整或 SHA-256 不符，请检查网络和发布版本。')


def ensure_assets(directory, manifest, repository=None):
    """Local input is read-only. Never replace a user-supplied ZIP."""
    for asset in manifest['assets']:
        path = directory / asset['name']
        print(f"核对 {path.name} ({asset['bytes'] / 2**20:.1f} MiB)", flush=True)
        if valid_file(path, asset):
            continue
        if repository is None:
            raise ValueError(f'{path.name} 缺失、大小错误或 SHA-256 不符。')
        repo = github_repo(repository)
        download(f"https://github.com/{repo}/releases/download/{manifest['tag']}/{path.name}", path, asset)
