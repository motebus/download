"""Offline publisher gate tests; synthetic DEBs are never release candidates."""
import copy
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import publish_agos_role_components as p


def archive(files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w') as z:
        for name, data in files.items():
            z.writestr(name, data)
    return out.getvalue()


class PublicationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sources = {name: b'publisher gate fixture only\n' for name in p.SOURCE_NAMES}
        cls.sources['roles.json'] = p.encoded({'schema': 'agos-role-catalog/v1', 'runtime': 'pi-agent',
            'roles': {r: {'package': 'agos-' + r + '-agent'} for r in p.ROLES}})
        cls.files, packages = {}, []
        with tempfile.TemporaryDirectory() as temporary:
            for role in p.ROLES:
                name = 'agos-' + role + '-agent'
                root = Path(temporary) / name
                (root / 'DEBIAN').mkdir(parents=True)
                root.chmod(0o755)
                (root / 'DEBIAN/control').write_bytes(p.control(role))
                catalog = json.loads(cls.sources['roles.json'])
                catalog['roles'] = {role: catalog['roles'][role]}
                contents = {'usr/lib/' + name + '/' + n: cls.sources[n]
                            for n in ('role-agent.mjs', 'role-tools.mjs')}
                contents['usr/lib/' + name + '/roles.json'] = (json.dumps(catalog, indent=2) + '\n').encode()
                contents.update({'usr/share/doc/' + name + '/' + n: cls.sources[n]
                                 for n in ('README.md', 'copyright')})
                for path, data in contents.items():
                    target = root / path; target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(data); target.chmod(0o644)
                for path in root.rglob('*'):
                    if path.is_dir(): path.chmod(0o755)
                output = Path(temporary) / (name + '.deb')
                subprocess.run(['dpkg-deb', '--root-owner-group', '--build', str(root), str(output)],
                               stdout=subprocess.DEVNULL, check=True)
                data = output.read_bytes()
                cls.files['dist/' + name + '.deb'] = data
                packages.append({'role': role, 'package': name, 'version': p.VERSION, 'architecture': 'all',
                    'asset': name + '.deb', 'sha256': p.common.sha(data), 'size': len(data),
                    'payload': [{'path': n, 'sha256': p.common.sha(b)} for n, b in sorted(contents.items())]})
        producer = {'schema': 'agos-role-component-preview/v1', 'status': 'unsigned-component-preview',
            'source_commit': 'a' * 40, 'source_tree': 'b' * 40,
            'source_files': {n: p.common.sha(b) for n, b in cls.sources.items() if n != '.gitignore'},
            'packages': packages, 'runtime_interface': 'owner-injected pi-agent JavaScript API',
            'tested_pi_version': '1.7.0', 'test_evidence': 'Synthetic publisher test only'}
        producer.update({k: False for k in ('pi_engine_bundled', 'native_runtime_dependency_resolved',
                                          'installed', 'production_accepted', 'apt_or_pages_activated')})
        cls.files['dist/MANIFEST.json'] = p.encoded(producer)
        cls.files['dist/SHA256SUMS'] = ''.join(p.common.sha(cls.files['dist/' + n]) + '  ' + n + '\n'
            for n in [*(f'agos-{r}-agent.deb' for r in p.ROLES), 'MANIFEST.json']).encode()
        cls.files['role-tests.log'] = b'1..18\n# tests 18\n# pass 18\n# fail 0\n# skipped 0\n# cancelled 0\n'
        cls.raw = archive(cls.files)
        cls.record = {'schema': 'agos.role-publication/v1', 'tag': p.TAG, 'source_project': p.PROJECT,
            'source_commit': 'a' * 40, 'pipeline_id': 11, 'job_id': 12, 'archive': p.pin(cls.raw),
            'sources': {n: p.pin(b) for n, b in cls.sources.items()},
            'producer_manifest': p.pin(cls.files['dist/MANIFEST.json']),
            'test_log': p.pin(cls.files['role-tests.log'])}
        cls.record['assets'] = {n: p.pin(b) for n, b in p.bundle(cls.record, cls.raw, cls.sources).items()}

    def setUp(self):
        self.record = copy.deepcopy(type(self).record)
        self.files = dict(type(self).files)
        self.sources = dict(type(self).sources)

    def changed_bundle(self):
        raw = archive(self.files)
        self.record.update(archive=p.pin(raw), producer_manifest=p.pin(self.files['dist/MANIFEST.json']),
                           test_log=p.pin(self.files['role-tests.log']))
        return p.bundle(self.record, raw, self.sources)

    def test_valid_bundle_preserves_original_deb_bytes(self):
        p.validate_record(self.record)
        result = self.changed_bundle()
        self.assertEqual(set(result), p.ASSETS)
        for role in p.ROLES:
            name = 'agos-' + role + '-agent.deb'
            self.assertEqual(result[name], self.files['dist/' + name])
        manifest = json.loads(result['MANIFEST.json'])
        self.assertIs(manifest['production_accepted'], False)
        self.assertIs(manifest['native_runtime_dependency_resolved'], False)

    def test_record_rejects_wrong_name_and_missing_role(self):
        for key, value in [('tag', 'agos-dagent'), ('source_project', 1)]:
            wrong = copy.deepcopy(self.record); wrong[key] = value
            with self.assertRaises(ValueError): p.validate_record(wrong)
        del self.record['assets']['agos-room-agent.deb']
        with self.assertRaises(ValueError): p.validate_record(self.record)

    def test_archive_byte_change_rejected(self):
        with self.assertRaisesRegex(ValueError, 'bytes differ'):
            p.bundle(self.record, self.raw + b'changed', self.sources)

    def test_source_byte_change_rejected(self):
        self.sources['role-agent.mjs'] += b'changed'
        with self.assertRaisesRegex(ValueError, 'bytes differ'): self.changed_bundle()

    def test_missing_or_extra_member_rejected(self):
        del self.files['dist/agos-eis-agent.deb']
        with self.assertRaisesRegex(ValueError, 'incomplete'): self.changed_bundle()
        self.files = dict(type(self).files); self.files['dist/unreviewed.deb'] = b'x'
        with self.assertRaisesRegex(ValueError, 'unexpected'): self.changed_bundle()

    def test_path_traversal_rejected(self):
        self.files['../escape'] = b'x'
        with self.assertRaisesRegex(ValueError, 'unsafe'): self.changed_bundle()

    def test_failed_tests_rejected_even_with_updated_pins(self):
        self.files['role-tests.log'] = self.files['role-tests.log'].replace(b'# fail 0', b'# fail 1')
        with self.assertRaisesRegex(ValueError, 'successful offline'): self.changed_bundle()

    def test_false_production_claim_rejected(self):
        manifest = json.loads(self.files['dist/MANIFEST.json']); manifest['production_accepted'] = True
        self.files['dist/MANIFEST.json'] = p.encoded(manifest)
        with self.assertRaisesRegex(ValueError, 'must not admit'): self.changed_bundle()

    def test_other_role_package_cannot_substitute(self):
        self.files['dist/agos-room-agent.deb'] = self.files['dist/agos-class-agent.deb']
        with self.assertRaisesRegex(ValueError, 'identity'): self.changed_bundle()

    def test_manifest_and_checksums_bound(self):
        manifest = json.loads(self.files['dist/MANIFEST.json']); manifest['source_commit'] = 'c' * 40
        self.files['dist/MANIFEST.json'] = p.encoded(manifest)
        with self.assertRaisesRegex(ValueError, 'source manifest'): self.changed_bundle()
        self.files = dict(type(self).files); self.files['dist/SHA256SUMS'] += b'extra\n'
        with self.assertRaisesRegex(ValueError, 'checksums'): self.changed_bundle()

    def test_job_pipeline_branch_and_runner_must_match(self):
        branch = {'protected': True, 'commit': {'id': 'a' * 40}}
        pipeline = {'id': 11, 'project_id': p.PROJECT, 'status': 'success', 'ref': 'main', 'sha': 'a' * 40}
        job = {'id': 12, 'name': 'role-components', 'status': 'success', 'ref': 'main', 'tag': False,
               'allow_failure': False, 'commit': {'id': 'a' * 40}, 'pipeline': pipeline.copy(),
               'runner': {'id': p.RUNNER}}
        p.check_producer(self.record, branch, pipeline, job)
        for target, key, value in [('branch', 'protected', False), ('pipeline', 'status', 'failed'),
                                  ('pipeline', 'sha', 'c' * 40), ('job', 'allow_failure', True),
                                  ('job', 'runner', {'id': 1})]:
            objects = copy.deepcopy({'branch': branch, 'pipeline': pipeline, 'job': job})
            objects[target][key] = value
            with self.assertRaises(ValueError): p.check_producer(self.record, **objects)

    def test_committed_record_is_exact_four_role_preview(self):
        p.validate_record(json.loads((p.ROOT / p.RECORD).read_bytes()))


if __name__ == '__main__':
    unittest.main()
