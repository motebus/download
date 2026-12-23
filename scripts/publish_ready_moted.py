"""One fixed Ready update with exact Pages artifact rollback."""
import json
import os
from pathlib import Path
import shutil
import gzip
import subprocess
import sys

from publish_native import (current_pages, extract_site, file_digest, gh_json, require,
                            sign_files, snapshot, digest)

ROOT = Path(__file__).resolve().parents[1]
SITE = Path("apt-site")
BASE = 51313496678
ARTIFACT = 17655050688
ZIP = "808fb634ef915d8ca35a59bda48338196f97ea5d2bca2d914101905516f68c5e"
OLD = "262ba98dfd1e9121bc8617a26966a3de0a364a2a3bd8c227b15c12cc52ace6d1"
NEW = "aca3b40a2c6de00e19281d019e56c1c2f483506d6348011b8436099603e8009c"
SCRIPT = "agpc-ready.sh"
RECEIPT = "agpc-ready.source.json"
BATCH = ROOT / "scripts/ready-moted-366"
KEY = ROOT / "medge-archive-keyring.gpg"
TAG = "agpc-debs-v20261223.1"
ASSETS = {'moted_3.6.6-1_amd64.deb': '2b905f90b4a970ab50bea34448fe2ce23d8002c4eae67590d960e760ce39b22b', 'agpc-core_0.1.0.core.20261223.1_amd64.deb': 'aa08cd4ce7ee75732161e6b65c9d870a5d08f16e1cd0f46c4b54cd2d94b33958'}
SUMS = "9300479a1b72601af40b69a2c8712500d88a7b74a8d9108279143051061a85d6"
RUNTIME = NEW
DIST = 'dists/stable/'
INDEX = DIST + 'main/binary-amd64/Packages'
CHANGED = {'index.html', INDEX, INDEX+'.gz', DIST+'InRelease', DIST+'Release', DIST+'Release.gpg',
           'agpc-ready.sh', 'agpc-ready.sh.asc', 'agpc-ready.source.json', 'agpc-ready.source.json.asc'}


def restore():
    current = current_pages()
    rollback = os.environ.get("ROLLBACK_RUN")
    if rollback:
        require(str(current["run_id"]) == rollback, "wrong deployment")
        run = gh_json("repos/motebus/download/actions/runs/"+rollback)
        require(run["path"] == ".github/workflows/ready-moted-366.yml" and
                run["head_sha"] == os.environ["GITHUB_SHA"], "unexpected workflow")
    else:
        require(current["run_id"] == BASE and current["artifact_id"] == ARTIFACT,
                "unexpected Pages deployment")
    archive = Path("base.zip")
    with archive.open("xb") as output:
        subprocess.run(["gh", "api", f"repos/motebus/download/actions/artifacts/{ARTIFACT}/zip"],
                       stdout=output, check=True)
    require(file_digest(archive) == ZIP, "unexpected baseline")
    extract_site(archive, SITE)
    require(file_digest(SITE / SCRIPT) == OLD, "invalid prior installer")
    require(current_pages() == current, "concurrent deployment")
    Path("base.json").write_text(json.dumps(snapshot(SITE)))


def fetch(url, path, checksum):
    path.parent.mkdir(exist_ok=True, parents=True)
    subprocess.run(['curl', '-fsSL', '--proto', '=https', '--retry', '3', '--max-time', '180',
                    '--max-filesize', '150000000', '-o', str(path), url], check=True)
    require(file_digest(path) == checksum, 'Unexpected bytes: ' + str(path))


def pool_path(filename):
    return f'pool/main/{filename[0]}/' + filename.split('_')[0] + '/' + filename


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



def prepare():
    require(file_digest(BATCH / SCRIPT) == NEW, "unexpected Ready runtime")
    require(file_digest(BATCH / "SHA256SUMS") == SUMS, "unexpected release checksums")
    require((BATCH / "SHA256SUMS").read_text() == "".join(
        f"{h}  {n}\n" for n, h in sorted(ASSETS.items())), "release metadata mismatch")
    for name, sha in ASSETS.items():
        dest = SITE / pool_path(name)
        require(not dest.exists(), "existing pool entry")
        fetch(f"https://github.com/motebus/download/releases/download/{TAG}/{name}", dest, sha)
    receipt = json.loads((SITE / RECEIPT).read_text())
    require(receipt["sha256"] == OLD, "prior receipt mismatch")
    receipt.update(tag=TAG, sha256=NEW, packages=ASSETS,
                   producer_commit="14f9a1e73c7568c05ac490a5807a73e91f93241d", producer_job=69619,
                   core_commit="8b8879a190893152d3b4bb62d14a96a48b6e0573", core_job=69614,
                   moted_commit="ae25586b5ec7274ee53bea044b4ac81a7fb41bb1", moted_job=69540)
    (SITE / RECEIPT).write_text(json.dumps(receipt, indent=2)+"\n")
    shutil.copyfile(BATCH / SCRIPT, SITE / SCRIPT)
    html = SITE / "index.html"
    text = html.read_text()
    label = "Core 20261222.1 and Mesh 3.0.0-7"
    require(text.count(OLD) == text.count(label) == 1, "unexpected Ready instructions")
    html.write_text(text.replace(OLD, NEW).replace(label,
        "Core 20261223.1, MoteD 3.6.6-1 and Mesh 3.0.0-7"))
    update_index()


def sign():
    require(file_digest(KEY) == '756fc2632c307509b8e5ece665ced7f4d1a58636ac935aefc1e017f7dcfcbfbd',
            'unexpected archive key')
    require(snapshot(SITE) == json.loads(Path("base.json").read_text()), "site changed")
    prepare()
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
    before = json.loads(Path("base.json").read_text())
    require({k for k,v in before.items() if after.get(k) != v} == CHANGED and
            after.keys() - before.keys() == {pool_path(n) for n in ASSETS}, 'unexpected Pages delta')


if __name__ == '__main__':
    {'restore': restore, 'sign': sign}[sys.argv[1]]()
