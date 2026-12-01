#!/usr/bin/env python3
"""Publish four frozen Pi role previews through the existing archive signer."""
import argparse
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import urllib.parse
import zipfile

import publish_agpc_model_components as common

ROOT = Path(__file__).resolve().parents[1]
ROLES = ('room', 'class', 'home', 'eis')
VERSION = '0.1.0~preview.1'
TAG = 'agos-role-agent-v0.1.0-preview.1'
PROJECT = 1377
RUNNER = 371
WORKFLOW = 'publish-agos-role-components.yml'
RECORD = 'scripts/component-publications/agos-roles.json'
SOURCE_NAMES = {'.gitignore', '.gitlab-ci.yml', 'README.md', 'copyright', 'package-lock.json',
                'package.json', 'package.py', 'role-agent.mjs', 'role-tools.mjs', 'roles.json',
                'test-role-agents.mjs'}
ASSETS = {f'agos-{role}-agent.deb' for role in ROLES} | {'MANIFEST.json', 'SHA256SUMS'}
require = common.require
pin = common.pin
encoded = common.encoded


def validate_record(record):
    require(set(record) == {'schema', 'tag', 'source_project', 'source_commit', 'pipeline_id',
                           'job_id', 'archive', 'sources', 'producer_manifest', 'test_log', 'assets'},
            'unexpected release record')
    require(record['schema'] == 'agos.role-publication/v1' and record['tag'] == TAG
            and record['source_project'] == PROJECT, 'unreviewed role release identity')
    require(isinstance(record['source_commit'], str)
            and re.fullmatch(r'[0-9a-f]{40}', record['source_commit']), 'exact source commit required')
    require(all(type(record[k]) is int and record[k] > 0 for k in ('pipeline_id', 'job_id')),
            'exact producer IDs required')
    require(all(common.exact_pin(record[k]) for k in ('archive', 'producer_manifest', 'test_log')),
            'original archive and receipt pins required')
    require(set(record['sources']) == SOURCE_NAMES and set(record['assets']) == ASSETS,
            'source or asset closure differs')
    require(all(common.exact_pin(v) for group in ('sources', 'assets') for v in record[group].values()),
            'invalid source or asset digest')


def check_producer(record, branch, pipeline, job):
    require(branch.get('protected') is True and branch['commit']['id'] == record['source_commit'],
            'protected current main required')
    common.check_jobs(record, pipeline, job, {'project': PROJECT, 'job': 'role-components'})
    require(job.get('runner', {}).get('id') == RUNNER, 'producer is not the admitted L5 runner')


def read_archive(raw):
    require(len(raw) <= common.LIMIT, 'oversized producer archive')
    wanted = {'dist/' + n for n in ASSETS} | {'role-tests.log'}
    files, seen = {}, set()
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        for member in archive.infolist():
            path = member.filename.rstrip('/')
            require(common.source_path(path) and member.filename not in seen,
                    'unsafe or duplicate producer member')
            seen.add(member.filename)
            require(not stat.S_ISLNK(member.external_attr >> 16), 'producer symlink refused')
            if member.is_dir():
                require(path == 'dist', 'unexpected producer directory')
                continue
            require(member.filename in wanted and 0 < member.file_size <= 2_000_000,
                    'unexpected producer file')
            files[member.filename] = archive.read(member)
    require(set(files) == wanted, 'incomplete producer archive')
    return files


def control(role):
    return ('Package: agos-' + role + '-agent\nVersion: ' + VERSION + '\n'
            'Architecture: all\nMaintainer: MoteBus Engineering <engineering@ypcloud.com>\n'
            'Section: misc\nPriority: optional\nDepends: nodejs (>= 22.19.0)\n'
            'Description: AGOS ' + role + ' role component preview for Pi Agent\n'
            ' Implements admitted-context role operations and an owner-injected Pi adapter.\n'
            ' No runtime engine, provider credentials, service or automatic activation is bundled.\n'
            ' Production AGOS loader integration and native lifecycle acceptance are pending.\n').encode()


def validate_package(deb, role, sources):
    name = 'agos-' + role + '-agent'
    controls = common.deb_entries(deb, control=True)
    require(controls == {'control': (control(role), 0o644)}, 'package identity, dependencies or hooks differ')
    catalog = common.json_bytes(sources['roles.json'])
    require(catalog['schema'] == 'agos-role-catalog/v1' and catalog['runtime'] == 'pi-agent'
            and set(catalog['roles']) == set(ROLES), 'source role catalog differs')
    catalog['roles'] = {role: catalog['roles'][role]}
    require(catalog['roles'][role]['package'] == name, 'role catalog package differs')
    wanted = {'usr/lib/' + name + '/' + n: sources[n] for n in ('role-agent.mjs', 'role-tools.mjs')}
    wanted['usr/lib/' + name + '/roles.json'] = (json.dumps(catalog, indent=2) + '\n').encode()
    wanted.update({'usr/share/doc/' + name + '/' + n: sources[n] for n in ('README.md', 'copyright')})
    require(common.deb_entries(deb) == {n: (data, 0o644) for n, data in wanted.items()},
            'package differs from reviewed source payload')
    return [{'path': n, 'sha256': common.sha(data)} for n, data in sorted(wanted.items())]


def bundle(record, archive, sources):
    require(pin(archive) == record['archive'] and {n: pin(data) for n, data in sources.items()}
            == record['sources'], 'source or archive bytes differ')
    members = read_archive(archive)
    raw = members['dist/MANIFEST.json']
    log = members['role-tests.log']
    require(pin(raw) == record['producer_manifest'] and pin(log) == record['test_log'],
            'producer receipt differs')
    require(all(re.search(rb'^' + pattern + rb'\r?$', log, re.M) for pattern in
                (rb'1\.\.18', b'# tests 18', b'# pass 18', b'# fail 0', b'# skipped 0', b'# cancelled 0')),
            'complete successful offline Pi tests required')
    producer = common.json_bytes(raw)
    require(set(producer) == {'schema', 'status', 'source_commit', 'source_tree', 'source_files',
            'packages', 'runtime_interface', 'tested_pi_version', 'pi_engine_bundled',
            'native_runtime_dependency_resolved', 'installed', 'production_accepted',
            'apt_or_pages_activated', 'test_evidence'}, 'unexpected producer manifest')
    require(producer['schema'] == 'agos-role-component-preview/v1'
            and producer['status'] == 'unsigned-component-preview'
            and producer['source_commit'] == record['source_commit']
            and re.fullmatch(r'[0-9a-f]{40}', producer['source_tree'])
            and producer['source_files'] == {n: common.sha(data) for n, data in sources.items()
                                             if n != '.gitignore'}, 'source manifest differs')
    require(producer['runtime_interface'] == 'owner-injected pi-agent JavaScript API'
            and producer['tested_pi_version'] == '1.7.0'
            and all(producer[k] is False for k in ('pi_engine_bundled', 'native_runtime_dependency_resolved',
                    'installed', 'production_accepted', 'apt_or_pages_activated')),
            'preview must not admit runtime or installation')
    require(len(producer['packages']) == 4, 'exact four role packages required')
    assets = {}
    for role, row in zip(ROLES, producer['packages']):
        name = 'agos-' + role + '-agent.deb'
        deb = members['dist/' + name]
        payload = validate_package(deb, role, sources)
        require(row == {'role': role, 'package': 'agos-' + role + '-agent', 'version': VERSION,
                'architecture': 'all', 'asset': name, 'sha256': common.sha(deb), 'size': len(deb),
                'payload': payload}, 'role package manifest differs')
        assets[name] = deb
    original = {**assets, 'MANIFEST.json': raw}
    require(members['dist/SHA256SUMS'] == ''.join(common.sha(original[n]) + '  ' + n + '\n'
            for n in [*(f'agos-{r}-agent.deb' for r in ROLES), 'MANIFEST.json']).encode(),
            'producer checksums differ')
    public = {**producer, 'status': 'component-preview', 'producer': {'source_project': PROJECT,
              'ref': 'main', 'pipeline_id': record['pipeline_id'], 'job_id': record['job_id'],
              'runner_id': RUNNER, 'archive': record['archive'], 'manifest': record['producer_manifest'],
              'test_log': record['test_log'], 'tests_passed': 18},
              'scope': 'Four loadable role components; production AGWare integration and native lifecycle not accepted.'}
    assets['MANIFEST.json'] = encoded(public)
    assets['SHA256SUMS'] = ''.join(common.sha(assets[n]) + '  ' + n + '\n' for n in sorted(assets)).encode()
    return assets


def fresh(record):
    get = common.api_reader({'project': PROJECT})
    branch = common.json_bytes(get('/repository/branches/main'))
    pipeline = common.json_bytes(get('/pipelines/' + str(record['pipeline_id'])))
    job = common.json_bytes(get('/jobs/' + str(record['job_id'])))
    check_producer(record, branch, pipeline, job)
    sources = {n: get('/repository/files/' + urllib.parse.quote(n, safe='') + '/raw?ref='
                      + record['source_commit']) for n in sorted(SOURCE_NAMES)}
    return bundle(record, get('/jobs/' + str(record['job_id']) + '/artifacts'), sources)


def publish():
    expected = {'GITHUB_ACTIONS': 'true', 'GITHUB_REPOSITORY': common.REPO,
                'GITHUB_REF': 'refs/heads/main', 'GITHUB_EVENT_NAME': 'workflow_dispatch',
                'GITHUB_WORKFLOW_REF': common.REPO + '/.github/workflows/' + WORKFLOW + '@refs/heads/main'}
    require(all(os.environ.get(k) == v for k, v in expected.items()), 'unreviewed publisher context')
    require(re.fullmatch(r'[0-9a-f]{40}', os.environ.get('GITHUB_SHA', '')), 'publisher revision required')
    raw = (ROOT / RECORD).read_bytes()
    require(subprocess.check_output(['git', 'show', os.environ['GITHUB_SHA'] + ':' + RECORD],
            cwd=ROOT, timeout=30) == raw, 'release record not committed')
    record = common.json_bytes(raw)
    validate_record(record)
    assets = fresh(record)
    require({n: pin(data) for n, data in assets.items()} == record['assets'], 'public asset pins differ')
    common.current_public_main()
    common.absent_release(TAG)
    with tempfile.TemporaryDirectory(prefix='agos-role-publication-') as directory:
        stage = Path(directory) / 'bundle'; stage.mkdir()
        for name, data in assets.items():
            (stage / name).write_bytes(data)
        from publish_apt import validate_no_gitlab_urls
        validate_no_gitlab_urls(stage)
        keyhome = Path(directory) / 'gnupg'; keyhome.mkdir(mode=0o700)
        previous = os.environ.get('GNUPGHOME'); os.environ['GNUPGHOME'] = str(keyhome)
        try:
            fingerprint = ''.join((ROOT / 'medge-archive-keyring.fingerprint').read_text().split()).upper()
            require(fingerprint == common.FINGERPRINT, 'archive fingerprint changed')
            common.run('gpg', '--batch', '--import', input=os.environ['MEDGE_APT_SIGNING_KEY'])
            from publish_native import sign_files
            sign_files(ROOT, stage, {'MANIFEST.json', 'SHA256SUMS'})
            require(fresh(record) == assets, 'producer changed during signing')
            common.current_public_main()
            common.absent_release(TAG)
            notes = Path(directory) / 'notes.txt'
            notes.write_text('AGOS room, class, home and EIS role component previews, 0.1.0~preview.1 (all).\n'
                'AGWare → agos-<role>-agent → pi-agent. These are loadable JavaScript components requiring '
                'Node >=22.19 and an owner-supplied Pi Agent API, model adapter and authorization callback.\n'
                'Room/class/home organize admitted records into drafts; EIS calculates admitted metrics.\n'
                '18 offline tests exercise the real Pi loop with a faux model. Production AGWare wiring, '
                'native install/upgrade/rollback, MoteChat 3.2.2 and real-model acceptance remain unverified.\n'
                'Verify MANIFEST.json.asc and SHA256SUMS.asc with the established MoteBus archive key.\n'
                'This release does not activate APT, Pages, services or model routes.\n')
            common.run('gh', 'release', 'create', TAG, '--repo', common.REPO, '--target', os.environ['GITHUB_SHA'],
                '--title', 'AGOS role Agent component previews', '--notes-file', str(notes),
                '--prerelease', '--latest=false', *map(str, sorted(stage.iterdir())))
        finally:
            if previous is None:
                os.environ.pop('GNUPGHOME', None)
            else:
                os.environ['GNUPGHOME'] = previous


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['publish'])
    parser.parse_args()
    publish()
