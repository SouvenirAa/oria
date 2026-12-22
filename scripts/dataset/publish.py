"""Verify a local release. Upload only with an explicit --draft owner/repo."""
import argparse
from pathlib import Path
import subprocess

from scripts.dataset.assets import MANIFEST, ensure_assets, github_repo, read_manifest

ROOT = Path(__file__).resolve().parents[2]


def prepare(directory, draft=None):
    manifest = read_manifest()
    if (directory / 'manifest.json').read_bytes() != MANIFEST.read_bytes():
        raise ValueError('发布清单与当前代码不一致。')
    ensure_assets(directory, manifest)
    files = [directory / item['name'] for item in manifest['assets']]
    files.extend([directory / 'manifest.json', ROOT / 'DATA-NOTICE.md'])
    print(f"{manifest['tag']} 通过本地校验，{len(files)} 个附件。")
    if draft:
        repo = github_repo(draft)
        commit = subprocess.check_output(['git', 'rev-parse', '--verify', 'HEAD'], cwd=ROOT, text=True).strip()
        pinned = subprocess.check_output(['git', 'show', 'HEAD:scripts/dataset/manifest.json'], cwd=ROOT)
        if pinned != MANIFEST.read_bytes():
            raise ValueError('请先提交匹配的分卷清单。')
        subprocess.run(['gh', 'release', 'create', manifest['tag'], '--repo', repo, '--draft',
                        '--latest=false', '--target', commit, '--title', 'Oria · ' + manifest['tag'],
                        '--notes-file', str(ROOT / 'DATA-NOTICE.md'), *map(str, files)], check=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--draft', metavar='OWNER/REPO', help='上传到指定 GitHub 仓库，仅创建草稿')
    args = parser.parse_args()
    prepare(args.directory, args.draft)
