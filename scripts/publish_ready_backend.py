"""Promote a fixed Ready runtime while preserving deployment 7766471516."""
import concurrent.futures
import gzip
import html
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from urllib.parse import quote

from publish_native import digest, file_digest, gh_json, require, sign_files, snapshot

ROOT = Path(__file__).resolve().parents[1]
BATCH = ROOT / 'scripts/ready-20261222'
SITE = Path('apt-site')
URL = 'https://motebus.github.io/download/'
TAG = 'agpc-debs-v20261222.1'
ASSETS = {
    'agpc-core_0.1.0.core.20261222.1_amd64.deb': 'ae1c1cfbd7ac1a8208366a2c2d5835236a7c898481b47a8a477a9f9fd84b976e',
    'agpc-mesh_3.0.0-7_amd64.deb': '6c5aba54e1d54fa4ca97afa66a63a466d33e3f5d74849c3b0e83d1e26eff0954',
}
RUNTIME = '2374b2191016892c2e0c7eab563df092e7af763a128236ecde5d611a71fbf81e'
KEY = ROOT / 'medge-archive-keyring.gpg'
DIST = 'dists/stable/'
INDEX = DIST + 'main/binary-amd64/Packages'
CHANGED = {'index.html', INDEX, INDEX+'.gz', DIST+'InRelease', DIST+'Release', DIST+'Release.gpg',
           'agpc-ready.sh', 'agpc-ready.sh.asc', 'agpc-ready.source.json', 'agpc-ready.source.json.asc'}


def inventory():
    path = BATCH / 'baseline.sha256'
    require(file_digest(path) == 'c4d7e6f9fd53c134e858682bf1bf3c43599b7c62f417a40fc2c2afe171a3f44c',
            'reviewed recovery inventory changed')
    hashes = {n: h for h, n in (line.split('  ', 1) for line in path.read_text().splitlines())}
    require(len(hashes) == 351 and CHANGED <= hashes.keys(), 'unexpected recovery inventory')
    return hashes


def current():
    repo = 'repos/motebus/download/'
    for deployment in gh_json(repo + 'deployments?environment=github-pages&per_page=10'):
        states = gh_json(deployment['statuses_url'])
        if states and states[0]['state'] == 'success':
            return deployment['id'], states[0]['target_url']
    raise RuntimeError('No successful Pages deployment')


def fetch(url, path, checksum):
    path.parent.mkdir(exist_ok=True, parents=True)
    subprocess.run(['curl', '-fsSL', '--proto', '=https', '--retry', '3', '--max-time', '180',
                    '--max-filesize', '150000000', '-o', str(path), url], check=True)
    require(file_digest(path) == checksum, 'Unexpected bytes: ' + str(path))


def restore():
    base = inventory()
    previous = current()
    rollback = os.getenv('ROLLBACK_RUN', '')
    if rollback:
        require(re.fullmatch('[0-9]+', rollback) and
                previous[1].startswith(f'https://github.com/motebus/download/actions/runs/{rollback}/'),
                'Only revert the current Ready deployment')
        run = gh_json('repos/motebus/download/actions/runs/' + rollback)
        require(run['path'] == '.github/workflows/ready-backend.yml' and
                run['head_sha'] == os.environ['GITHUB_SHA'], 'different deployment workflow')
        subprocess.run(['gh', 'run', 'download', rollback, '-n', 'ready-previous', '-D', 'previous'], check=True)
    else:
        require(previous[0] == 7766471516, 'Pages moved since review')

    def recover(name):
        dest = SITE / name
        if rollback and name in CHANGED:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(Path('previous') / name, dest)
        else:
            fetch(URL + quote(name, safe='/+~'), dest, base[name])

    with concurrent.futures.ThreadPoolExecutor(6) as pool:
        list(pool.map(recover, base))
    require(snapshot(SITE) == base and current() == previous, 'Pages restore mismatch')
    if not rollback:
        for name in CHANGED:
            dest = Path('previous') / name
            dest.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(SITE / name, dest)
        prepare()


def pool_path(filename):
    return 'pool/main/a/' + filename.split('_')[0] + '/' + filename


def update_index():
    index = SITE / INDEX
    old = index.read_bytes()
    require(old.endswith(b'\n\n'), 'malformed package index')
    updated = old
    for name, sha in ASSETS.items():
        record = subprocess.check_output(['apt-ftparchive', 'packages', pool_path(name)], cwd=SITE)
        require(record.count(b'Package: ') == 1 and ('SHA256: ' + sha + '\n').encode() in record
                and ('Filename: ' + pool_path(name) + '\n').encode() in record, 'unexpected DEB record')
        updated += record
    index.write_bytes(updated)
    (SITE / (INDEX + '.gz')).write_bytes(gzip.compress(updated, mtime=0))
    options = {'Origin': 'MoteBus', 'Label': 'Sphere', 'Suite': 'stable', 'Codename': 'stable',
               'Architectures': 'amd64', 'Components': 'main', 'Description': 'Install Sphere binary packages'}
    args = [arg for k,v in options.items() for arg in ('-o', f'APT::FTPArchive::Release::{k}={v}')]
    for name in ['Release','Release.gpg','InRelease']:
        (SITE / DIST / name).unlink()
    release = subprocess.check_output(['apt-ftparchive', *args, 'release', 'dists/stable'], cwd=SITE)
    require(digest(updated).encode() in release, 'missing package index checksum')
    (SITE / DIST / 'Release').write_bytes(release)


def update_html():
    path = SITE / 'index.html'
    text = path.read_text()
    line = (f'(set -e; d=$(mktemp -d); cd "$d"; curl -fsSLO {URL}agpc-ready.sh; '
            f'echo "{RUNTIME}  agpc-ready.sh" | sha256sum -c -; sudo bash ./agpc-ready.sh --yes)')
    for old, new in [
        ('Choose Core with the AGPC View GUI or the full system with applications.',
         'Choose Ready for a backend-only installation or use the existing desktop profiles.'),
        ('<td>Core with AGPC View GUI</td>', '<td>Backend only · Core 20261222.1 and Mesh 3.0.0-7 · amd64</td>'),
        ('<pre>curl -fL ' + URL + 'agpc-ready.sh -o agpc-ready.sh\nsudo bash ./agpc-ready.sh</pre>',
         '<p>Ubuntu 24.04 or 26.04 x86-64. This command verifies the installer and accepts the package plan. '
         'Use --simulate instead of --yes to preview it.</p>\n<pre>' + html.escape(line) + '</pre>')]:
        require(text.count(old) == 1, 'unexpected page template')
        text = text.replace(old, new)
    path.write_text(text)


def prepare():
    for name, sha in ASSETS.items():
        dest = SITE / pool_path(name)
        require(not dest.exists(), 'existing pool item')
        fetch(f'https://github.com/motebus/download/releases/download/{TAG}/{name}', dest, sha)
    runtime = BATCH / 'agpc-ready.sh'
    require(file_digest(runtime) == RUNTIME, 'different installer artifact')
    subprocess.run(['bash', '-n', runtime], check=True)
    shutil.copyfile(runtime, SITE / 'agpc-ready.sh')
    receipt = dict(schema='agpc-ready-backend/v1', tag=TAG, architecture='amd64',
                   profile='backend', sha256=RUNTIME, packages=ASSETS,
                   producer_commit='bc7bce2b02ef37fe4b3df35be6a751e164e84266', producer_job=69502)
    (SITE / 'agpc-ready.source.json').write_text(json.dumps(receipt, indent=2)+'\n')
    update_index()
    update_html()


def sign():
    require(file_digest(KEY) == '756fc2632c307509b8e5ece665ced7f4d1a58636ac935aefc1e017f7dcfcbfbd',
            'unexpected archive key')
    sign_files(ROOT, SITE, {'agpc-ready.sh', 'agpc-ready.source.json'})
    release = SITE / DIST / 'Release'
    for name, mode in [('InRelease', '--clearsign'), ('Release.gpg', '--detach-sign')]:
        out = SITE / DIST / name
        subprocess.run(['gpg', '--batch', '--pinentry-mode', 'loopback', '--passphrase-fd', '0',
                        '--local-user', 'AECAA1DCDAF19C7B7FEAF0C082A0E180EDAEA7A0', '--digest-algo', 'SHA256',
                        '--armor', mode, '-o', out, release], check=True, text=True,
                       input=os.environ['MEDGE_APT_SIGNING_PASSPHRASE']+'\n')
        subprocess.run(['gpgv', '--keyring', KEY, out] + ([] if name == 'InRelease' else [release]), check=True)
    after = snapshot(SITE)
    before = inventory()
    require({k for k,v in before.items() if after.get(k) != v} == CHANGED and
            after.keys() - before.keys() == {pool_path(n) for n in ASSETS}, 'unexpected Pages delta')


if __name__ == '__main__':
    {'restore': restore, 'sign': sign}[sys.argv[1]]()
